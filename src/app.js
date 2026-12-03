/* Gemeinsame Helfer für alle Seiten des Vitrinen-Wettbewerbs */
(function () {
  'use strict';

  const $ = (sel, el) => (el || document).querySelector(sel);
  const $$ = (sel, el) => Array.prototype.slice.call((el || document).querySelectorAll(sel));
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ESC[c]);

  const store = {
    get(k) { try { return window.localStorage.getItem('va-' + k); } catch (e) { return null; } },
    set(k, v) { try { window.localStorage.setItem('va-' + k, v); } catch (e) { /* privat */ } },
    del(k) { try { window.localStorage.removeItem('va-' + k); } catch (e) { /* privat */ } }
  };

  async function api(method, url, body, headers) {
    const opt = { method: method, headers: Object.assign({}, headers || {}), cache: 'no-store' };
    if (body !== undefined) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(url, opt);
    } catch (e) {
      const err = new Error('No connection to the laptop. Are you on the Wi-Fi?');
      err.status = 0;
      throw err;
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      const err = new Error((data && data.error) || ('Error ' + res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  const zz = (n) => (n < 10 ? '0' : '') + n;
  function fmtDauer(ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    const t = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60), sek = s % 60;
    const uhr = zz(h) + ':' + zz(m) + ':' + zz(sek);
    return t > 0 ? t + (t === 1 ? ' day ' : ' days ') + uhr : uhr;
  }
  const fmtZahl = (n) => Number(n || 0).toLocaleString('en-US');
  function fmtZeit(ms) {
    const d = new Date(ms);
    if (d.getHours() === 0 && d.getMinutes() === 0) return 'midnight';
    return zz(d.getHours()) + ':' + zz(d.getMinutes());
  }
  const fmtZuschlag = (ms) => 'at ' + fmtZeit(ms);
  function fmtDatum(ms) {
    const d = new Date(ms);
    const tage = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const monate = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return tage[d.getDay()] + ' ' + d.getDate() + ' ' + monate[d.getMonth()] + ', ' + zz(d.getHours()) + ':' + zz(d.getMinutes());
  }
  function ordinal(n) {
    const r = n % 100;
    if (r >= 11 && r <= 13) return n + 'th';
    return n + ({ 1: 'st', 2: 'nd', 3: 'rd' }[n % 10] || 'th');
  }
  const anzahl = (n, wort) => fmtZahl(n) + ' ' + (n === 1 ? String(wort).replace(/s$/, '') : wort);

  let toastTimer = null;
  function toast(text) {
    let el = $('#toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'toast';
      el.className = 'toast';
      el.setAttribute('role', 'status');
      el.setAttribute('aria-live', 'polite');
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.classList.add('an');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('an'), 3200);
  }

  /* ---------- QR-Code (Byte-Modus, Fehlerkorrektur L oder M) ---------- */
  const ECC_CW = {
    L: [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    M: [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28]
  };
  const ECC_BL = {
    L: [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25],
    M: [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49]
  };
  const FMT = { L: 1, M: 0 };

  function rawModules(ver) {
    let r = (16 * ver + 128) * ver + 64;
    if (ver >= 2) {
      const na = Math.floor(ver / 7) + 2;
      r -= (25 * na - 10) * na - 55;
      if (ver >= 7) r -= 36;
    }
    return r;
  }
  function gfMul(x, y) {
    let z = 0;
    for (let i = 7; i >= 0; i--) {
      z = (z << 1) ^ ((z >>> 7) * 0x11d);
      z ^= ((y >>> i) & 1) * x;
    }
    return z;
  }
  function rsDivisor(deg) {
    const res = [];
    for (let i = 0; i < deg - 1; i++) res.push(0);
    res.push(1);
    let root = 1;
    for (let i = 0; i < deg; i++) {
      for (let j = 0; j < res.length; j++) {
        res[j] = gfMul(res[j], root);
        if (j + 1 < res.length) res[j] ^= res[j + 1];
      }
      root = gfMul(root, 0x02);
    }
    return res;
  }
  function rsRemainder(data, div) {
    const res = div.map(() => 0);
    data.forEach((b) => {
      const f = b ^ res.shift();
      res.push(0);
      div.forEach((c, i) => { res[i] ^= gfMul(c, f); });
    });
    return res;
  }

  function qrMatrix(text, ecl) {
    ecl = ecl === 'L' ? 'L' : 'M';
    const data = Array.from(new TextEncoder().encode(text));
    let ver = 1, cap = 0;
    for (; ver <= 40; ver++) {
      cap = Math.floor(rawModules(ver) / 8) - ECC_CW[ecl][ver] * ECC_BL[ecl][ver];
      if (4 + (ver < 10 ? 8 : 16) + data.length * 8 <= cap * 8) break;
    }
    if (ver > 40) throw new Error('Text too long for a QR code');

    const bits = [];
    const put = (v, n) => { for (let i = n - 1; i >= 0; i--) bits.push((v >>> i) & 1); };
    put(4, 4);
    put(data.length, ver < 10 ? 8 : 16);
    data.forEach((b) => put(b, 8));
    put(0, Math.min(4, cap * 8 - bits.length));
    put(0, (8 - bits.length % 8) % 8);
    for (let pad = 0xec; bits.length < cap * 8; pad ^= 0xec ^ 0x11) put(pad, 8);
    const cw = [];
    for (let i = 0; i < bits.length; i += 8) {
      let b = 0;
      for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j];
      cw.push(b);
    }

    const nb = ECC_BL[ecl][ver], el = ECC_CW[ecl][ver];
    const raw = Math.floor(rawModules(ver) / 8);
    const nShort = nb - raw % nb, shortLen = Math.floor(raw / nb);
    const div = rsDivisor(el), blocks = [];
    for (let i = 0, k = 0; i < nb; i++) {
      const dat = cw.slice(k, k + shortLen - el + (i < nShort ? 0 : 1));
      k += dat.length;
      const ecc = rsRemainder(dat, div);
      if (i < nShort) dat.push(0);
      blocks.push(dat.concat(ecc));
    }
    const all = [];
    for (let i = 0; i < blocks[0].length; i++) {
      for (let j = 0; j < blocks.length; j++) {
        if (i !== shortLen - el || j >= nShort) all.push(blocks[j][i]);
      }
    }

    const size = ver * 4 + 17;
    const mod = [], fun = [];
    for (let i = 0; i < size; i++) { mod.push(new Array(size).fill(false)); fun.push(new Array(size).fill(false)); }
    const setF = (x, y, d) => { mod[y][x] = d; fun[y][x] = true; };
    for (let i = 0; i < size; i++) { setF(6, i, i % 2 === 0); setF(i, 6, i % 2 === 0); }
    const finder = (cx, cy) => {
      for (let dy = -4; dy <= 4; dy++) {
        for (let dx = -4; dx <= 4; dx++) {
          const d = Math.max(Math.abs(dx), Math.abs(dy)), x = cx + dx, y = cy + dy;
          if (x >= 0 && x < size && y >= 0 && y < size) setF(x, y, d !== 2 && d !== 4);
        }
      }
    };
    finder(3, 3); finder(size - 4, 3); finder(3, size - 4);
    let ap = [];
    if (ver > 1) {
      const na = Math.floor(ver / 7) + 2;
      const step = ver === 32 ? 26 : Math.ceil((ver * 4 + 4) / (na * 2 - 2)) * 2;
      ap = [6];
      for (let pos = size - 7; ap.length < na; pos -= step) ap.splice(1, 0, pos);
    }
    for (let i = 0; i < ap.length; i++) {
      for (let j = 0; j < ap.length; j++) {
        if ((i === 0 && j === 0) || (i === 0 && j === ap.length - 1) || (i === ap.length - 1 && j === 0)) continue;
        for (let dy = -2; dy <= 2; dy++) {
          for (let dx = -2; dx <= 2; dx++) setF(ap[i] + dx, ap[j] + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
        }
      }
    }
    const format = (mask) => {
      const d = (FMT[ecl] << 3) | mask;
      let r = d;
      for (let i = 0; i < 10; i++) r = (r << 1) ^ ((r >>> 9) * 0x537);
      const fb = ((d << 10) | r) ^ 0x5412;
      const g = (i) => ((fb >>> i) & 1) !== 0;
      for (let i = 0; i <= 5; i++) setF(8, i, g(i));
      setF(8, 7, g(6)); setF(8, 8, g(7)); setF(7, 8, g(8));
      for (let i = 9; i < 15; i++) setF(14 - i, 8, g(i));
      for (let i = 0; i < 8; i++) setF(size - 1 - i, 8, g(i));
      for (let i = 8; i < 15; i++) setF(8, size - 15 + i, g(i));
      setF(8, size - 8, true);
    };
    format(0);
    if (ver >= 7) {
      let r = ver;
      for (let i = 0; i < 12; i++) r = (r << 1) ^ ((r >>> 11) * 0x1f25);
      const vb = (ver << 12) | r;
      for (let i = 0; i < 18; i++) {
        const c = ((vb >>> i) & 1) !== 0, a = size - 11 + i % 3, b = Math.floor(i / 3);
        setF(a, b, c); setF(b, a, c);
      }
    }

    let bi = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const x = right - j, up = ((right + 1) & 2) === 0, y = up ? size - 1 - vert : vert;
          if (!fun[y][x] && bi < all.length * 8) {
            mod[y][x] = ((all[bi >>> 3] >>> (7 - (bi & 7))) & 1) !== 0;
            bi++;
          }
        }
      }
    }

    const maskBit = (m, x, y) => {
      switch (m) {
        case 0: return (x + y) % 2 === 0;
        case 1: return y % 2 === 0;
        case 2: return x % 3 === 0;
        case 3: return (x + y) % 3 === 0;
        case 4: return (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0;
        case 5: return (x * y) % 2 + (x * y) % 3 === 0;
        case 6: return ((x * y) % 2 + (x * y) % 3) % 2 === 0;
        default: return ((x + y) % 2 + (x * y) % 3) % 2 === 0;
      }
    };
    const applyMask = (m) => {
      for (let y = 0; y < size; y++) {
        for (let x = 0; x < size; x++) if (!fun[y][x] && maskBit(m, x, y)) mod[y][x] = !mod[y][x];
      }
    };
    const at = (x, y) => (x < 0 || y < 0 || x >= size || y >= size ? 0 : (mod[y][x] ? 1 : 0));
    const P1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0], P2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1];
    const penalty = () => {
      let score = 0;
      for (let pass = 0; pass < 2; pass++) {
        for (let a = 0; a < size; a++) {
          let run = 0, prev = -1;
          for (let b = 0; b < size; b++) {
            const c = pass ? at(a, b) : at(b, a);
            if (c === prev) { run++; if (run === 5) score += 3; else if (run > 5) score++; }
            else { prev = c; run = 1; }
          }
        }
      }
      for (let y = 0; y < size - 1; y++) {
        for (let x = 0; x < size - 1; x++) {
          const c = mod[y][x];
          if (c === mod[y][x + 1] && c === mod[y + 1][x] && c === mod[y + 1][x + 1]) score += 3;
        }
      }
      for (let a = 0; a < size; a++) {
        for (let b = -4; b < size - 6; b++) {
          let h1 = true, h2 = true, v1 = true, v2 = true;
          for (let i = 0; i < 11; i++) {
            const h = at(b + i, a), v = at(a, b + i);
            if (h !== P1[i]) h1 = false;
            if (h !== P2[i]) h2 = false;
            if (v !== P1[i]) v1 = false;
            if (v !== P2[i]) v2 = false;
          }
          if (h1 || h2) score += 40;
          if (v1 || v2) score += 40;
        }
      }
      let dark = 0;
      for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (mod[y][x]) dark++;
      const total = size * size;
      score += Math.max(0, Math.ceil(Math.abs(dark * 20 - total * 10) / total) - 1) * 10;
      return score;
    };
    let best = 0, bestScore = Infinity;
    for (let m = 0; m < 8; m++) {
      applyMask(m); format(m);
      const s = penalty();
      if (s < bestScore) { bestScore = s; best = m; }
      applyMask(m);
    }
    applyMask(best); format(best);
    return mod;
  }

  function qrSvg(text, opt) {
    opt = opt || {};
    const m = qrMatrix(text, opt.ecl || 'M');
    const n = m.length, rand = opt.border == null ? 4 : opt.border, dim = n + 2 * rand;
    let d = '';
    for (let y = 0; y < n; y++) {
      for (let x = 0; x < n; x++) if (m[y][x]) d += 'M' + (x + rand) + ' ' + (y + rand) + 'h1v1h-1z';
    }
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + dim + ' ' + dim + '" shape-rendering="crispEdges" role="img" aria-label="' +
      esc(opt.label || 'QR-Code') + '"><rect width="100%" height="100%" fill="' + (opt.bg || '#fff') + '"/><path d="' + d + '" fill="' +
      (opt.fg || '#000') + '"/></svg>';
  }

  function wlanText(ssid, pass) {
    const e = (s) => String(s).replace(/([\\;,:"])/g, '\\$1');
    return pass ? 'WIFI:T:WPA;S:' + e(ssid) + ';P:' + e(pass) + ';;' : 'WIFI:T:nopass;S:' + e(ssid) + ';;';
  }

  const ohneSchema = (url) => String(url || '').replace(/^https?:\/\//, '');

  /* Siegerschleife (Rosette) mit Platzziffer: Gold, Silber, Bronze */
  function rosette(platz, klasse) {
    const farben = { 1: ['#d9b45a', '#f4e2a6', '#a8842f'], 2: ['#b9bec6', '#eef0f3', '#858c96'], 3: ['#c08457', '#f0cfb2', '#8d5a34'] };
    const f = farben[platz] || farben[1];
    let zacken = '';
    for (let i = 0; i < 18; i++) {
      const w = i * Math.PI / 9;
      zacken += '<circle cx="' + (100 + 68 * Math.cos(w)).toFixed(1) + '" cy="' + (100 + 68 * Math.sin(w)).toFixed(1) + '" r="15"/>';
    }
    return '<svg class="rosette' + (klasse ? ' ' + klasse : '') + '" viewBox="0 0 200 250" aria-hidden="true">' +
      '<path d="M78 128L56 240L82 222L98 248L106 140Z" fill="#8f1d2c"/><path d="M122 128L144 240L118 222L102 248L94 140Z" fill="#b02a3a"/>' +
      '<g fill="' + f[0] + '">' + zacken + '</g><circle cx="100" cy="100" r="70" fill="' + f[0] + '"/>' +
      '<circle cx="100" cy="100" r="54" fill="' + f[1] + '" stroke="' + f[2] + '" stroke-width="3"/>' +
      '<circle cx="100" cy="100" r="46" fill="none" stroke="' + f[2] + '" stroke-width="1.5" stroke-dasharray="3 4"/>' +
      '<text x="100" y="121" text-anchor="middle" font-family="Bodoni Moda, Bodoni 72, Didot, Georgia, serif" font-weight="700" font-size="60" fill="#4a1420">' +
      esc(platz) + '</text></svg>';
  }

  window.A = { $, $$, esc, store, api, fmtDauer, fmtZahl, fmtZeit, fmtZuschlag, fmtDatum, ordinal, anzahl, toast, qrMatrix, qrSvg, wlanText, ohneSchema, rosette };
})();
