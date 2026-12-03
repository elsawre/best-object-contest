/* Gäste-App: Jurykarte holen, Exponat einreichen, Taler vergeben, Ergebnis ansehen */
(function () {
  'use strict';
  const { $, $$, esc, api, store, toast, fmtZahl } = A;
  const NEU_MS = 15 * 60 * 1000;

  const VITRINE = '<svg class="vitrine" viewBox="0 0 240 200" aria-hidden="true"><defs>' +
    '<linearGradient id="kegel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffe9b0" stop-opacity=".5"/><stop offset="1" stop-color="#ffe9b0" stop-opacity="0"/></linearGradient>' +
    '<linearGradient id="glas" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".2"/><stop offset=".55" stop-color="#fff" stop-opacity=".04"/><stop offset="1" stop-color="#fff" stop-opacity=".14"/></linearGradient>' +
    '<linearGradient id="sockel" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#efe6d6"/><stop offset="1" stop-color="#c7b89f"/></linearGradient></defs>' +
    '<polygon points="104,0 136,0 198,176 42,176" fill="url(#kegel)"/>' +
    '<ellipse cx="120" cy="190" rx="78" ry="7" fill="#000" opacity=".35"/>' +
    '<rect x="80" y="112" width="80" height="76" fill="url(#sockel)"/><rect x="74" y="105" width="92" height="9" rx="1" fill="#f6efe3"/>' +
    '<rect x="81" y="38" width="78" height="67" fill="url(#glas)" stroke="#cfa95a" stroke-width="2.5"/>' +
    '<path d="M88 44h20L88 72z" fill="#fff" opacity=".2"/>' +
    '<text x="120" y="95" text-anchor="middle" font-family="Bodoni Moda, Didot, Georgia, serif" font-style="italic" font-weight="700" font-size="50" fill="#e3c37a">?</text></svg>';
  const KAMERA = '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M6 16a3 3 0 0 1 3-3h6l3-5h12l3 5h6a3 3 0 0 1 3 3v21a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3z"/><circle cx="24" cy="26" r="8"/></svg>';

  const G = {
    token: store.get('bieter') || '', tab: store.get('tab') || '',
    st: null, lots: [], rev: 0, offset: 0, offline: false,
    bids: {}, bidsLoaded: false, adoptBids: false, seq: 0, saves: 0, dirty: false, saving: false,
    draft: null, draftTitle: '', editing: false, preparing: false, uploading: false, confirmWithdraw: false,
    login: false, sig: '', lbId: null, lbErg: false, sheet: false, sheetNeu: false, confirmLogout: false,
    closingPoll: false, karteNachLaden: false
  };
  const hdr = () => (G.token ? { 'X-Bieter': G.token } : {});
  const cfg = () => G.st || { budget: 100, currency: 'coins', step: 10, phase: 'open' };
  const spent = () => Object.keys(G.bids).reduce((s, k) => s + G.bids[k], 0);
  const rest = () => cfg().budget - spent();
  const myLot = () => G.lots.find((l) => l.mine) || null;
  const istNeu = (l) => Date.now() - l.born < NEU_MS;

  /* ---------- Laden (alle 4 Sekunden) ---------- */
  let pollTimer = null;
  function jetztLaden() { clearTimeout(pollTimer); pollTimer = setTimeout(laden, 30); }
  function laden() {
    clearTimeout(pollTimer);
    const seqAtReq = G.seq, savesAtReq = G.saves, tokenAtReq = G.token;
    api('GET', '/api/state?rev=' + G.rev, undefined, hdr()).then((st) => {
      if (tokenAtReq !== G.token) return;
      G.offline = false;
      G.offset = st.now - Date.now();
      if (G.token && !st.me) {
        tokenVergessen('Your guest card is no longer valid. Please join again.');
        return;
      }
      if (st.lots) {
        const now = Date.now();
        G.lots = st.lots.map((l) => Object.assign(l, { born: now - l.ago }));
        G.rev = st.rev;
        const ids = {};
        G.lots.forEach((l) => { ids[l.id] = 1; });
        Object.keys(G.bids).forEach((k) => { if (!ids[k]) delete G.bids[k]; });
      }
      if (st.me) {
        const frei = !G.dirty && !G.saving && G.seq === seqAtReq && G.saves === savesAtReq;
        if (!G.bidsLoaded || G.adoptBids || frei) {
          G.bids = Object.assign({}, st.me.bids);
          G.bidsLoaded = true;
          G.adoptBids = false;
        }
      }
      if (G.st && G.st.phase !== 'revealed' && st.phase === 'revealed' && st.me) G.tab = 'ergebnis';
      if (st.phase === 'open' && st.closeAt > st.now) G.closingPoll = false;
      G.st = st;
      render();
      if (G.karteNachLaden && st.me) { G.karteNachLaden = false; zeigeKarte(true); }
    }).catch(() => {
      G.offline = true;
      renderKopf();
    }).then(() => {
      clearTimeout(pollTimer);
      pollTimer = setTimeout(laden, document.hidden ? 15000 : 4000);
    });
  }

  /* ---------- Darstellung ---------- */
  function render() {
    renderKopf();
    const st = G.st;
    if (!st) return;
    let tabs = [];
    if (st.me) {
      tabs = st.phase === 'revealed' ? ['ergebnis', 'bieten', 'einliefern'] : ['einliefern', 'bieten'];
      if (tabs.indexOf(G.tab) < 0) {
        G.tab = st.phase === 'revealed' ? 'ergebnis' : (myLot() || st.phase !== 'open' ? 'bieten' : 'einliefern');
      }
    } else {
      G.tab = 'start';
    }
    renderReiter(tabs);
    const sig = signatur();
    if (sig !== G.sig) {
      G.sig = sig;
      const aktiv = document.activeElement && document.activeElement.id;
      const views = { start: viewStart, einliefern: viewEinliefern, bieten: viewBieten, ergebnis: viewErgebnis };
      $('#app').innerHTML = views[G.tab]();
      if (aktiv) {
        const el = document.getElementById(aktiv);
        if (el && el !== document.activeElement) el.focus({ preventScroll: true });
      }
    }
    $('#app').classList.toggle('mit-konto', G.tab === 'bieten' && !!st.me);
    renderKonto();
    aktualisiereLose();
    if (!$('#lb').hidden && !G.sheet) renderLightbox();
  }

  function signatur() {
    const st = G.st, mine = myLot();
    const res = (st.results || []).map((r) => r.id + ':' + r.coins + ':' + r.place).join(',');
    switch (G.tab) {
      case 'start': return ['start', st.phase, G.login, st.closeAt, st.phase === 'revealed' ? res : ''].join('|');
      case 'einliefern': return ['ein', st.phase, mine ? mine.id + mine.title + mine.thumb : '-', G.editing,
        G.draft ? G.draft.nr : 0, G.preparing, G.uploading, G.confirmWithdraw].join('|');
      case 'bieten': return ['bie', st.phase, G.rev, G.lots.filter(istNeu).map((l) => l.id).join(',')].join('|');
      default: return ['erg', res].join('|');
    }
  }

  function renderKopf() {
    const st = G.st, me = st && st.me;
    const netz = $('#netz');
    netz.classList.toggle('weg', G.offline);
    netz.title = G.offline ? 'No connection to the laptop' : 'Connected';
    $('#paddle').hidden = !me;
    if (me) $('#paddle-nr').textContent = me.paddle;
    tick();
  }

  function tick() {
    const st = G.st, el = $('#uhr');
    if (!st) return;
    let text, bald = false;
    if (st.phase === 'revealed') text = 'Results are in!';
    else if (st.phase === 'closed') text = 'Voting closed';
    else {
      const ms = st.closeAt - (Date.now() + G.offset);
      if (ms <= 0) {
        text = 'Voting closed';
        if (!G.closingPoll) { G.closingPoll = true; jetztLaden(); }
      } else if (ms > 86400000) {
        text = 'Voting ends ' + A.fmtDatum(st.closeAt);
      } else {
        text = 'Voting ends in ' + A.fmtDauer(ms);
        bald = ms < 15 * 60000;
      }
    }
    if (el.textContent !== text) el.textContent = text;
    el.classList.toggle('bald', bald);
  }
  setInterval(tick, 1000);

  function renderReiter(tabs) {
    const nav = $('#reiter');
    nav.hidden = tabs.length < 2;
    const namen = { einliefern: 'My object', bieten: 'Vote', ergebnis: 'Results' };
    const key = tabs.join(',') + '|' + G.tab + '|' + G.lots.length;
    if (nav.dataset.key === key) return;
    nav.dataset.key = key;
    nav.innerHTML = tabs.map((t) => '<button type="button" role="tab" data-act="tab" data-tab="' + t + '" aria-selected="' +
      (t === G.tab) + '">' + namen[t] +
      '</button>').join('');
  }

  function viewStart() {
    const st = G.st, cur = esc(st.currency);
    if (st.phase === 'revealed') return viewErgebnis();
    let html = '<section class="willkommen">' + VITRINE +
      '<h1 class="gross-titel">Best Object Contest</h1><p class="unter">Bring an object. Vote for your favorite. The most ' + cur + ' wins.</p>';
    if (st.phase !== 'open') {
      html += '<div class="banner">Voting is closed. Results coming soon!</div>';
    } else if (G.login) {
      html += '<form class="karte" id="f-login" novalidate><h2>Log in again</h2>' +
        '<label class="feld"><span>Your guest number</span><input id="l-nr" inputmode="numeric" pattern="[0-9]*" autocomplete="off"></label>' +
        '<label class="feld"><span>Your name (same as before)</span><input id="l-name" autocomplete="given-name" maxlength="40"></label>' +
        '<p class="fehlertext" id="f-fehler" hidden></p>' +
        '<button class="knopf" type="submit">Log in</button>' +
        '<button class="link" type="button" data-act="neu">I am new here</button></form>';
    } else {
      html += '<form class="karte" id="f-neu" novalidate>' +
        '<label class="feld"><span>Your name</span><input id="n-name" autocomplete="given-name" maxlength="40" placeholder="First name is enough"></label>' +
        '<p class="fehlertext" id="f-fehler" hidden></p>' +
        '<button class="knopf" type="submit">Join</button>' +
        '<p class="leise">Your name stays secret. It is only shown if your object finishes in the top ' + st.honors + '.</p>' +
        '<button class="link" type="button" data-act="login">Already joined? Log in again</button></form>';
    }
    html += '<ol class="ablauf">' +
      '<li><div><b>Join.</b> <span>Enter your name. You get ' + st.budget + ' ' + cur + '.</span></div></li>' +
      '<li><div><b>Add your object.</b> <span>Take a photo and give it a title. Nobody sees who brought it.</span></div></li>' +
      '<li><div><b>Vote.</b> <span>Give your ' + cur + ' to the objects you like most. You can change your votes until the end.</span></div></li>' +
      '<li><div><b>Results ' + A.fmtZuschlag(st.closeAt) + '.</b> <span>The object with the most ' + cur + ' wins.</span></div></li>' +
      '</ol></section>';
    return html;
  }

  function kannSenden() {
    if (G.uploading || G.preparing || !G.draftTitle.trim()) return false;
    return !!G.draft || (G.editing && !!myLot());
  }

  function viewEinliefern() {
    const st = G.st, mine = myLot(), offen = st.phase === 'open';
    if (mine && !G.editing) {
      return '<section class="karte mein-los"><h2>Your object</h2>' +
        '<button type="button" class="rahmen" data-act="zoom" data-id="' + mine.id + '" aria-label="Show photo bigger"><img src="' + esc(mine.thumb) + '" alt=""></button>' +
        '<div class="schild"><div class="losnr">Number</div><div class="gross-nr">' + mine.no + '</div><h3 class="titel">' + esc(mine.title) + '</h3>' +
        '<p class="geheim">Your name stays secret.</p></div>' +
        (offen
          ? '<div class="hinweis">Write <strong>' + mine.no + '</strong> on the little sign next to your object, so people can find it.</div>' +
            '<div class="reihe" style="width:100%"><button class="knopf zweit" type="button" data-act="bearbeiten">Change photo or title</button>' +
            '<button class="knopf gefahr" type="button" data-act="zurueckziehen">' + (G.confirmWithdraw ? 'Really remove it?' : 'Remove') + '</button></div>' +
            '<button class="knopf" type="button" data-act="tab" data-tab="bieten">Go vote</button>'
          : '<p class="leise">Voting is closed, so your object can no longer be changed.</p>') +
        '</section>';
    }
    if (!offen) {
      return '<section class="karte"><h2>Voting is closed</h2><p class="leise">You can no longer add an object. Results are coming soon.</p></section>';
    }
    const vorschau = G.draft ? G.draft.preview : (G.editing && mine ? mine.thumb : '');
    let feld;
    if (G.preparing) feld = '<span class="foto-leer"><b>Preparing photo …</b></span>';
    else if (vorschau) feld = '<img src="' + esc(vorschau) + '" alt="Your photo"><span class="wechseln">Change photo</span>';
    else feld = '<span class="foto-leer">' + KAMERA + '<b>Take a photo</b><span>or choose one from your gallery</span></span>';
    return '<form class="karte" id="f-los" novalidate>' +
      '<h2>' + (G.editing ? 'Change your object' : 'Add your object') + '</h2>' +
      '<p class="leise">Only the photo and the title are shown. Your name stays secret.</p>' +
      '<label class="foto-wahl" for="foto">' + feld + '</label>' +
      '<input class="unsichtbar" id="foto" type="file" accept="image/*">' +
      '<label class="feld"><span>Title of your object</span><input id="titel" maxlength="80" autocomplete="off" placeholder="e.g. The last screw of the new wall" value="' + esc(G.draftTitle) + '"></label>' +
      '<button class="knopf" type="submit" id="los-senden"' + (kannSenden() ? '' : ' disabled') + '>' +
        (G.uploading ? 'Submitting …' : G.editing ? 'Save changes' : 'Submit') + '</button>' +
      (G.editing
        ? '<button class="knopf zweit" type="button" data-act="abbrechen">Cancel</button>'
        : '<p class="leise">No object? You can still vote. <button class="link" type="button" data-act="tab" data-tab="bieten">Go to the objects</button></p>') +
      '</form>';
  }

  function stepperHtml(l, prefix) {
    if (l.mine) return '<div class="eigen-marke">Your object</div>';
    const st = cfg(), cur = esc(st.currency);
    return '<div class="stepper" data-id="' + l.id + '">' +
      '<button type="button" data-act="minus" data-id="' + l.id + '" aria-label="' + st.step + ' ' + cur + ' less">−</button>' +
      '<input id="' + prefix + l.id + '" data-id="' + l.id + '" inputmode="numeric" pattern="[0-9]*" autocomplete="off" aria-label="Your ' + cur + ' for number ' +
        l.no + '" value="' + (G.bids[l.id] || 0) + '">' +
      '<button type="button" data-act="plus" data-id="' + l.id + '" aria-label="' + st.step + ' ' + cur + ' more">+</button></div>';
  }

  function losKarte(l) {
    return '<article class="los" data-id="' + l.id + '">' +
      '<button type="button" class="rahmen" data-act="zoom" data-id="' + l.id + '" aria-label="Show number ' + l.no + ' bigger">' +
        '<img src="' + esc(l.thumb) + '" alt="" loading="lazy" decoding="async"></button>' +
      '<div class="schild"><div class="losnr">No. ' + l.no + (istNeu(l) ? ' <span class="neu">New</span>' : '') + '</div>' +
      '<h3 class="titel">' + esc(l.title) + '</h3>' + stepperHtml(l, 'b-') + '</div></article>';
  }

  function viewBieten() {
    const st = G.st, cur = esc(st.currency);
    let html = '';
    if (st.phase === 'closed') html += '<div class="banner">Voting is closed. Results coming soon!</div>';
    else if (st.phase === 'revealed') html += '<div class="banner">The results are in! Tap “Results” above.</div>';
    else html += '<p class="leise">Give your ' + st.budget + ' ' + cur + ' to the objects you like most. You can change your votes until ' +
      A.fmtZeit(st.closeAt) + '. Tap a photo to see it bigger.</p>';
    if (!G.lots.length) {
      return html + '<div class="leer"><b>No objects yet.</b>They show up here as soon as guests add them.</div>';
    }
    return html + '<div class="lose">' + G.lots.map(losKarte).join('') + '</div>';
  }

  function ergebnisZeile(r, cur) {
    return '<li' + (r.mine ? ' class="ich"' : '') + '><span class="platz">' + r.place + '</span>' +
      '<img src="' + esc(r.thumb) + '" alt="" loading="lazy">' +
      '<span class="was"><b>' + esc(r.title) + '</b><span>No. ' + r.no + (r.name ? ' · by ' + esc(r.name) : '') + (r.mine ? ' · your object' : '') + '</span></span>' +
      '<span class="anz">' + fmtZahl(r.coins) + ' <small>' + cur + '</small></span></li>';
  }

  function viewErgebnis() {
    const st = G.st, res = st.results || [], cur = esc(st.currency);
    let html = '<section class="ergebnis"><h1>The results are in!</h1>';
    if (!res.length) return html + '<div class="leer"><b>No objects, no winner.</b></div></section>';
    const sieger = res.filter((r) => r.place === 1 && r.honored);
    if (!sieger.length) html += '<div class="leer"><b>Nobody gave any coins.</b>There is no winner this time.</div>';
    sieger.forEach((r) => {
      html += '<figure class="sieger"><button type="button" class="rahmen frei" data-act="zoom-erg" data-id="' + r.id + '" aria-label="Show photo bigger">' +
        '<img src="' + esc(r.img) + '" alt="">' + A.rosette(1, 'angeheftet') + '</button><figcaption class="schild"><div class="losnr">1st place · No. ' + r.no + '</div>' +
        '<h2 class="titel">' + esc(r.title) + '</h2><p class="taler">' + A.anzahl(r.coins, st.currency) + ' from ' + A.anzahl(r.bidders, 'guests') + '</p>' +
        '<p class="von">by <b>' + esc(r.name) + '</b></p></figcaption></figure>';
    });
    const mein = res.find((r) => r.mine);
    if (mein) {
      html += '<div class="hinweis">Your object (No. ' + mein.no + ') finished <strong>' + A.ordinal(mein.place) + '</strong> with ' +
        A.anzahl(mein.coins, st.currency) + '.</div>';
    }
    html += '<h2>All results</h2><ol class="rang">' + res.map((r) => ergebnisZeile(r, cur)).join('') + '</ol>';
    html += '<p class="leise">Names are only shown for the top ' + st.honors + '. Everyone else stays anonymous.</p></section>';
    return html;
  }

  function aktualisiereLose() {
    const offen = !!G.st && G.st.phase === 'open';
    const r = rest();
    $$('.stepper').forEach((s) => {
      const id = s.dataset.id, n = G.bids[id] || 0, inp = s.querySelector('input');
      if (document.activeElement !== inp && inp.value !== String(n)) inp.value = n;
      inp.disabled = !offen;
      s.querySelector('[data-act=minus]').disabled = !offen || n <= 0;
      s.querySelector('[data-act=plus]').disabled = !offen || r <= 0;
      const karte = s.closest('.los');
      if (karte) karte.classList.toggle('geboten', n > 0);
    });
  }

  function renderKonto() {
    const zeigen = !!(G.st && G.st.me) && G.tab === 'bieten';
    $('#konto').hidden = !zeigen;
    if (!zeigen) return;
    const st = G.st;
    $('#rest').textContent = rest();
    $('#rest-text').textContent = 'of ' + st.budget + ' ' + st.currency + ' left';
    $('#balken').style.width = Math.min(100, 100 * spent() / st.budget) + '%';
    if (st.phase !== 'open') setSpeicher(st.phase === 'closed' ? 'Voting closed' : 'Results are in');
  }

  function setSpeicher(text, fehler) {
    const el = $('#speicher');
    el.textContent = text;
    el.classList.toggle('fehler', !!fehler);
  }

  /* ---------- Gebote ---------- */
  function aendern(id, delta) {
    if (!G.st || G.st.phase !== 'open') return;
    const cur = G.bids[id] || 0;
    const next = delta > 0 ? cur + Math.min(delta, rest()) : Math.max(0, cur + delta);
    if (next === cur) {
      if (delta > 0) toast('You have given away all your ' + G.st.currency + '. Take some back from another object first.');
      return;
    }
    setzen(id, next);
  }
  function setzen(id, n) {
    if (n > 0) G.bids[id] = n; else delete G.bids[id];
    G.seq++;
    aktualisiereLose();
    renderKonto();
    speichernBald();
  }
  function eingabe(inp) {
    if (!G.st || G.st.phase !== 'open') return;
    const id = inp.dataset.id, cur = G.bids[id] || 0;
    let n = parseInt(String(inp.value).replace(/\D/g, ''), 10);
    if (isNaN(n)) n = 0;
    const max = cur + rest();
    if (n > max) {
      n = max;
      toast(rest() > 0 ? 'You can give at most ' + max + ' ' + G.st.currency + ' here.'
        : 'You have given away all your ' + G.st.currency + '. Take some back from another object first.');
    }
    inp.value = n;
    if (n !== cur) setzen(id, n);
  }

  let saveTimer = null;
  function speichernBald() {
    G.dirty = true;
    setSpeicher('Saving …');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(speichernJetzt, 450);
  }
  async function speichernJetzt() {
    if (G.saving) { clearTimeout(saveTimer); saveTimer = setTimeout(speichernJetzt, 300); return; }
    G.saving = true;
    G.dirty = false;
    const seq = G.seq;
    try {
      const r = await api('POST', '/api/bids', { bids: G.bids }, hdr());
      if (G.seq === seq) G.bids = r.bids;
      G.saves++;
      setSpeicher(G.dirty ? 'Saving …' : 'Saved');
    } catch (e) {
      if (e.status === 401) { G.saving = false; tokenVergessen(e.message); return; }
      if (e.status === 409) { setSpeicher('Voting closed', true); toast(e.message); G.adoptBids = true; jetztLaden(); }
      else if (e.status === 400 || e.status === 413) { setSpeicher('Not saved', true); toast(e.message); G.adoptBids = true; jetztLaden(); }
      else {
        G.dirty = true;
        setSpeicher('No connection, trying again …', true);
        clearTimeout(saveTimer);
        saveTimer = setTimeout(speichernJetzt, 3000);
      }
    } finally {
      G.saving = false;
    }
    aktualisiereLose();
    renderKonto();
  }

  /* ---------- Anmelden ---------- */
  function formFehler(text) {
    const p = $('#f-fehler');
    if (p) { p.textContent = text; p.hidden = false; } else toast(text);
  }
  function tokenSetzen(t) {
    G.token = t;
    store.set('bieter', t);
    G.rev = 0; G.bids = {}; G.bidsLoaded = false; G.sig = ''; G.lots = [];
  }
  function tokenVergessen(text) {
    tokenSetzen('');
    store.del('bieter');
    G.tab = 'start';
    if (G.st) G.st.me = null;
    schliessen();
    if (text) toast(text);
    render();
    jetztLaden();
  }
  async function registrieren() {
    const name = $('#n-name').value.trim();
    if (!name) { formFehler('Please enter your name.'); return; }
    const btn = $('#f-neu [type=submit]');
    btn.disabled = true;
    try {
      const r = await api('POST', '/api/register', { name: name });
      tokenSetzen(r.token);
      G.tab = 'einliefern';
      store.set('tab', 'einliefern');
      G.karteNachLaden = true;
      jetztLaden();
    } catch (e) {
      formFehler(e.message);
      btn.disabled = false;
    }
  }
  async function anmelden() {
    const nr = $('#l-nr').value.trim(), name = $('#l-name').value.trim();
    if (!nr || !name) { formFehler('Please enter your guest number and your name.'); return; }
    try {
      const r = await api('POST', '/api/login', { paddle: parseInt(nr, 10), name: name });
      tokenSetzen(r.token);
      G.login = false;
      G.tab = '';
      toast('Welcome back, ' + r.name + '!');
      jetztLaden();
    } catch (e) {
      formFehler(e.message);
    }
  }

  /* ---------- Einliefern ---------- */
  function bildLaden(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => resolve({ img: img, url: url });
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('unlesbar')); };
      img.src = url;
    });
  }
  function zeichnen(img, faktor, q) {
    const w = Math.max(1, Math.round(img.naturalWidth * faktor)), h = Math.max(1, Math.round(img.naturalHeight * faktor));
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);
    return c.toDataURL('image/jpeg', q);
  }
  async function fotoGewaehlt(file) {
    if (!file) return;
    G.preparing = true;
    render();
    try {
      const geladen = await bildLaden(file);
      const img = geladen.img, lang = Math.max(img.naturalWidth, img.naturalHeight), kurz = Math.min(img.naturalWidth, img.naturalHeight);
      const gross = zeichnen(img, Math.min(1, 1600 / lang), 0.85);
      const klein = zeichnen(img, Math.min(1, 560 / kurz, 1000 / lang), 0.8);
      URL.revokeObjectURL(geladen.url);
      G.draft = { img: gross, thumb: klein, preview: klein, nr: (G.draft ? G.draft.nr : 0) + 1 };
    } catch (e) {
      toast('Your browser cannot open this photo. Please take it with the camera instead.');
    }
    G.preparing = false;
    render();
  }
  async function losSenden() {
    if (!kannSenden()) {
      if (!G.draft && !G.editing) toast('Please take a photo first.');
      else if (!G.draftTitle.trim()) toast('Please give your object a title.');
      return;
    }
    G.uploading = true;
    render();
    const body = { title: G.draftTitle.trim() };
    if (G.draft) { body.image = G.draft.img; body.thumb = G.draft.thumb; }
    try {
      const r = await api('POST', '/api/lot', body, hdr());
      const warNeu = !G.editing;
      G.draft = null; G.draftTitle = ''; G.editing = false;
      const l = Object.assign(r.lot, { born: Date.now() - r.lot.ago });
      G.lots = G.lots.filter((x) => x.id !== l.id).concat([l]).sort((a, b) => a.no - b.no);
      G.rev = 0;
      toast(warNeu ? 'Added! Your object is number ' + l.no + '.' : 'Saved.');
    } catch (e) {
      toast(e.message);
      if (e.status === 401) { G.uploading = false; tokenVergessen(); return; }
    }
    G.uploading = false;
    render();
    jetztLaden();
  }
  async function zurueckziehen() {
    if (!G.confirmWithdraw) {
      G.confirmWithdraw = true;
      render();
      setTimeout(() => { if (G.confirmWithdraw) { G.confirmWithdraw = false; render(); } }, 4000);
      return;
    }
    G.confirmWithdraw = false;
    try {
      await api('POST', '/api/lot/withdraw', {}, hdr());
      G.lots = G.lots.filter((l) => !l.mine);
      G.rev = 0;
      toast('Your object has been removed.');
    } catch (e) {
      toast(e.message);
    }
    render();
    jetztLaden();
  }

  /* ---------- Lightbox und Bieterkarte ---------- */
  function oeffneLos(id, ausErgebnis) {
    G.lbId = id; G.lbErg = !!ausErgebnis; G.sheet = false;
    $('#lb-inhalt').dataset.key = '';
    renderLightbox();
    oeffnen();
  }
  function oeffnen() {
    $('#lb').hidden = false;
    document.body.style.overflow = 'hidden';
    $('#lb .lb-zu').focus({ preventScroll: true });
  }
  function renderLightbox() {
    const quelle = G.lbErg ? ((G.st && G.st.results) || []) : G.lots;
    const l = quelle.find((x) => x.id === G.lbId);
    if (!l) { schliessen(); return; }
    const box = $('#lb-inhalt'), key = G.lbId + '|' + G.lbErg;
    if (box.dataset.key !== key) {
      box.dataset.key = key;
      const cur = esc(cfg().currency);
      box.innerHTML = '<figure class="lb-fig"><div class="rahmen frei"><img src="' + esc(l.img) + '" alt="' + esc(l.title) + '"></div>' +
        '<figcaption class="schild"><div class="losnr">No. ' + l.no + '</div><h2 class="titel">' + esc(l.title) + '</h2>' +
        (G.lbErg ? '<p class="taler">' + A.ordinal(l.place) + ' place · ' + fmtZahl(l.coins) + ' ' + cur + (l.name ? ' · by ' + esc(l.name) : '') + '</p>'
          : (G.st && G.st.me ? stepperHtml(l, 'lb-') : '')) +
        '</figcaption></figure>';
    }
    aktualisiereLose();
  }
  function zeigeKarte(neu) {
    const me = G.st && G.st.me;
    if (!me) return;
    G.sheet = true; G.sheetNeu = !!neu; G.lbId = null; G.confirmLogout = false;
    const box = $('#lb-inhalt');
    box.dataset.key = 'karte';
    box.innerHTML = '<div class="karten-blatt">' +
      (neu ? '<p>Welcome, <b>' + esc(me.name) + '</b>!</p>' : '<p><b>' + esc(me.name) + '</b></p>') +
      '<p>Your guest number</p><div class="gross-nr">' + me.paddle + '</div>' +
      '<p>Remember your number and your name. You need them to log in on another phone.</p>' +
      (neu ? '<button class="knopf" type="button" data-act="zu">Next: add your object</button>'
        : '<button class="knopf zweit" type="button" data-act="abmelden" id="abmelden">Log out on this phone</button>') +
      '</div>';
    oeffnen();
  }
  function schliessen() {
    $('#lb').hidden = true;
    document.body.style.overflow = '';
    G.lbId = null; G.sheet = false;
    $('#lb-inhalt').innerHTML = '';
    $('#lb-inhalt').dataset.key = '';
  }

  /* ---------- Ereignisse ---------- */
  document.addEventListener('click', (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el) {
      if (ev.target.id === 'lb') schliessen();
      return;
    }
    const id = el.dataset.id;
    switch (el.dataset.act) {
      case 'plus': aendern(id, cfg().step); break;
      case 'minus': aendern(id, -cfg().step); break;
      case 'zoom': oeffneLos(id, false); break;
      case 'zoom-erg': oeffneLos(id, true); break;
      case 'tab':
        G.tab = el.dataset.tab; store.set('tab', G.tab); G.confirmWithdraw = false; schliessen(); render(); window.scrollTo(0, 0);
        break;
      case 'login': G.login = true; render(); $('#l-nr').focus(); break;
      case 'neu': G.login = false; render(); $('#n-name').focus(); break;
      case 'bearbeiten': G.editing = true; G.draft = null; G.draftTitle = myLot() ? myLot().title : ''; render(); break;
      case 'abbrechen': G.editing = false; G.draft = null; G.draftTitle = ''; render(); break;
      case 'zurueckziehen': zurueckziehen(); break;
      case 'karte': zeigeKarte(false); break;
      case 'abmelden':
        if (!G.confirmLogout) { G.confirmLogout = true; el.textContent = 'Really log out?'; el.className = 'knopf gefahr'; }
        else tokenVergessen('Logged out. Use your guest number and name to log back in.');
        break;
      case 'zu': schliessen(); break;
    }
  });
  document.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const id = ev.target.id;
    if (id === 'f-neu') registrieren();
    else if (id === 'f-login') anmelden();
    else if (id === 'f-los') losSenden();
  });
  document.addEventListener('change', (ev) => {
    const t = ev.target;
    if (t.id === 'foto') { fotoGewaehlt(t.files && t.files[0]); t.value = ''; }
    else if (t.matches('.stepper input')) eingabe(t);
  });
  document.addEventListener('input', (ev) => {
    if (ev.target.id === 'titel') {
      G.draftTitle = ev.target.value;
      const b = $('#los-senden');
      if (b) b.disabled = !kannSenden();
    }
  });
  document.addEventListener('focusin', (ev) => {
    if (ev.target.matches && ev.target.matches('.stepper input')) setTimeout(() => ev.target.select(), 0);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('#lb').hidden) schliessen();
    if (ev.key === 'Enter' && ev.target.matches && ev.target.matches('.stepper input')) { ev.preventDefault(); ev.target.blur(); }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) jetztLaden(); });

  laden();
})();
