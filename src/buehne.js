/* Bühne: Diashow, Countdown und QR-Code; um Mitternacht die Siegerehrung */
(function () {
  'use strict';
  const { $, esc, api, store, toast, fmtZahl } = A;

  const B = {
    st: null, lots: [], rev: 0, offset: 0, pin: '', idx: -1, timer: null, seen: null, queue: [], qrUrl: '',
    modus: 'live', slides: null, si: 0, busy: false, ac: null, wlan: '', zuschlagFrage: false
  };

  const m = location.search.match(/[?&]pin=([0-9]+)/);
  if (m) { store.set('pin', m[1]); history.replaceState(null, '', location.pathname); }
  B.pin = store.get('pin') || '';
  const pinHdr = () => ({ 'X-Pin': B.pin });

  /* ---------- Laden ---------- */
  function laden() {
    api('GET', '/api/state?rev=' + B.rev).then((st) => {
      B.offset = st.now - Date.now();
      if (st.lots) {
        const erstesMal = !B.seen;
        B.seen = B.seen || {};
        st.lots.forEach((l) => {
          if (!B.seen[l.id]) { B.seen[l.id] = 1; if (!erstesMal) B.queue.push(l.id); }
        });
        B.lots = st.lots;
        B.rev = st.rev;
      }
      B.st = st;
      zeichneLive();
      phaseWechsel();
    }).catch(() => { /* nächster Versuch gleich */ }).then(() => setTimeout(laden, 3000));
  }

  function ladeAdmin() {
    if (!B.pin) return;
    api('GET', '/api/admin', undefined, pinHdr()).then((d) => {
      const text = d.wifiSsid ? 'Wi-Fi: ' + d.wifiSsid + (d.wifiPass ? ' · Password: ' + d.wifiPass : '') : '';
      if (text !== B.wlan) { B.wlan = text; $('#wlan').textContent = text; $('#wlan').hidden = !text; }
    }).catch((e) => { if (e.status === 403) { B.pin = ''; store.del('pin'); } });
  }

  /* ---------- Live-Ansicht ---------- */
  function zeichneLive() {
    const st = B.st;
    $('#z-bieter').textContent = fmtZahl(st.stats.guests);
    $('#z-lose').textContent = fmtZahl(st.stats.lots);
    $('#z-taler').textContent = fmtZahl(st.stats.coins);
    $('#z-taler-name').textContent = st.currency.charAt(0).toUpperCase() + st.currency.slice(1) + ' given';
    if (st.guestUrl !== B.qrUrl) {
      B.qrUrl = st.guestUrl;
      $('#qr').innerHTML = A.qrSvg(st.guestUrl, { label: 'QR code to join', fg: '#1f1517', bg: '#fbf8f2', border: 2 });
      $('#url').textContent = A.ohneSchema(st.guestUrl);
    }
    if (!B.lots.length) zeigeLeer();
    else if (B.idx < 0 || B.queue.length && !B.timerNeu) naechstes();
  }

  function zeigeLeer() {
    clearTimeout(B.timer);
    B.idx = -1;
    const spot = $('#spot');
    if (spot.dataset.leer) return;
    spot.dataset.leer = '1';
    spot.innerHTML = '<div class="leere-wand">No objects yet.<br>Scan the code and add yours!</div>';
  }

  function naechstes() {
    clearTimeout(B.timer);
    B.timerNeu = false;
    if (!B.lots.length) { zeigeLeer(); return; }
    let lot = null;
    while (B.queue.length && !lot) {
      const id = B.queue.shift();
      lot = B.lots.find((l) => l.id === id) || null;
    }
    const neu = !!lot;
    if (!lot) {
      B.idx = (B.idx + 1) % B.lots.length;
      lot = B.lots[B.idx];
    }
    zeigeLos(lot, neu);
    const nach = B.lots[(B.idx + 1) % B.lots.length];
    if (nach) new Image().src = nach.img;
    B.timerNeu = neu;
    B.timer = setTimeout(naechstes, neu ? 10000 : 7000);
  }

  function zeigeLos(lot, neu) {
    const img = new Image();
    img.onload = img.onerror = () => {
      const spot = $('#spot');
      delete spot.dataset.leer;
      spot.classList.remove('wechsel');
      void spot.offsetWidth;
      spot.innerHTML = '<div class="rahmen"><img src="' + esc(lot.img) + '" alt=""></div>' +
        '<div class="schild"><div class="losnr">No. ' + lot.no + (neu ? ' <span class="neu">New</span>' : '') + '</div>' +
        '<h2 class="titel">' + esc(lot.title) + '</h2><p class="von">Owner: secret until the results</p></div>';
      spot.classList.add('wechsel');
    };
    img.src = lot.img;
  }

  setInterval(() => {
    const st = B.st;
    if (!st) return;
    const ms = st.closeAt - (Date.now() + B.offset);
    const weit = ms > 86400000;
    $('#cd-label').textContent = weit ? 'Voting ends' : 'Voting ends in';
    const cd = $('#cd');
    cd.textContent = st.phase !== 'open' || ms <= 0 ? '00:00:00' : weit ? A.fmtDatum(st.closeAt) : A.fmtDauer(ms);
    cd.classList.toggle('datum', weit && st.phase === 'open');
  }, 250);

  /* ---------- Phasen ---------- */
  function phaseWechsel() {
    const ph = B.st.phase;
    if (ph === 'open') {
      if (B.modus !== 'live') {
        B.modus = 'live'; B.slides = null; B.busy = false;
        $('#show').hidden = true; $('#live').hidden = false;
        document.body.classList.remove('zeigt');
      }
      return;
    }
    if (B.modus === 'show') return;
    if (ph === 'closed' && B.modus !== 'wartet') { B.modus = 'wartet'; zeigeWarten(); }
    if (ph === 'revealed' && B.modus !== 'fertig') { B.modus = 'fertig'; zeigeFertig(); }
  }

  function buehneZeigen(html) {
    $('#live').hidden = true;
    document.body.classList.add('zeigt');
    const show = $('#show');
    show.hidden = false;
    show.innerHTML = html;
  }

  function statistikText(stats) {
    return A.anzahl(stats.lots, 'objects') + ' · ' + A.anzahl(stats.coins, esc(B.st.currency)) + ' from ' + A.anzahl(stats.bidders, 'guests');
  }

  function zeigeWarten(fehler) {
    buehneZeigen('<div class="folie">' + A.rosette('?') + '<h1>Voting is closed.</h1><p>' + statistikText(B.st.stats) + '</p>' +
      (B.pin && !fehler
        ? '<button class="knopf" type="button" id="start">Show results</button><p class="tipp">or press Space</p>'
        : '<form class="pin-form" id="pin-form"><input id="pin-ein" inputmode="numeric" autocomplete="off" placeholder="Admin PIN" aria-label="Admin PIN">' +
          '<button class="knopf klein" type="submit">Unlock</button></form>' +
          '<p class="tipp">' + (fehler ? esc(fehler) : 'The PIN is shown in the Terminal window on the laptop.') + '</p>') +
      '</div>');
    const s = $('#start');
    if (s) s.focus();
  }

  function zeigeFertig() {
    const res = (B.st.results || []).filter((r) => r.honored);
    B.slides = [{ t: 'ende', res: res }];
    B.si = 0;
    zeigeFolie();
  }

  async function starteShow() {
    if (B.modus === 'show') return;
    audioAn();
    try {
      const d = await api('GET', '/api/admin', undefined, pinHdr());
      if (d.phase === 'open') { toast('Voting is still open.'); return; }
      B.slides = baueFolien(d.results || [], d);
      B.si = 0;
      B.modus = 'show';
      zeigeFolie();
    } catch (e) {
      if (e.status === 403) { B.pin = ''; store.del('pin'); zeigeWarten('Wrong PIN. Please try again.'); }
      else toast(e.message);
    }
  }

  function baueFolien(res, d) {
    const gruppen = {};
    res.forEach((r) => { if (r.honored) (gruppen[r.place] = gruppen[r.place] || []).push(r); });
    const plaetze = Object.keys(gruppen).map(Number).sort((a, b) => b - a);
    const f = [{ t: 'intro', stats: d.stats }];
    plaetze.forEach((p) => { if (p > 1) f.push({ t: 'platz', p: p, lose: gruppen[p] }); });
    if (gruppen[1]) { f.push({ t: 'ruf' }); f.push({ t: 'sieg', lose: gruppen[1] }); }
    else f.push({ t: 'leer' });
    f.push({ t: 'ende', res: res.filter((r) => r.honored) });
    return f;
  }

  function losFolie(r) {
    const cur = esc(B.st.currency);
    return '<figure class="folie-los"><div class="rahmen"><img src="' + esc(r.img) + '" alt="">' + A.rosette(r.place, 'angeheftet pop') + '</div><figcaption class="schild">' +
      '<div class="losnr">No. ' + r.no + '</div><div class="titel">' + esc(r.title) + '</div>' +
      '<p class="taler">' + A.anzahl(r.coins, cur) + ' from ' + A.anzahl(r.bidders, 'guests') + '</p>' +
      '<p class="von">by <b>' + esc(r.name) + '</b></p></figcaption></figure>';
  }

  function ehrenZeile(r) {
    return '<li><span class="platz">' + r.place + '</span><img src="' + esc(r.thumb) + '" alt="">' +
      '<span><b>' + esc(r.title) + '</b><span>No. ' + r.no + ' · by ' + esc(r.name) + '</span></span>' +
      '<span class="anz">' + fmtZahl(r.coins) + ' ' + esc(B.st.currency) + '</span></li>';
  }

  function zeigeFolie() {
    const f = B.slides[B.si];
    let html = '';
    if (f.t === 'intro') {
      html = '<div class="folie">' + A.rosette('?') + '<h1>All votes are counted.</h1><p>' + statistikText(f.stats) + '</p>' +
        '<p class="tipp">Press Space, an arrow key or click to continue</p></div>';
    } else if (f.t === 'platz') {
      html = '<div class="folie"><h2>' + A.ordinal(f.p) + ' place' + (f.lose.length > 1 ? ' (tie)' : '') + '</h2>' +
        '<div class="folie-lose">' + f.lose.map(losFolie).join('') + '</div></div>';
    } else if (f.t === 'ruf') {
      html = '<div class="folie"><h2>And the winner is …</h2>' + A.rosette(1, 'zittert') + '<div class="ruf" id="ruf"></div></div>';
    } else if (f.t === 'sieg') {
      html = '<div class="folie sieg"><h1>Winner!</h1>' + (f.lose.length > 1 ? '<h2>It’s a tie!</h2>' : '') +
        '<div class="folie-lose">' + f.lose.map(losFolie).join('') + '</div></div>';
    } else if (f.t === 'leer') {
      html = '<div class="folie">' + A.rosette('?') + '<h1>Nobody gave any coins.</h1><p>There is no winner this time.</p></div>';
    } else {
      html = '<div class="folie"><h1>The winners</h1>' +
        (f.res.length ? '<ol class="ehren">' + f.res.map(ehrenZeile).join('') + '</ol>' : '') +
        '<p>See all results on your phone.</p></div>';
    }
    buehneZeigen(html);
    if (f.t === 'ruf') rufen();
    if (f.t === 'sieg') {
      const show = $('#show');
      show.classList.remove('blitz');
      void show.offsetWidth;
      show.classList.add('blitz');
      freigeben();
    }
  }

  function rufen() {
    B.busy = true;
    const ruf = $('#ruf');
    trommel(3.3);
    ['3', '2', '1'].forEach((z, i) => setTimeout(() => {
      if (B.modus === 'show' && ruf) ruf.innerHTML = '<span>' + z + ' …</span>';
    }, 350 + i * 1000));
    setTimeout(() => {
      if (B.modus !== 'show') return;
      tusch();
      B.busy = false;
      B.si++;
      zeigeFolie();
    }, 3500);
  }

  function freigeben() {
    api('POST', '/api/admin/phase', { phase: 'revealed' }, pinHdr()).catch((e) => toast('Could not show results: ' + e.message));
  }

  /* ---------- Ton: Trommelwirbel und Tusch aus dem Browser ---------- */
  function audioAn() {
    try {
      if (!B.ac) B.ac = new (window.AudioContext || window.webkitAudioContext)();
      if (B.ac.state === 'suspended') B.ac.resume();
    } catch (e) { B.ac = null; }
  }
  function rauschen(ac, sekunden, abfall) {
    const len = Math.floor(ac.sampleRate * sekunden), buf = ac.createBuffer(1, len, ac.sampleRate), d = buf.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, abfall);
    return buf;
  }
  function trommel(dauer) {
    const ac = B.ac;
    if (!ac) return;
    try {
      const t0 = ac.currentTime, schlag = rauschen(ac, 0.045, 3), n = Math.floor(dauer / 0.05);
      for (let i = 0; i < n; i++) {
        const src = ac.createBufferSource(), bp = ac.createBiquadFilter(), g = ac.createGain();
        src.buffer = schlag; bp.type = 'bandpass'; bp.frequency.value = 850 + Math.random() * 120; bp.Q.value = 0.8;
        g.gain.value = 0.12 + 0.55 * (i / n) + (i % 2 ? 0 : 0.06);
        src.connect(bp); bp.connect(g); g.connect(ac.destination);
        src.start(t0 + i * 0.05);
      }
    } catch (e) { /* ohne Ton */ }
  }
  function tusch() {
    const ac = B.ac;
    if (!ac) return;
    try {
      const t = ac.currentTime;
      const becken = ac.createBufferSource(), hp = ac.createBiquadFilter(), g = ac.createGain();
      becken.buffer = rauschen(ac, 1.8, 2.5); hp.type = 'highpass'; hp.frequency.value = 3200; g.gain.value = 0.55;
      becken.connect(hp); hp.connect(g); g.connect(ac.destination); becken.start(t);
      const o = ac.createOscillator(), og = ac.createGain();
      o.type = 'sine';
      o.frequency.setValueAtTime(120, t);
      o.frequency.exponentialRampToValueAtTime(45, t + 0.4);
      og.gain.setValueAtTime(0.0001, t);
      og.gain.exponentialRampToValueAtTime(0.9, t + 0.01);
      og.gain.exponentialRampToValueAtTime(0.0001, t + 0.7);
      o.connect(og); og.connect(ac.destination); o.start(t); o.stop(t + 0.75);
    } catch (e) { /* ohne Ton */ }
  }

  /* ---------- Steuerung ---------- */
  function weiter() {
    if (B.modus === 'wartet') { if (B.pin) starteShow(); return; }
    if (B.modus !== 'show' || B.busy) return;
    if (B.si < B.slides.length - 1) { B.si++; zeigeFolie(); }
  }
  function zurueck() {
    if (B.modus !== 'show' || B.busy || B.si === 0) return;
    B.si--;
    if (B.slides[B.si].t === 'ruf') B.si--;
    zeigeFolie();
  }
  function vollbild() {
    const el = document.documentElement;
    try {
      if (document.fullscreenElement) document.exitFullscreen();
      else if (el.requestFullscreen) el.requestFullscreen();
    } catch (e) { /* egal */ }
  }

  document.addEventListener('keydown', (ev) => {
    if (ev.target.matches && ev.target.matches('input')) return;
    if ([' ', 'Enter', 'ArrowRight', 'PageDown'].indexOf(ev.key) >= 0) { ev.preventDefault(); weiter(); }
    else if (['ArrowLeft', 'PageUp'].indexOf(ev.key) >= 0) { ev.preventDefault(); zurueck(); }
    else if (ev.key === 'f') vollbild();
  });
  $('#show').addEventListener('click', (ev) => {
    if (ev.target.id === 'start') { starteShow(); return; }
    if (ev.target.closest('button, input, form, a')) return;
    weiter();
  });
  $('#show').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const v = ($('#pin-ein').value || '').trim();
    if (!v) return;
    B.pin = v;
    store.set('pin', v);
    starteShow();
  });
  $('#b-voll').addEventListener('click', vollbild);
  $('#b-zuschlag').addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    if (!B.st || B.st.phase !== 'open') { toast('Voting is already closed.'); return; }
    if (!B.pin) { toast('The stage needs the admin PIN for this. Open it with the link from the Terminal.'); return; }
    if (!B.zuschlagFrage) {
      B.zuschlagFrage = true;
      btn.textContent = 'Really close voting now?';
      setTimeout(() => { B.zuschlagFrage = false; btn.textContent = 'Close voting'; }, 4000);
      return;
    }
    B.zuschlagFrage = false;
    btn.textContent = 'Close voting';
    try {
      await api('POST', '/api/admin/phase', { phase: 'closed' }, pinHdr());
      B.rev = 0;
    } catch (e) { toast(e.message); }
  });

  laden();
  ladeAdmin();
  setInterval(ladeAdmin, 20000);
})();
