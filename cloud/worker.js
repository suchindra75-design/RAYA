/* Raya's Home switches on Cloudflare, so they work with the Mac off.

   Only the switches are here: nothing in this file can reach the Mac. Three doors, all closed by default:
     the page      static files; anyone can load it, and without a paired phone it can do nothing
     /api/…        a paired phone (cookie) or Raya on the Mac (bearer key)
     /board        the ESP32, which proves itself in a header and then again in home/hub.py's handshake

   One Durable Object, "home", holds the lines to the board and the phones. It sleeps between messages, so
   anything it must remember lives in its storage (names) or on the board's own socket (what is on).
*/
const DEVICES = [
  { id: "fan", name: "Fan", kind: "fan" },
  ...[1, 2, 3].map(n => ({ id: `light${n}`, name: `Light ${n}`, kind: "light" })),
  ...[1, 2, 3].map(n => ({ id: `switch${n}`, name: `Switch ${n}`, kind: "switch" })),
  ...[1, 2].map(n => ({ id: `charge${n}`, name: `Charging ${n}`, kind: "charge" })),
];
const ANSWER_MS = 4000;      // how long a switch may take before we say it didn't answer
const STALE_MS = 50000;      // the board says "ping" every 20 s; after this long without one it's gone
const COOKIE = "__Host-raya_home";

const enc = new TextEncoder();
async function mac(secret, text) {
  const k = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return [...new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode(text)))].map(b => b.toString(16).padStart(2, "0")).join("");
}
function same(a, b) {        // takes equally long whether or not they match
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
const json = (body, status = 200, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", "cache-control": "no-store", ...headers } });
async function read(req) {
  try {
    const t = await req.text();
    const m = t.length <= 2048 ? JSON.parse(t) : null;
    return m && typeof m === "object" ? m : {};
  } catch { return {}; }
}

function given(text) {       // the names used on the Mac, until something is renamed here
  let m = null;
  try { m = JSON.parse(text || "{}"); } catch {}
  return Object.fromEntries(DEVICES.filter(d => typeof m?.[d.id] === "string" && m[d.id]).map(d => [d.id, m[d.id].slice(0, 24)]));
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url), path = url.pathname;
    if (!(env.APP_KEY?.length >= 32 && env.BOARD_SECRET?.length >= 32)) return json({ error: "setup" }, 503);
    const hub = () => env.HUB.get(env.HUB.idFromName("home"), { locationHint: "apac" }).fetch(req);

    if (path === "/board") {
      if (!same(req.headers.get("x-raya-board"), await mac(env.BOARD_SECRET, "door"))) return json({ error: "board" }, 403);
      return hub();
    }
    if (!path.startsWith("/api/")) return json({ error: "nothing here" }, 404);

    const ours = req.headers.get("origin") === url.origin;         // not another website using this phone's cookie
    const session = await mac(env.APP_KEY, "phone");
    if (path === "/api/pair") {
      if (req.method !== "POST" || !ours) return json({ error: "pair" }, 403);
      if (!same((await read(req)).key, env.APP_KEY)) return json({ error: "pair" }, 401);
      return json({ ok: true }, 200, { "set-cookie": `${COOKIE}=${session}; Path=/; Max-Age=34560000; Secure; HttpOnly; SameSite=Strict` });
    }
    const cookie = (req.headers.get("cookie") || "").split(/;\s*/).find(c => c.startsWith(COOKIE + "="))?.slice(COOKIE.length + 1);
    const theMac = same(req.headers.get("authorization"), `Bearer ${env.APP_KEY}`);
    if (!theMac && !same(cookie, session)) return json({ error: "unpaired" }, 401);
    if (!theMac && !ours && path !== "/api/state") return json({ error: "origin" }, 403);
    return hub();
  },
};

export class Home {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.waiting = new Set();
    state.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));     // answered without waking us
    state.blockConcurrencyWhile(async () => { this.names = (await state.storage.get("names")) || given(env.NAMES); });
  }

  // ── what the phone shows ──
  board(except) {
    const now = Date.now();
    return this.state.getWebSockets("board").find(ws => {
      const a = ws.deserializeAttachment();
      if (ws === except || ws.readyState !== 1 || !a?.joined) return false;
      const heard = Math.max(a.at, +(this.state.getWebSocketAutoResponseTimestamp(ws) || 0));
      return now - heard < STALE_MS;
    });
  }
  snapshot(except) {
    const on = this.board(except)?.deserializeAttachment().on;
    return { type: "home", online: !!on, ready: true,
             devices: DEVICES.map(d => ({ ...d, name: this.names[d.id] || d.name, on: on ? on[d.id] ?? null : null })) };
  }
  tell(except) {
    const s = JSON.stringify(this.snapshot(except));
    for (const ws of this.state.getWebSockets("app")) if (ws !== except) try { ws.send(s); } catch {}
  }

  async fetch(req) {
    const path = new URL(req.url).pathname;
    if (path === "/board" || path === "/api/live") {
      if (req.headers.get("upgrade")?.toLowerCase() !== "websocket") return json({ error: "websocket" }, 426);
      const role = path === "/board" ? "board" : "app", { 0: client, 1: server } = new WebSocketPair();
      if (role === "board")                                       // lines that never finished saying who they are
        for (const ws of this.state.getWebSockets("board")) {
          const a = ws.deserializeAttachment();
          if (!a?.joined && Date.now() - (a?.at || 0) > 10000) try { ws.close(4001); } catch {}
        }
      this.state.acceptWebSocket(server, [role]);
      server.serializeAttachment({ role, at: Date.now() });
      if (role === "app") server.send(JSON.stringify(this.snapshot()));
      return new Response(null, { status: 101, webSocket: client });
    }
    if (path === "/api/state" && req.method === "GET") return json(this.snapshot());
    if (req.method === "POST" && (path === "/api/home/set" || path === "/api/home/rename")) {
      const b = await read(req);
      const wrong = path.endsWith("set") ? await this.set(b) : await this.rename(b);
      return wrong ? json({ ok: false, error: wrong[0], text: wrong[1], ...this.snapshot() }, 409) : json({ ok: true, ...this.snapshot() });
    }
    return json({ error: "nothing here" }, 404);
  }

  // ── switching: only what the board confirms counts, and nothing is kept for later ──
  async set(b) {
    let want = b.set;
    if (b.id === "all") want = b.on === false ? Object.fromEntries(DEVICES.map(d => [d.id, false])) : null;
    else if (b.id !== undefined) want = { [b.id]: b.on };
    const ids = want && typeof want === "object" ? Object.keys(want) : [];
    if (!ids.length || !ids.every(k => DEVICES.some(d => d.id === k) && typeof want[k] === "boolean"))
      return ["unknown", "There's no such device."];
    const ws = this.board();
    if (!ws) return ["offline", "Not switched. The ESP32 isn't connected."];
    const done = on => ids.every(k => on?.[k] === want[k]);
    if (done(ws.deserializeAttachment().on)) return null;
    return new Promise(resolve => {
      const w = { ws, done, end: wrong => { clearTimeout(t); this.waiting.delete(w); resolve(wrong); } };
      const t = setTimeout(() => w.end(["timeout", "The ESP32 didn't confirm it. Check the device itself."]), ANSWER_MS);
      this.waiting.add(w);
      try { ws.send(JSON.stringify({ t: "set", s: Object.fromEntries(ids.map(k => [k, +want[k]])) })); }
      catch { w.end(["offline", "Not switched. The ESP32 isn't connected."]); }
    });
  }
  async rename(b) {
    const d = DEVICES.find(d => d.id === b.id);
    if (!d) return ["unknown", "There's no such device."];
    const name = String(b.name ?? "").replace(/[\x00-\x1f\x7f\s]+/g, " ").trim().slice(0, 24).trim();
    if (!name) return ["name", "A name can't be empty."];
    if (DEVICES.some(o => o !== d && (this.names[o.id] || o.name).toLowerCase() === name.toLowerCase()))
      return ["name", `Something else is already called ${name}.`];
    this.names = { ...this.names, [d.id]: name };
    await this.state.storage.put("names", this.names);
    this.tell();
    return null;
  }

  // ── the lines ──
  async webSocketMessage(ws, text) {
    const a = ws.deserializeAttachment() || {};
    if (a.role === "app") { if (text === "look") ws.send(JSON.stringify(this.snapshot())); return; }
    let m = null;
    try { if (typeof text === "string" && text.length <= 2048) m = JSON.parse(text); } catch {}
    if (!m || typeof m !== "object") return;
    if (a.joined) {
      if (m.t !== "state" || !m.s || typeof m.s !== "object") return;
      const on = { ...a.on };
      for (const d of DEVICES) if (d.id in m.s) on[d.id] = !!m.s[d.id];
      ws.serializeAttachment({ ...a, on, at: Date.now() });
      for (const w of [...this.waiting]) if (w.ws === ws && w.done(on)) w.end(null);
      return this.tell();
    }
    if (m.t === "hello" && !a.n && typeof m.n === "string" && m.n.length >= 16 && m.n.length <= 128) {
      const n = [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, "0")).join("");
      ws.serializeAttachment({ ...a, n });
      return ws.send(JSON.stringify({ t: "challenge", n, h: await mac(this.env.BOARD_SECRET, "hub:" + m.n) }));
    }
    if (m.t !== "auth" || !a.n || !same(m.h, await mac(this.env.BOARD_SECRET, "board:" + a.n))) return ws.close(4001);
    for (const old of this.state.getWebSockets("board")) if (old !== ws) this.gone(old, true);   // it restarted; that line is dead
    ws.serializeAttachment({ role: "board", joined: true, on: {}, at: Date.now() });
    ws.send('{"t":"ok"}');
    this.tell();
  }
  gone(ws, close) {
    for (const w of [...this.waiting]) if (w.ws === ws) w.end(["offline", "The ESP32 disconnected before it answered."]);
    if (close) { ws.serializeAttachment({ role: "board", at: 0 }); try { ws.close(4000); } catch {} }
  }
  webSocketClose(ws, code) {
    try { ws.close(code >= 3000 ? code : 1000); } catch {}        // answer the goodbye, or the other side waits 10 s for it
    const a = ws.deserializeAttachment();
    if (a?.role === "board" && a.joined) { this.gone(ws); this.tell(ws); }
  }
  webSocketError(ws) { this.webSocketClose(ws); }
}
