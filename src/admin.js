/* Verwaltung: Abstimmung steuern, Zeit, Einstellungen, Exponate und Jury */
(function () {
  'use strict';
  const { $, esc, api, store, toast, fmtZahl } = A;
  const V = { pin: '', d: null, formGeladen: false, frage: {}, timer: null };

  const m = location.search.match(/[?&]pin=([0-9]+)/);
  if (m) { store.set('pin', m[1]); history.replaceState(null, '', location.pathname); }
  V.pin = store.get('pin') || '';
  const hdr = () => ({ 'X-Pin': V.pin });

  const zz = (n) => (n < 10 ? '0' : '') + n;
  function alsLokal(ms) {
    const d = new Date(ms);
    return d.getFullYear() + '-' + zz(d.getMonth() + 1) + '-' + zz(d.getDate()) + 'T' + zz(d.getHours()) + ':' + zz(d.getMinutes());
  }
  function ausLokal(text) {
    const t = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(text || '');
    return t ? new Date(+t[1], +t[2] - 1, +t[3], +t[4], +t[5]).getTime() : NaN;
  }

  async function laden() {
    clearTimeout(V.timer);
    if (!V.pin) { zeigePin(); return; }
    try {
      V.d = await api('GET', '/api/admin', undefined, hdr());
      zeichnen();
    } catch (e) {
      if (e.status === 403 || e.status === 429) { V.pin = ''; store.del('pin'); zeigePin(e.message); return; }
      toast(e.message);
    }
    V.timer = setTimeout(laden, 5000);
  }

  function zeigePin(fehler) {
    $('#admin').hidden = true;
    $('#pin-box').hidden = false;
    const f = $('#pin-fehler');
    f.hidden = !fehler;
    f.textContent = fehler || '';
    $('#pin-ein').focus();
  }

  function zeichnen() {
    const d = V.d;
    $('#pin-box').hidden = true;
    $('#admin').hidden = false;
    const namen = { open: 'Voting is open', closed: 'Voting is closed', revealed: 'Results are shown' };
    $('#phase-text').textContent = namen[d.phase];
    $('#phase-info').textContent = d.phase === 'open' ? 'Voting ends ' + A.fmtDatum(d.closeAt)
      : d.phase === 'closed' ? 'The stage can now show the results.' : 'All phones show the results.';
    $('#gast-url').textContent = d.url;
    $('#gast-hinweis').textContent = d.online
      ? 'This link is in the QR code. It works from anywhere, also on mobile data.'
      : 'This link is in the QR code. Guests must be on the same Wi-Fi as this laptop.';
    $('#statistik').textContent = A.anzahl(d.stats.guests, 'guests') + ' · ' + A.anzahl(d.stats.lots, 'objects') + ' · ' +
      A.anzahl(d.stats.coins, d.currency) + ' given by ' + A.anzahl(d.stats.bidders, 'guests');
    if (!V.formGeladen) {
      V.formGeladen = true;
      $('#zuschlag').value = alsLokal(d.closeAt);
      $('#e-ehren').value = d.honors;
      $('#e-ssid').value = d.wifiSsid;
      $('#e-pass').value = d.wifiPass;
      $('#e-url').value = d.guestUrl;
      $('#e-url').placeholder = d.autoUrl;
    }
    phaseKnoepfe();
    listen();
  }

  function knopf(act, text, klasse) {
    const fragt = V.frage[act];
    return '<button type="button" class="knopf ' + (fragt ? 'gefahr' : (klasse || '')) + '" data-act="' + act + '">' +
      (fragt ? 'Sure? Tap again' : text) + '</button>';
  }

  function phaseKnoepfe() {
    const ph = V.d.phase;
    let html = '';
    if (ph === 'open') html = knopf('schliessen', 'Close voting now', 'zweit');
    if (ph === 'closed') {
      html = knopf('freigeben', 'Show results on phones (skip stage)', 'zweit') +
        '<button type="button" class="knopf zweit" data-act="oeffnen">Reopen voting for 15 minutes</button>';
    }
    if (ph === 'revealed') html = knopf('verbergen', 'Hide results again', 'zweit');
    const box = $('#phase-knoepfe');
    if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; }
  }

  function listen() {
    const d = V.d, cur = esc(d.currency);
    $('#n-lose').textContent = '(' + d.lots.length + ')';
    $('#n-gaeste').textContent = '(' + d.guests.length + ')';
    const lose = d.lots.length
      ? '<thead><tr><th></th><th>No.</th><th>Title</th><th></th></tr></thead><tbody>' + d.lots.map((l) =>
        '<tr><td><img src="' + esc(l.thumb) + '" alt=""></td><td class="num">' + l.no + '</td><td>' + esc(l.title) + '</td>' +
        '<td class="num">' + loeschKnopf('los:' + l.id, 'Delete') + '</td></tr>').join('') + '</tbody>'
      : '<tbody><tr><td class="leise">No objects yet.</td></tr></tbody>';
    setzeHtml('#t-lose', lose);
    const gaeste = d.guests.length
      ? '<thead><tr><th>No.</th><th>Name</th><th class="num">' + cur + '</th><th></th></tr></thead><tbody>' + d.guests.map((g) =>
        '<tr><td class="num">' + g.paddle + '</td><td>' + esc(g.name) + '</td><td class="num">' + g.spent + '</td>' +
        '<td class="num">' + loeschKnopf('gast:' + g.paddle, 'Delete') + '</td></tr>').join('') + '</tbody>'
      : '<tbody><tr><td class="leise">Nobody has joined yet.</td></tr></tbody>';
    setzeHtml('#t-gaeste', gaeste);
    const res = d.results || [];
    $('#k-ergebnis').hidden = !res.length;
    if (res.length) {
      setzeHtml('#t-erg', '<thead><tr><th class="num">Place</th><th>Object</th><th>By</th><th class="num">' + cur + '</th></tr></thead><tbody>' +
        res.map((r) => '<tr><td class="num">' + r.place + (r.honored ? ' ★' : '') + '</td><td>' + esc(r.title) +
          '<br><span class="leise">No. ' + r.no + ' · ' + A.anzahl(r.bidders, 'guests') + '</span></td><td>' + esc(r.name) +
          '</td><td class="num">' + fmtZahl(r.coins) + '</td></tr>').join('') + '</tbody>');
    }
  }

  function loeschKnopf(key, text) {
    const fragt = V.frage[key];
    return '<button type="button" class="knopf ' + (fragt ? 'gefahr' : 'zweit') + '" data-act="loeschen" data-key="' + esc(key) + '">' +
      (fragt ? 'Sure?' : text) + '</button>';
  }

  function setzeHtml(sel, html) {
    const el = $(sel);
    if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
  }

  function fragen(key) {
    if (V.frage[key]) { delete V.frage[key]; return true; }
    V.frage[key] = true;
    setTimeout(() => { if (V.frage[key]) { delete V.frage[key]; zeichnen(); } }, 4000);
    zeichnen();
    return false;
  }

  async function senden(url, body, ok) {
    try {
      await api('POST', url, body, hdr());
      if (ok) toast(ok);
    } catch (e) {
      toast(e.message);
    }
    laden();
  }

  document.addEventListener('click', (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el || !V.d) return;
    const act = el.dataset.act;
    if (act === 'schliessen' && fragen(act)) senden('/api/admin/phase', { phase: 'closed' }, 'Voting closed.');
    if (act === 'freigeben' && fragen(act)) senden('/api/admin/phase', { phase: 'revealed' }, 'Results shown.');
    if (act === 'verbergen' && fragen(act)) senden('/api/admin/phase', { phase: 'closed' }, 'Results hidden.');
    if (act === 'oeffnen') { V.formGeladen = false; senden('/api/admin/phase', { phase: 'open', minutes: 15 }, 'Voting reopened for 15 minutes.'); }
    if (act === 'loeschen') {
      const key = el.dataset.key;
      if (!fragen(key)) return;
      const teile = key.split(':');
      if (teile[0] === 'los') senden('/api/admin/delete-lot', { id: teile[1] }, 'Object deleted.');
      else senden('/api/admin/delete-guest', { paddle: parseInt(teile[1], 10) }, 'Guest deleted.');
    }
  });

  document.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const id = ev.target.id;
    if (id === 'pin-form') {
      V.pin = $('#pin-ein').value.trim();
      store.set('pin', V.pin);
      laden();
    } else if (id === 'f-zuschlag') {
      const ms = ausLokal($('#zuschlag').value);
      if (isNaN(ms)) { toast('Please enter a date and a time.'); return; }
      const hinweis = V.d && V.d.phase !== 'open' && ms > Date.now() ? ' To let people vote again, also tap “Reopen voting”.' : '';
      V.formGeladen = false;
      senden('/api/admin/settings', { closeAt: ms }, 'Time saved.' + hinweis);
    } else if (id === 'f-einst') {
      V.formGeladen = false;
      senden('/api/admin/settings', {
        honors: parseInt($('#e-ehren').value, 10) || 3,
        wifiSsid: $('#e-ssid').value, wifiPass: $('#e-pass').value, guestUrl: $('#e-url').value.trim()
      }, 'Settings saved.');
    } else if (id === 'f-reset') {
      if ($('#r-text').value.trim().toUpperCase() !== 'RESET') { toast('Please type RESET.'); return; }
      $('#r-text').value = '';
      V.formGeladen = false;
      senden('/api/admin/reset', { confirm: 'RESET' }, 'Everything has been reset.');
    }
  });

  setInterval(() => {
    if (!V.d) return;
    const ms = V.d.closeAt - Date.now();
    $('#uhr').textContent = V.d.phase === 'open' && ms > 0 ? 'Voting ends in ' + A.fmtDauer(ms) : V.d.phase === 'revealed' ? 'Results are shown' : 'Voting is closed';
  }, 1000);

  laden();
})();
