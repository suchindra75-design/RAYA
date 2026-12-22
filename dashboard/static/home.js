// The Home tab: one switchboard. A key shows what the ESP32 reported, never just what was tapped.
// Uses $, api, say and receive's messages from app.html.
(() => {
  const PIC = {
    light: '<path d="M9 17h6M10 20.5h4M12 3a6 6 0 0 0-3.6 10.8c.6.5.6 1.2.6 1.7h6c0-.5 0-1.2.6-1.7A6 6 0 0 0 12 3z"/>',
    switch: '<path d="M12 3.5v8M7 6.7a7.3 7.3 0 1 0 10 0"/>',
    charge: '<path d="M13 3 6 13.5h5.5L11 21l7-10.5h-5.5z"/>',
    fan: '<g class="blades"><path d="M12 12C9 9 9.5 3.5 12.5 3.5s4 4.5-.5 8.5z"/><path d="M12 12c4-1.1 8.6 2 7.1 4.6S13.3 17.9 12 12z"/><path d="M12 12c-1.1 4-6 6.5-7.5 3.9S7.7 10.7 12 12z"/></g><circle cx="12" cy="12" r="1.3"/>',
  };
  const board = $('board'), busy = new Set();
  let home = { online: false, ready: false, devices: [] }, renaming = false, note = '';

  function draw() {
    const { devices, online, ready } = home, on = devices.filter(d => d.on).length;
    $('homestate').textContent = note || (renaming ? 'Tap a name to change it. Raya uses these names too.' : linked === null ? 'Connecting…' : !linked ? 'Can’t reach Raya. Trying again…'
      : !ready ? 'No ESP32 set up yet. The switches work once it’s connected.'
      : !online ? 'The ESP32 isn’t connected. Check its power and Wi-Fi.'
      : !on ? 'Everything is off' : on === 1 ? `${devices.find(d => d.on).name} is on` : `${on} things are on`);
    $('homestate').classList.toggle('trouble', !!note);
    $('alloff').hidden = renaming || !online || !on;
    $('rename').textContent = renaming ? 'Done' : 'Rename';
    board.classList.toggle('dead', !linked || !online);
    if (renaming) return;
    if (board.childElementCount !== devices.length || board.querySelector('input')) build();
    for (const d of devices) {
      const k = board.querySelector(`[data-id="${d.id}"]`), wait = busy.has(d.id);
      k.classList.toggle('on', wait ? k.dataset.want === '1' : !!d.on);
      k.classList.toggle('wait', wait);
      k.setAttribute('aria-checked', String(!!d.on));
      k.setAttribute('aria-disabled', String(!linked || !online));
      k.querySelector('.name').textContent = d.name;
      k.querySelector('.is').textContent = !linked || !online ? '' : wait ? 'Switching' : d.on ? 'On' : 'Off';
    }
  }
  function build() {
    board.replaceChildren(...home.devices.map(d => {
      const k = document.createElement(renaming ? 'label' : 'button');
      k.className = 'key ' + d.kind; k.dataset.id = d.id;
      k.innerHTML = `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${PIC[d.kind]}</svg>`;
      if (renaming) {
        const i = document.createElement('input');
        i.value = d.name; i.maxLength = 24; i.setAttribute('aria-label', `Name for ${d.name}`); i.enterKeyHint = 'done';
        i.onchange = () => rename(d, i);
        i.onkeydown = e => { if (e.key === 'Enter') i.blur(); };
        k.append(i);
      } else {
        k.type = 'button'; k.setAttribute('role', 'switch');
        for (const c of ['name', 'is']) { const s = document.createElement('span'); s.className = c; k.append(s); }
        k.onclick = () => flip(k, d.id);
      }
      return k;
    }));
  }

  let noteTimer = 0;
  function tell(text) {
    note = text; clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { note = ''; draw(); }, 6000);
    draw();
  }
  async function send(path, body) {
    let r, d = {};
    try { r = await api(`/api/home/${path}`, body); d = await r.json(); }
    catch { return 'Raya didn’t answer, so check the device itself.'; }
    if (d.devices) home = d;
    return r.ok ? '' : d.text || 'That didn’t work. Try again.';
  }
  async function flip(key, id) {
    if (busy.has(id)) return;
    if (!home.online) return tell(home.ready ? 'Not switched. The ESP32 isn’t connected.' : 'Not switched. No ESP32 is set up yet.');
    const want = !home.devices.find(d => d.id === id).on;
    note = ''; busy.add(id); key.dataset.want = want ? '1' : '0';
    navigator.vibrate?.(12);
    draw();
    const wrong = await send('set', { id, on: want });
    busy.delete(id);
    wrong ? tell(wrong) : draw();
  }
  async function rename(d, input) {
    const wrong = await send('rename', { id: d.id, name: input.value });
    if (wrong) { input.value = d.name; tell(wrong); } else d.name = input.value.trim();
  }

  $('alloff').onclick = async () => {
    $('alloff').disabled = true;
    const wrong = await send('set', { id: 'all', on: false });
    $('alloff').disabled = false;
    wrong ? tell(wrong) : draw();
  };
  $('rename').onclick = () => { renaming = !renaming; note = ''; build(); draw(); };

  let linked = null;                                     // null while connecting, before we know
  window.homeChanged = m => { home = m; draw(); };
  window.homeLink = up => { linked = up; draw(); };
  draw();
})();
