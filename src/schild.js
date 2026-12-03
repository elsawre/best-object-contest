/* Eingangsschild: A4 mit QR-Codes für WLAN und Wettbewerb */
(function () {
  'use strict';
  const { $, esc, api, store, fmtZuschlag } = A;

  const m = location.search.match(/[?&]pin=([0-9]+)/);
  if (m) { store.set('pin', m[1]); history.replaceState(null, '', location.pathname); }

  function box(nr, titel, qrText, zeilen) {
    return '<div class="qr-box"><h2>' + nr + ' · ' + esc(titel) + '</h2>' +
      '<div class="qr">' + A.qrSvg(qrText, { label: titel, fg: '#1f1517', bg: '#fbf8f2', border: 2 }) + '</div>' +
      zeilen.map((z) => '<p' + (z.fest ? ' class="fest"' : '') + '>' + esc(z.text) + '</p>').join('') + '</div>';
  }

  function pinFragen(fehler) {
    $('#qr-paar').innerHTML = '<form class="qr-box" id="pin-form"><h2>Admin PIN</h2><p>' +
      esc(fehler || 'You find it in the Terminal window on the laptop.') + '</p>' +
      '<input id="pin-ein" inputmode="numeric" autocomplete="off" aria-label="Admin PIN">' +
      '<button class="knopf klein" type="submit">Continue</button></form>';
  }

  async function laden() {
    const pin = store.get('pin') || '';
    if (!pin) { pinFragen(); return; }
    try {
      const d = await api('GET', '/api/admin', undefined, { 'X-Pin': pin });
      let html = '';
      if (d.wifiSsid) {
        html += box(1, 'Join the Wi-Fi', A.wlanText(d.wifiSsid, d.wifiPass), [
          { text: 'Network: ' + d.wifiSsid, fest: true },
          { text: d.wifiPass ? 'Password: ' + d.wifiPass : 'No password', fest: !!d.wifiPass }
        ]);
      }
      html += box(d.wifiSsid ? 2 : 1, 'Open the contest', d.url, [
        { text: 'Scan with your phone camera' },
        { text: A.ohneSchema(d.url), fest: true }
      ]);
      $('#qr-paar').innerHTML = html;
      $('#schritt-taler').textContent = 'Give your ' + d.budget + ' ' + d.currency + ' to your favorite objects. Voting ends ' + fmtZuschlag(d.closeAt) + '.';
      $('#fuss-zeit').textContent = 'Winners are announced ' + fmtZuschlag(d.closeAt) + '.';
    } catch (e) {
      if (e.status === 403) { store.del('pin'); pinFragen('Wrong PIN.'); }
      else $('#qr-paar').innerHTML = '<p>' + esc(e.message) + '</p>';
    }
  }

  document.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const v = ($('#pin-ein').value || '').trim();
    if (v) { store.set('pin', v); laden(); }
  });
  $('#drucken').addEventListener('click', () => window.print());
  laden();
})();
