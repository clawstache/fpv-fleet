// Read `version` + `diff all` from a Betaflight FC plugged into THIS computer, via Chrome Web Serial.
// Read-only: enters CLI with '#', runs `version` and `diff all`, then `exit` (reboot, no save).
// Requires a secure context (HTTPS or localhost).
(function () {
  const btn = document.getElementById('ws-read');
  if (!btn) return;
  const status = document.getElementById('ws-status');
  const out = document.getElementById('ws-result');
  const say = (t) => { status.textContent = t; };

  if (!('serial' in navigator)) {
    btn.disabled = true;
    say(window.isSecureContext
      ? 'This browser has no Web Serial. Use desktop Chrome or Edge.'
      : 'Web Serial needs HTTPS (or localhost). Open the app via its secure (HTTPS) address.');
    return;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  btn.addEventListener('click', async () => {
    let port, reader, writer;
    let buf = '', last = Date.now(), reading = true;
    const dec = new TextDecoder();
    const enc = new TextEncoder();
    btn.disabled = true; out.innerHTML = '';
    try {
      port = await navigator.serial.requestPort();
    } catch (e) { say('No port chosen.'); btn.disabled = false; return; }
    try {
      await port.open({ baudRate: 115200 });
      writer = port.writable.getWriter();
      reader = port.readable.getReader();
      const pump = (async () => {
        try {
          while (reading) {
            const { value, done } = await reader.read();
            if (done) break;
            if (value) { buf += dec.decode(value, { stream: true }); last = Date.now(); }
          }
        } catch (e) { /* port closed */ }
      })();
      const idle = async (gap, max) => {
        const start = Date.now(); last = Date.now();
        while (Date.now() - last < gap && Date.now() - start < max) await sleep(100);
      };
      say('Entering CLI…');
      await writer.write(enc.encode('#')); await sleep(1000); buf = '';
      for (const cmd of ['version', 'diff all']) {
        say(`Running ${cmd}…`);
        await writer.write(enc.encode(cmd + '\r\n'));
        await idle(2500, 25000);
      }
      const text = buf;
      await writer.write(enc.encode('exit\r\n')); await sleep(300);
      reading = false;
      try { await reader.cancel(); } catch (e) {}
      reader.releaseLock(); writer.releaseLock();
      await port.close();
      await pump;
      if (!text.includes('diff all') || !text.includes('board_name')) {
        say(`No usable CLI output (${text.length} bytes). Close Betaflight Configurator and try again.`);
        btn.disabled = false; return;
      }
      say(`Read ${text.length} bytes. Saving…`);
      const fd = new FormData();
      fd.append('text', text);
      fd.append('note', document.getElementById('ws-note').value || '');
      fd.append('drone', document.getElementById('ws-drone').value || '');
      const r = await fetch('/snapshot/import', { method: 'POST', body: fd, headers: { 'HX-Request': 'true' }, credentials: 'same-origin' });
      out.innerHTML = await r.text();
      say(r.ok ? 'Done. The FC rebooted (no settings were saved to it).' : `Save failed (HTTP ${r.status}).`);
    } catch (e) {
      say('Serial error: ' + e.message + ' — is Betaflight Configurator still connected?');
      try { reading = false; if (reader) { await reader.cancel(); reader.releaseLock(); } if (writer) writer.releaseLock(); if (port) await port.close(); } catch (e2) {}
    }
    btn.disabled = false;
  });
})();
