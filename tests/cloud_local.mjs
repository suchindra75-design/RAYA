// Runs cloud/worker.js on this Mac with real connections, for the tests. Only as much of Cloudflare as it uses.
//   node tests/cloud_local.mjs <port> [folder of page files]        keys come from APP_KEY and BOARD_SECRET
// POST /__test/sleep drops everything held in memory, as Cloudflare does between messages.
// POST /__test/later moves the clock on by a minute.
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import http from "node:http";
import path from "node:path";

let ahead = 0;
const now = Date.now.bind(Date);
Date.now = () => now() + ahead;

globalThis.WebSocketRequestResponsePair = class { constructor(q, a) { this.q = q; this.a = a; } };
globalThis.WebSocketPair = class { constructor() { this[0] = {}; this[1] = new Line(); this[0].line = this[1]; } };
const Plain = Response;
globalThis.Response = class extends Plain {                  // Node refuses to make a 101
  constructor(body, init = {}) { super(body, init.status === 101 ? { ...init, status: 200 } : init); this.webSocket = init.webSocket; }
};

class Line {                                                  // the server's end of one WebSocket
  readyState = 1; tags = []; auto = null; kept = null; early = [];
  serializeAttachment(v) { this.kept = structuredClone(v); }
  deserializeAttachment() { return structuredClone(this.kept); }
  send(s) { if (this.readyState !== 1) throw new Error("closed"); this.sock ? this.frame(1, Buffer.from(s)) : this.early.push(s); }
  close(code = 1000) { if (this.readyState > 1) return; this.readyState = 2; const b = Buffer.alloc(2); b.writeUInt16BE(code); this.frame(8, b); this.sock?.end(); }
  frame(op, d) {
    if (!this.sock?.writable) return;
    const h = d.length < 126 ? Buffer.from([128 | op, d.length]) : Buffer.from([128 | op, 126, d.length >> 8, d.length & 255]);
    this.sock.write(Buffer.concat([h, d]));
  }
  attach(sock) {
    this.sock = sock;
    this.early.forEach(s => this.send(s));
    let buf = Buffer.alloc(0);
    sock.on("data", x => {
      buf = Buffer.concat([buf, x]);
      while (buf.length >= 6) {
        let n = buf[1] & 127, at = 2;
        if (n === 126) { n = buf.readUInt16BE(2); at = 4; }
        if (buf.length < at + 4 + n) return;
        const mask = buf.subarray(at, at + 4), d = Buffer.from(buf.subarray(at + 4, at + 4 + n)).map((b, i) => b ^ mask[i % 4]);
        const op = buf[0] & 15; buf = buf.subarray(at + 4 + n);
        if (op === 9) this.frame(10, d);
        else if (op === 8) this.gone(d.length > 1 ? d.readUInt16BE(0) : 1005);     // like Cloudflare, no answer unless the program gives one
        else if (op === 1) {
          const s = d.toString();
          if (state.pair && s === state.pair.q) { this.auto = new Date(Date.now()); this.send(state.pair.a); }
          else Promise.resolve(home.webSocketMessage(this, s)).catch(e => { console.error(e); this.close(1011); });
        }
      }
    });
    sock.on("error", () => {});
    sock.on("close", () => {
      this.gone(1006);
      this.readyState = 3;
    });
  }
  gone(code) {
    if (lines.delete(this)) Promise.resolve(home.webSocketClose(this, code, "", code !== 1006)).catch(console.error);
  }
}

const lines = new Set(), store = new Map();
const state = {
  blockConcurrencyWhile: f => (ready = f()),
  storage: { get: async k => structuredClone(store.get(k)), put: async (k, v) => void store.set(k, structuredClone(v)) },
  acceptWebSocket: (ws, tags = []) => { ws.tags = tags; lines.add(ws); },
  getWebSockets: tag => [...lines].filter(w => !tag || w.tags.includes(tag)),
  setWebSocketAutoResponse: p => { state.pair = p; },
  getWebSocketAutoResponseTimestamp: ws => ws.auto,
};
const { default: worker, Home } = await import("../cloud/worker.js");
const [port, folder] = [+process.argv[2], process.argv[3]];
const env = { APP_KEY: process.env.APP_KEY, BOARD_SECRET: process.env.BOARD_SECRET, NAMES: process.env.NAMES,
              HUB: { idFromName: n => n, get: () => ({ fetch: async r => { calls++; await ready; return home.fetch(r); } }) } };
let ready, calls = 0, home = new Home(state, env);

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".ttf": "font/ttf", ".png": "image/png", ".webmanifest": "application/manifest+json" };
async function answer(q, body) {
  const url = `http://${q.headers.host}${q.url}`, p = new URL(url).pathname;
  if (p === "/__test/sleep") { home = new Home(state, env); await ready; return new Response("ok"); }
  if (p === "/__test/later") { ahead += 60000; return new Response("ok"); }
  if (p === "/__test/calls") return new Response(String(calls));
  if (folder && !p.startsWith("/api/") && p !== "/board") {
    const f = path.join(folder, path.normalize(p === "/" ? "/index.html" : p));
    const rules = (await readFile(path.join(folder, "_headers"), "utf8")).split("\n").slice(1).filter(l => l.trim()).map(l => l.trim().split(/:\s*(.*)/).slice(0, 2));
    try { return new Response(await readFile(f), { headers: [...rules, ["content-type", TYPES[path.extname(f)] || "text/plain"]] }); } catch {}
  }
  return worker.fetch(new Request(url, { method: q.method, headers: q.headers, body: body?.length ? body : undefined }), env);
}
const server = http.createServer(async (q, r) => {
  const parts = []; for await (const c of q) parts.push(c);
  try {
    const a = await answer(q, Buffer.concat(parts));
    r.writeHead(a.status, Object.fromEntries(a.headers)); r.end(Buffer.from(await a.arrayBuffer()));
  } catch (e) { console.error(e); r.writeHead(500); r.end(); }
});
server.on("upgrade", async (q, sock) => {
  const a = await answer(q);
  if (!a.webSocket) return sock.end(`HTTP/1.1 ${a.status} No\r\nContent-Length: 0\r\nConnection: close\r\n\r\n`);
  const key = createHash("sha1").update(q.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
  sock.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${key}\r\n\r\n`);
  a.webSocket.line.attach(sock);
});
server.listen(port, "127.0.0.1", () => console.log("ready"));
