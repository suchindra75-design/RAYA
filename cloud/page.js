// The Home tab on its own: pairs once with the code from the Mac, then keeps one line open while it's on screen.
const $ = id => document.getElementById(id);
const api = (path, body) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  .then(r => { if (r.status === 401) unpaired(); return r; });

function unpaired(why) {
  $('home').hidden = true; $('unpaired').hidden = false;
  if (why) $('why').textContent = why;
}

(() => {
  let ws = null, retry = 0, wait = 1000, heard = 0;

  async function start() {
    const key = new URLSearchParams(location.hash.slice(1)).get('k');       // never sent as part of an address
    if (key) {
      history.replaceState(null, '', '/');
      try { if (!(await api('/api/pair', { key })).ok) return unpaired('That code is no longer valid. Get a new one on the Mac:'); }
      catch { return unpaired('No connection. Check this phone’s internet, then scan the code again.'); }
    }
    $('home').hidden = false;
    connect();
  }

  async function connect() {
    clearTimeout(retry);
    if (ws || document.hidden) return;
    const s = ws = new WebSocket(location.origin.replace(/^http/, 'ws') + '/api/live');
    s.onmessage = e => { heard = Date.now(); wait = 1000; homeChanged(JSON.parse(e.data)); homeLink(true); };
    s.onclose = async () => {
      if (ws !== s) return;
      ws = null; homeLink(false);
      if (document.hidden) return;
      try { if ((await fetch('/api/state')).status === 401) return unpaired(); } catch {}
      retry = setTimeout(connect, wait); wait = Math.min(wait * 2, 15000);
    };
  }
  function drop() { const s = ws; ws = null; s?.close(); homeLink(false); }

  setInterval(() => {                                    // asking is also how a board that lost power shows as gone
    if (ws?.readyState !== 1 || document.hidden) return;
    if (Date.now() - heard > 32000) { drop(); return connect(); }
    ws.send('look');
  }, 12000);
  document.addEventListener('visibilitychange', () => {
    if (!$('unpaired').hidden) return;
    if (document.hidden) { clearTimeout(retry); drop(); } else { wait = 1000; connect(); }
  });
  addEventListener('online', () => { if ($('unpaired').hidden) { drop(); connect(); } });
  addEventListener('hashchange', () => { if (location.hash.includes('k=')) { $('unpaired').hidden = true; drop(); start(); } });
  addEventListener('DOMContentLoaded', start);
})();
