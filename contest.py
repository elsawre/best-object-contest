#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BEST OBJECT CONTEST
A small party server: every guest adds one object (photo and title) and gives
100 coins to their favorite objects. At midnight the stage shows the winners.

Start:     python3 contest.py
Options:   --online          also put it online (free Cloudflare link, works without Wi-Fi)
           --port 8080       use another port (default 8000)
           --kein-browser    do not open the stage in the browser automatically

Needs only Python 3.8 or newer, no extra packages.
Guests, photos and votes are saved in the folder "contest_data" next to this file,
so nothing is lost when you restart. Delete that folder after the party.
"""

import argparse
import atexit
import base64
import datetime as dt
import json
import os
import platform
import random
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# ----------------------------------------------------------------------
# Settings: feel free to change these
# ----------------------------------------------------------------------
WAEHRUNG = "coins"                      # name of the virtual coins
BUDGET = 100                            # coins per guest
SCHRITT = 10                            # coins per tap on + and -
ZUSCHLAG = "2026-11-22T00:00"           # voting ends (local time); if already past: next midnight
EHRENPLAETZE = 3                        # number of winners shown on stage
ERSTE_JURYNUMMER = 101

# ----------------------------------------------------------------------
BASIS = os.path.dirname(os.path.abspath(__file__))
DATEN = os.path.join(BASIS, "contest_data")
BILDER = os.path.join(DATEN, "bilder")
ZUSTAND = os.path.join(DATEN, "zustand.json")

LOCK = threading.RLock()
S = {}
PORT = 8000
FEHLVERSUCHE = {}
_URL_CACHE = {"t": 0.0, "url": ""}
TUNNEL = {"url": "", "proc": None, "stop": False}


def jetzt_ms():
    return int(time.time() * 1000)


def lokal_ms(text):
    return int(dt.datetime.fromisoformat(text).timestamp() * 1000)


def naechste_mitternacht_ms():
    morgen = dt.date.today() + dt.timedelta(days=1)
    return int(dt.datetime(morgen.year, morgen.month, morgen.day).timestamp() * 1000)


def standard_zuschlag_ms():
    ms = lokal_ms(ZUSCHLAG)
    return ms if ms > jetzt_ms() else naechste_mitternacht_ms()


def neuer_zustand():
    return {
        "pin": "%06d" % secrets.randbelow(1000000),
        "phase": "open",
        "closeAt": standard_zuschlag_ms(),
        "honors": EHRENPLAETZE,
        "guestUrl": "",
        "wifiSsid": "",
        "wifiPass": "",
        "rev": int(time.time()),
        "nextPaddle": ERSTE_JURYNUMMER,
        "guests": {},
        "lots": {},
        "bids": {},
    }


def laden():
    global S
    os.makedirs(BILDER, exist_ok=True)
    if os.path.exists(ZUSTAND):
        with open(ZUSTAND, "r", encoding="utf-8") as f:
            S = json.load(f)
        for k, v in neuer_zustand().items():
            S.setdefault(k, v)
    else:
        S = neuer_zustand()
        speichern()


def speichern():
    tmp = ZUSTAND + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(S, f, ensure_ascii=False)
    os.replace(tmp, ZUSTAND)


def phase():
    """Aktuelle Phase; beendet die Abstimmung automatisch zur eingestellten Zeit."""
    if S["phase"] == "open" and jetzt_ms() >= S["closeAt"]:
        S["phase"] = "closed"
        S["rev"] += 1
        speichern()
    return S["phase"]


def saeubern(text, maxlen):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:maxlen]


def gast(token):
    return S["guests"].get(token) if token else None


def eigenes_los(token):
    for lid, lot in S["lots"].items():
        if lot["owner"] == token:
            return lid
    return None


def bild_url(name):
    return "/bilder/" + name


def los_oeffentlich(lot, token):
    return {
        "id": lot["id"],
        "no": lot["no"],
        "title": lot["title"],
        "img": bild_url(lot["img"]),
        "thumb": bild_url(lot["thumb"]),
        "mine": bool(token) and lot["owner"] == token,
        "ago": max(0, jetzt_ms() - lot["created"]),
    }


def freie_losnummer():
    belegt = {l["no"] for l in S["lots"].values()}
    grenze = max(99, 2 * len(belegt) + 20)
    return random.choice([n for n in range(1, grenze + 1) if n not in belegt])


def statistik():
    taler = 0
    bieter = 0
    for token, gebote in S["bids"].items():
        if token in S["guests"] and gebote:
            bieter += 1
            taler += sum(gebote.values())
    return {"guests": len(S["guests"]), "lots": len(S["lots"]),
            "coins": taler, "bidders": bieter}


def ergebnis():
    """Alle Exponate, sortiert nach Talern (bei Gleichstand: mehr Gäste zuerst)."""
    summe = {lid: [0, 0] for lid in S["lots"]}
    for token, gebote in S["bids"].items():
        if token not in S["guests"]:
            continue
        for lid, n in gebote.items():
            if lid in summe and n > 0:
                summe[lid][0] += n
                summe[lid][1] += 1
    reihe = sorted(S["lots"].values(),
                   key=lambda l: (-summe[l["id"]][0], -summe[l["id"]][1], l["no"]))
    out, platz, vorher = [], 0, None
    for i, lot in enumerate(reihe):
        wert = tuple(summe[lot["id"]])
        if wert != vorher:
            platz, vorher = i + 1, wert
        besitzer = S["guests"].get(lot["owner"])
        out.append({
            "id": lot["id"], "no": lot["no"], "title": lot["title"],
            "img": bild_url(lot["img"]), "thumb": bild_url(lot["thumb"]),
            "coins": wert[0], "bidders": wert[1], "place": platz,
            "honored": platz <= S["honors"] and wert[0] > 0,
            "name": besitzer["name"] if besitzer else "Unknown",
            "owner": lot["owner"],
        })
    return out


def ergebnis_fuer(token):
    res = []
    for r in ergebnis():
        e = dict((k, r[k]) for k in ("id", "no", "title", "img", "thumb",
                                      "coins", "bidders", "place", "honored"))
        e["name"] = r["name"] if r["honored"] else None
        e["mine"] = bool(token) and r["owner"] == token
        res.append(e)
    return res


def lan_ip():
    for ziel in ("8.8.8.8", "10.255.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((ziel, 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    return "127.0.0.1"


def auto_url():
    if time.time() - _URL_CACHE["t"] > 30:
        _URL_CACHE["url"] = "http://%s:%d" % (lan_ip(), PORT)
        _URL_CACHE["t"] = time.time()
    return _URL_CACHE["url"]


def gaeste_url():
    return S["guestUrl"] or TUNNEL["url"] or auto_url()


# ----------------------------------------------------------------------
# Online link: a free Cloudflare quick tunnel (no account needed)
# ----------------------------------------------------------------------
def cloudflared_finden():
    for pfad in (os.path.join(BASIS, "cloudflared"), shutil.which("cloudflared"),
                 "/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared"):
        if pfad and os.path.isfile(pfad) and os.access(pfad, os.X_OK):
            return pfad
    return None


def cloudflared_hilfe():
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    print("")
    print("   ONLINE: the helper program 'cloudflared' is missing.")
    if sys.platform == "darwin":
        print("   Install it once with this command, then start again with --online:")
        print("")
        print('     curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/'
              'cloudflared-darwin-%s.tgz | tar -xz -C "%s"' % (arch, BASIS))
    else:
        print("   Download it from https://developers.cloudflare.com/tunnel/downloads/,")
        print("   put it next to this file and start again with --online.")
    print("")
    print("   Until then the contest only works on your Wi-Fi.")
    print("", flush=True)


def online_melden(url):
    print("")
    print("  ----------------------------------------------------------")
    print("   ONLINE: guests can join from anywhere, also on mobile data:")
    print("   %s" % url)
    print("   The QR code on the stage shows this link now.")
    print("  ----------------------------------------------------------")
    print("", flush=True)


def tunnel_starten(programm):
    protokoll = os.path.join(DATEN, "cloudflared.log")
    muster = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")

    def waechter(proc, zustand):
        # No working connection for 60 seconds: throw this link away and make a new one.
        while proc.poll() is None:
            time.sleep(5)
            if not zustand["verbunden"] and time.time() - zustand["seit"] > 60:
                zustand["grund"] = "no connection for a minute"
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    def laufen():
        pause = 3
        while True:
            beginn = time.time()
            try:
                proc = subprocess.Popen([programm, "tunnel", "--no-autoupdate", "--protocol", "http2",
                                         "--url", "http://localhost:%d" % PORT],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        universal_newlines=True, bufsize=1)
            except OSError as e:
                print("   Could not start cloudflared: %s" % e, flush=True)
                return
            TUNNEL["proc"] = proc
            zustand = {"verbunden": False, "seit": time.time(), "grund": ""}
            threading.Thread(target=waechter, args=(proc, zustand), daemon=True).start()
            neuer_link, abgelehnt = "", 0
            with open(protokoll, "a", encoding="utf-8") as log:
                for zeile in proc.stdout:
                    log.write(zeile)
                    log.flush()
                    m = muster.search(zeile)
                    if m:
                        neuer_link = m.group(0)
                    if "Registered tunnel connection" in zeile:
                        zustand["verbunden"] = True
                        abgelehnt = 0
                        if neuer_link and neuer_link != TUNNEL["url"]:
                            TUNNEL["url"] = neuer_link
                            online_melden(neuer_link)
                    elif "Retrying connection" in zeile and zustand["verbunden"]:
                        zustand["verbunden"] = False
                        zustand["seit"] = time.time()
                    if "Tunnel not found" in zeile:
                        abgelehnt += 1
                        if abgelehnt >= 2:
                            zustand["grund"] = "Cloudflare deleted the old link"
                            try:
                                proc.kill()
                            except OSError:
                                pass
                            break
            proc.wait()
            TUNNEL["url"] = ""
            if TUNNEL["stop"]:
                return
            if time.time() - beginn > 120:
                pause = 3
            grund = zustand["grund"] or "the helper program stopped"
            print("   The online link stopped (%s). Making a new one in %d seconds ..." % (grund, pause), flush=True)
            print("   Until then the QR code shows the Wi-Fi address.", flush=True)
            time.sleep(pause)
            pause = min(60, pause * 2)

    threading.Thread(target=laufen, daemon=True).start()


def tunnel_stoppen():
    TUNNEL["stop"] = True
    proc = TUNNEL.get("proc")
    if proc and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass


def jpeg_aus(data):
    if not isinstance(data, str) or not data.startswith("data:image/jpeg;base64,"):
        return None
    try:
        roh = base64.b64decode(data.split(",", 1)[1])
    except ValueError:
        return None
    return roh if roh[:3] == b"\xff\xd8\xff" else None


def bild_schreiben(name, daten):
    with open(os.path.join(BILDER, name), "wb") as f:
        f.write(daten)


def bild_loeschen(name):
    try:
        os.remove(os.path.join(BILDER, name))
    except OSError:
        pass


def los_entfernen(lid):
    lot = S["lots"].pop(lid)
    for gebote in S["bids"].values():
        gebote.pop(lid, None)
    bild_loeschen(lot["img"])
    bild_loeschen(lot["thumb"])
    S["rev"] += 1


class Fehler(Exception):
    def __init__(self, code, text):
        Exception.__init__(self, text)
        self.code = code
        self.text = text


class Handler(BaseHTTPRequestHandler):
    server_version = "BestObjectContest/1.0"
    timeout = 60

    def log_message(self, fmt, *args):
        pass

    # ---------- Antworten ----------
    def senden(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json_antwort(self, obj, code=200):
        self.senden(code, json.dumps(obj, ensure_ascii=False),
                    "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            self.close_connection = True
            raise Fehler(413, "That is too big. Please use a smaller photo.")
        roh = self.rfile.read(n) if n else b""
        try:
            d = json.loads(roh.decode("utf-8") or "{}")
        except ValueError:
            raise Fehler(400, "Unreadable request.")
        if not isinstance(d, dict):
            raise Fehler(400, "Unreadable request.")
        return d

    def token(self):
        return self.headers.get("X-Bieter", "")

    def admin_pruefen(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1") and self.headers.get("Cf-Connecting-Ip"):
            ip = "online:" + self.headers.get("Cf-Connecting-Ip")
        zahl, bis = FEHLVERSUCHE.get(ip, (0, 0))
        if bis > time.time():
            raise Fehler(429, "Too many wrong PINs. Please wait a minute.")
        pin = self.headers.get("X-Pin", "")
        if pin and secrets.compare_digest(pin.encode(), S["pin"].encode()):
            FEHLVERSUCHE.pop(ip, None)
            return
        zahl += 1
        FEHLVERSUCHE[ip] = (0, time.time() + 60) if zahl >= 10 else (zahl, 0)
        raise Fehler(403, "Wrong PIN.")

    # ---------- Routing ----------
    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in SEITEN:
                ctype, inhalt = SEITEN[u.path]
                return self.senden(200, inhalt, ctype, {"Cache-Control": "no-cache"})
            if u.path.startswith("/bilder/"):
                return self.bild(u.path[len("/bilder/"):])
            if u.path == "/api/state":
                return self.api_state(parse_qs(u.query))
            if u.path == "/api/admin":
                return self.api_admin()
            raise Fehler(404, "Not found.")
        except Fehler as e:
            self.json_antwort({"error": e.text}, e.code)

    def do_POST(self):
        wege = {
            "/api/register": self.api_register,
            "/api/login": self.api_login,
            "/api/lot": self.api_lot,
            "/api/lot/withdraw": self.api_withdraw,
            "/api/bids": self.api_bids,
            "/api/admin/settings": self.api_admin_settings,
            "/api/admin/phase": self.api_admin_phase,
            "/api/admin/delete-lot": self.api_admin_delete_lot,
            "/api/admin/delete-guest": self.api_admin_delete_guest,
            "/api/admin/reset": self.api_admin_reset,
        }
        weg = wege.get(urlparse(self.path).path)
        try:
            if not weg:
                raise Fehler(404, "Not found.")
            weg()
        except Fehler as e:
            self.json_antwort({"error": e.text}, e.code)

    # ---------- Dateien ----------
    def bild(self, name):
        if not re.fullmatch(r"[0-9a-f]+-[0-9a-f]+(-k)?\.jpg", name):
            raise Fehler(404, "Not found.")
        try:
            with open(os.path.join(BILDER, name), "rb") as f:
                daten = f.read()
        except OSError:
            raise Fehler(404, "Not found.")
        self.senden(200, daten, "image/jpeg",
                    {"Cache-Control": "public, max-age=31536000, immutable"})

    # ---------- Gäste ----------
    def api_state(self, q):
        token = self.token()
        try:
            client_rev = int(q.get("rev", ["0"])[0])
        except ValueError:
            client_rev = 0
        with LOCK:
            ph = phase()
            g = gast(token)
            out = {
                "phase": ph, "closeAt": S["closeAt"], "now": jetzt_ms(), "rev": S["rev"],
                "currency": WAEHRUNG, "budget": BUDGET, "step": SCHRITT,
                "honors": S["honors"], "stats": statistik(), "guestUrl": gaeste_url(),
                "me": None,
            }
            if g:
                out["me"] = {"name": g["name"], "paddle": g["paddle"],
                             "bids": dict(S["bids"].get(token, {}))}
            if client_rev != S["rev"]:
                out["lots"] = sorted((los_oeffentlich(l, token) for l in S["lots"].values()),
                                     key=lambda x: x["no"])
            if ph == "revealed":
                out["results"] = ergebnis_fuer(token)
        self.json_antwort(out)

    def api_register(self):
        name = saeubern(self.body(10000).get("name"), 40)
        if not name:
            raise Fehler(400, "Please enter your name.")
        with LOCK:
            token = secrets.token_urlsafe(18)
            nummer = S["nextPaddle"]
            S["nextPaddle"] += 1
            S["guests"][token] = {"name": name, "paddle": nummer, "joined": jetzt_ms()}
            speichern()
        self.json_antwort({"token": token, "paddle": nummer, "name": name})

    def api_login(self):
        d = self.body(10000)
        name = saeubern(d.get("name"), 40).casefold()
        try:
            nummer = int(d.get("paddle"))
        except (TypeError, ValueError):
            raise Fehler(400, "Please enter your guest number.")
        with LOCK:
            for token, g in S["guests"].items():
                if g["paddle"] == nummer and g["name"].casefold() == name:
                    return self.json_antwort({"token": token, "paddle": nummer, "name": g["name"]})
        raise Fehler(404, "Name and guest number do not match.")

    def api_lot(self):
        token = self.token()
        d = self.body(20 * 1024 * 1024)
        titel = saeubern(d.get("title"), 80)
        bild = d.get("image")
        bild_roh = jpeg_aus(bild) if bild else None
        klein_roh = jpeg_aus(d.get("thumb")) if bild else None
        if bild and (not bild_roh or not klein_roh):
            raise Fehler(400, "The photo could not be read.")
        if not titel:
            raise Fehler(400, "Please give your object a title.")
        with LOCK:
            if not gast(token):
                raise Fehler(401, "Please join first.")
            if phase() != "open":
                raise Fehler(409, "Voting is closed, you can no longer add an object.")
            lid = eigenes_los(token)
            alte = []
            if lid:
                lot = S["lots"][lid]
                if bild_roh:
                    alte = [lot["img"], lot["thumb"]]
            else:
                if not bild_roh:
                    raise Fehler(400, "Please take a photo of your object.")
                lid = secrets.token_hex(6)
                lot = {"id": lid, "no": freie_losnummer(), "owner": token,
                       "created": jetzt_ms(), "title": titel}
                S["lots"][lid] = lot
            if bild_roh:
                marke = secrets.token_hex(4)
                lot["img"] = "%s-%s.jpg" % (lid, marke)
                lot["thumb"] = "%s-%s-k.jpg" % (lid, marke)
                bild_schreiben(lot["img"], bild_roh)
                bild_schreiben(lot["thumb"], klein_roh)
            lot["title"] = titel
            S["rev"] += 1
            speichern()
            for name in alte:
                bild_loeschen(name)
            antwort = los_oeffentlich(lot, token)
        self.json_antwort({"lot": antwort})

    def api_withdraw(self):
        token = self.token()
        self.body(1000)
        with LOCK:
            if not gast(token):
                raise Fehler(401, "Please join first.")
            if phase() != "open":
                raise Fehler(409, "Voting is already closed.")
            lid = eigenes_los(token)
            if not lid:
                raise Fehler(404, "You have not added an object.")
            los_entfernen(lid)
            speichern()
        self.json_antwort({"ok": True})

    def api_bids(self):
        token = self.token()
        gebote = self.body(200000).get("bids")
        if not isinstance(gebote, dict):
            raise Fehler(400, "Invalid vote.")
        with LOCK:
            if not gast(token):
                raise Fehler(401, "Please join first.")
            if phase() != "open":
                raise Fehler(409, "Voting is closed.")
            eigen = eigenes_los(token)
            sauber = {}
            for lid, n in gebote.items():
                if lid not in S["lots"] or lid == eigen:
                    continue
                if isinstance(n, bool) or not isinstance(n, int) or n < 0 or n > BUDGET:
                    raise Fehler(400, "Invalid number of coins.")
                if n:
                    sauber[lid] = n
            if sum(sauber.values()) > BUDGET:
                raise Fehler(400, "You only have %d %s." % (BUDGET, WAEHRUNG))
            S["bids"][token] = sauber
            speichern()
        self.json_antwort({"bids": sauber})

    # ---------- Verwaltung ----------
    def api_admin(self):
        with LOCK:
            self.admin_pruefen()
            ph = phase()
            ausgegeben = dict((t, sum(b.values())) for t, b in S["bids"].items())
            out = {
                "phase": ph, "closeAt": S["closeAt"], "now": jetzt_ms(), "honors": S["honors"],
                "guestUrl": S["guestUrl"], "autoUrl": auto_url(), "url": gaeste_url(),
                "online": gaeste_url().startswith("https://"),
                "wifiSsid": S["wifiSsid"], "wifiPass": S["wifiPass"],
                "currency": WAEHRUNG, "budget": BUDGET, "stats": statistik(),
                "guests": sorted(({"paddle": g["paddle"], "name": g["name"],
                                   "spent": ausgegeben.get(t, 0)}
                                  for t, g in S["guests"].items()), key=lambda x: x["paddle"]),
                "lots": sorted(({"id": l["id"], "no": l["no"], "title": l["title"],
                                 "thumb": bild_url(l["thumb"])}
                                for l in S["lots"].values()), key=lambda x: x["no"]),
            }
            if ph in ("closed", "revealed"):
                out["results"] = [dict((k, v) for k, v in r.items() if k != "owner")
                                  for r in ergebnis()]
        self.json_antwort(out)

    def api_admin_settings(self):
        d = self.body(10000)
        with LOCK:
            self.admin_pruefen()
            if "closeAt" in d:
                try:
                    S["closeAt"] = int(d["closeAt"])
                except (TypeError, ValueError):
                    raise Fehler(400, "Invalid time.")
            if "honors" in d:
                try:
                    S["honors"] = max(1, min(10, int(d["honors"])))
                except (TypeError, ValueError):
                    raise Fehler(400, "Invalid number.")
            if "guestUrl" in d:
                url = saeubern(d["guestUrl"], 200)
                if url and not re.match(r"^https?://", url):
                    url = "http://" + url
                S["guestUrl"] = url.rstrip("/")
            for k in ("wifiSsid", "wifiPass"):
                if k in d:
                    S[k] = re.sub(r"[\x00-\x1f\x7f]", "", str(d[k]))[:64]
            S["rev"] += 1
            speichern()
        self.json_antwort({"ok": True})

    def api_admin_phase(self):
        d = self.body(10000)
        ziel = d.get("phase")
        if ziel not in ("open", "closed", "revealed"):
            raise Fehler(400, "Unknown phase.")
        with LOCK:
            self.admin_pruefen()
            if ziel == "open":
                try:
                    minuten = max(1, min(600, int(d.get("minutes") or 15)))
                except (TypeError, ValueError):
                    minuten = 15
                if S["closeAt"] <= jetzt_ms() or d.get("minutes"):
                    S["closeAt"] = jetzt_ms() + minuten * 60000
            elif ziel == "closed" and S["phase"] == "open":
                S["closeAt"] = min(S["closeAt"], jetzt_ms())
            S["phase"] = ziel
            S["rev"] += 1
            speichern()
            antwort = {"ok": True, "phase": ziel, "closeAt": S["closeAt"]}
        self.json_antwort(antwort)

    def api_admin_delete_lot(self):
        lid = self.body(1000).get("id")
        with LOCK:
            self.admin_pruefen()
            if lid not in S["lots"]:
                raise Fehler(404, "This object does not exist anymore.")
            los_entfernen(lid)
            speichern()
        self.json_antwort({"ok": True})

    def api_admin_delete_guest(self):
        d = self.body(1000)
        with LOCK:
            self.admin_pruefen()
            token = None
            for t, g in S["guests"].items():
                if g["paddle"] == d.get("paddle"):
                    token = t
            if not token:
                raise Fehler(404, "This guest does not exist anymore.")
            lid = eigenes_los(token)
            if lid:
                los_entfernen(lid)
            del S["guests"][token]
            S["bids"].pop(token, None)
            S["rev"] += 1
            speichern()
        self.json_antwort({"ok": True})

    def api_admin_reset(self):
        d = self.body(1000)
        if d.get("confirm") != "RESET":
            raise Fehler(400, "Please type RESET to confirm.")
        with LOCK:
            self.admin_pruefen()
            for lot in S["lots"].values():
                bild_loeschen(lot["img"])
                bild_loeschen(lot["thumb"])
            for name in os.listdir(BILDER):
                if name.endswith(".jpg"):
                    bild_loeschen(name)
            S.update({"guests": {}, "lots": {}, "bids": {}, "phase": "open",
                      "nextPaddle": ERSTE_JURYNUMMER})
            if S["closeAt"] <= jetzt_ms():
                S["closeAt"] = standard_zuschlag_ms()
            S["rev"] += 1
            speichern()
        self.json_antwort({"ok": True})


# ----------------------------------------------------------------------
# Seiten (HTML, CSS, JavaScript) werden unten eingefügt
# ----------------------------------------------------------------------
SEITEN = {}
SEITEN['/'] = ('text/html; charset=utf-8', r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#2b0810">
<title>Best Object Contest</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bodoni+Moda:ital,wght@0,400;0,600;0,700;1,400;1,600;1,700&family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="/static/app.css">
</head>
<body class="gast">
<header class="kopf">
  <button class="paddle" id="paddle" type="button" data-act="karte" aria-label="Your guest card" hidden>
    <svg viewBox="0 0 46 56" aria-hidden="true"><path d="M14 33L9 54L15.5 50L19 55L23 37Z" fill="#8f1d2c"/><path d="M32 33L37 54L30.5 50L27 55L23 37Z" fill="#b02a3a"/><ellipse cx="23" cy="21" rx="21" ry="20" fill="#fbf8f2"/><ellipse cx="23" cy="21" rx="17.5" ry="16.5" fill="none" stroke="#cfa95a" stroke-width="1.5"/></svg>
    <b id="paddle-nr"></b>
  </button>
  <div class="kopf-text"><span class="marke">Best Object Contest</span><span class="uhr" id="uhr">&nbsp;</span></div>
  <span class="netz" id="netz" title="Connection to the laptop"></span>
</header>
<nav class="reiter" id="reiter" role="tablist" aria-label="Sections" hidden></nav>
<main class="inhalt" id="app"><p class="leise">Loading …</p></main>
<div class="konto" id="konto" hidden>
  <div class="konto-innen">
    <div class="konto-zeile"><span class="konto-zahl" id="rest">100</span><span id="rest-text">coins left</span><span class="speicher" id="speicher" role="status"></span></div>
    <div class="balken" aria-hidden="true"><i id="balken" style="width:0%"></i></div>
  </div>
</div>
<div class="lb" id="lb" role="dialog" aria-modal="true" aria-label="View" hidden>
  <button class="lb-zu" type="button" data-act="zu" aria-label="Close">×</button>
  <div id="lb-inhalt"></div>
</div>
<script src="/static/app.js"></script>
<script src="/static/gast.js"></script>
</body>
</html>
""")

SEITEN['/buehne'] = ('text/html; charset=utf-8', r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stage · Best Object Contest</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bodoni+Moda:ital,wght@0,400;0,600;0,700;1,400;1,600;1,700&family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="/static/app.css">
</head>
<body class="buehne">
<div class="live" id="live">
  <section class="spot" id="spot" aria-live="polite"></section>
  <aside class="tafel">
    <h1>Best Object <span class="nowrap">Contest</span></h1>
    <p class="unter">Vote for your favorite object!</p>
    <div class="cd-block"><span class="cd-label" id="cd-label">Voting ends in</span><span class="cd" id="cd">&nbsp;</span></div>
    <dl class="zahlen">
      <div><dt>Guests</dt><dd id="z-bieter">0</dd></div>
      <div><dt>Objects</dt><dd id="z-lose">0</dd></div>
      <div><dt id="z-taler-name">Coins given</dt><dd id="z-taler">0</dd></div>
    </dl>
    <div class="qr-karte">
      <div class="qr" id="qr"></div>
      <div><b>Join and vote</b><span>Scan with your phone camera</span><span class="url" id="url"></span><span id="wlan" hidden></span></div>
    </div>
  </aside>
</div>
<div class="show" id="show" hidden></div>
<div class="ecke">
  <a href="/admin" target="_blank" rel="noopener">Admin</a>
  <button type="button" id="b-zuschlag">Close voting</button>
  <button type="button" id="b-voll">Full screen</button>
</div>
<script src="/static/app.js"></script>
<script src="/static/buehne.js"></script>
</body>
</html>
""")

SEITEN['/admin'] = ('text/html; charset=utf-8', r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#2b0810">
<title>Admin · Best Object Contest</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bodoni+Moda:ital,wght@0,400;0,600;0,700;1,400;1,600;1,700&family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="/static/app.css">
</head>
<body class="verwaltung">
<header class="kopf">
  <div class="kopf-text"><span class="marke">Admin · Best Object Contest</span><span class="uhr" id="uhr">&nbsp;</span></div>
  <a class="knopf klein zweit" href="/buehne" target="_blank" rel="noopener">Stage</a>
</header>
<main class="inhalt">
  <section class="karte" id="pin-box" hidden>
    <h2>Admin PIN</h2>
    <p class="leise">You find it in the Terminal window on the laptop.</p>
    <form id="pin-form" class="pin-form">
      <input id="pin-ein" inputmode="numeric" autocomplete="off" aria-label="Admin PIN">
      <button class="knopf klein" type="submit">Continue</button>
    </form>
    <p class="fehlertext" id="pin-fehler" hidden></p>
  </section>

  <div class="admin-raster" id="admin" hidden>
    <section class="karte">
      <h2>Voting</h2>
      <div class="status-zeile"><b id="phase-text"></b><span class="leise" id="phase-info"></span></div>
      <div id="phase-knoepfe" class="reihe"></div>
      <form id="f-zuschlag" class="karte unterkarte">
        <label class="feld"><span>Voting ends at (then the results are shown)</span><input type="datetime-local" id="zuschlag" required></label>
        <button class="knopf zweit" type="submit">Save time</button>
      </form>
    </section>

    <section class="karte">
      <h2>For tonight</h2>
      <p class="leise" id="gast-hinweis">This link is in the QR code. Guests must be on the same Wi-Fi as this laptop.</p>
      <code class="code" id="gast-url"></code>
      <div class="reihe">
        <a class="knopf" href="/buehne" target="_blank" rel="noopener">Open stage</a>
        <a class="knopf zweit" href="/schild" target="_blank" rel="noopener">Entrance sign</a>
      </div>
      <p class="leise" id="statistik"></p>
    </section>

    <form class="karte" id="f-einst">
      <h2>Settings</h2>
      <label class="feld"><span>Number of winners shown on stage</span><input type="number" min="1" max="10" id="e-ehren"></label>
      <label class="feld"><span>Wi-Fi name (for the sign and the stage)</span><input id="e-ssid" autocomplete="off"></label>
      <label class="feld"><span>Wi-Fi password</span><input id="e-pass" autocomplete="off"></label>
      <label class="feld"><span>Guest link (leave empty = automatic)</span><input id="e-url" autocomplete="off" inputmode="url"></label>
      <button class="knopf" type="submit">Save settings</button>
    </form>

    <section class="karte" id="k-ergebnis" hidden>
      <h2>Results</h2>
      <p class="leise">With all names. Only visible here and on the stage.</p>
      <div class="lauftext"><table class="liste" id="t-erg"></table></div>
    </section>

    <section class="karte">
      <h2>Objects <span class="zahl" id="n-lose"></span></h2>
      <p class="leise">No names here, so you hosts can vote fairly too.</p>
      <div class="lauftext"><table class="liste" id="t-lose"></table></div>
    </section>

    <section class="karte">
      <h2>Guests <span class="zahl" id="n-gaeste"></span></h2>
      <p class="leise">Someone joined twice? Deleting a guest also deletes their votes and their object.</p>
      <div class="lauftext"><table class="liste" id="t-gaeste"></table></div>
    </section>

    <form class="karte" id="f-reset">
      <h2>Reset everything</h2>
      <p class="leise">Deletes all guests, photos and votes, for example after testing. Settings and PIN stay.</p>
      <label class="feld"><span>Type RESET to confirm</span><input id="r-text" autocomplete="off" autocapitalize="characters"></label>
      <button class="knopf gefahr" type="submit">Reset</button>
    </form>
  </div>
</main>
<script src="/static/app.js"></script>
<script src="/static/admin.js"></script>
</body>
</html>
""")

SEITEN['/schild'] = ('text/html; charset=utf-8', r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrance sign · Best Object Contest</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bodoni+Moda:ital,wght@0,400;0,600;0,700;1,400;1,600;1,700&family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="/static/app.css">
</head>
<body class="schildseite">
<div class="werkzeug">
  <button class="knopf klein" type="button" id="drucken">Print</button>
  <a class="knopf klein zweit" href="/admin">Add Wi-Fi details</a>
</div>
<article class="a4" id="blatt">
  <header>
    <span class="ober">Welcome!</span>
    <h1>Best Object <span class="nowrap">Contest</span></h1>
    <p>Bring an object. Vote for your favorite. The most coins wins.</p>
  </header>
  <div class="qr-paar" id="qr-paar"><p>Loading QR codes …</p></div>
  <ol class="schritte">
    <li>Scan the code and enter your name.</li>
    <li>Take a photo of your object and give it a title. Nobody sees who brought it.</li>
    <li>Write your object’s number on its little sign and put it in the display case.</li>
    <li id="schritt-taler">Give your 100 coins to your favorite objects. Voting ends at midnight.</li>
  </ol>
  <footer><span id="fuss-zeit">Winners are announced at midnight.</span><br>Bribes are accepted in liquid form.</footer>
</article>
<script src="/static/app.js"></script>
<script src="/static/schild.js"></script>
</body>
</html>
""")

SEITEN['/static/app.css'] = ('text/css; charset=utf-8', r"""/* VOICE: festlich und augenzwinkernd, ein Auktionshaus bei Nacht
   IDEA: Museumswand mit Goldrahmen, weißen Museumsschildern und Jurykarten
   PICTURE: gerahmte Exponate auf weinroter Wand, Vitrine im Spotlicht, Siegerschleifen
   COLOUR+TYPE: Weinrot als Wand, Messing als Akzent, Papierweiß für Schilder; Bodoni Moda + Inter
   LAYOUT: Handy zuerst in einer Spalte; Bühne für 16:9 zweigeteilt; Schild auf A4 */
:root {
  --wand: #44111b; --wand-tief: #2b0810; --wand-hell: #5a1825; --flaeche: rgba(255, 236, 214, .06);
  --linie: rgba(236, 211, 147, .24); --messing: #cfa95a; --messing-hell: #efd796; --messing-tief: #8c6a2b;
  --papier: #fbf8f2; --papier-2: #efe8dc; --tinte: #1f1517; --tinte-leise: #6d5a57;
  --text: #f7ede9; --text-leise: #d9bfbd; --warn: #ffb3a3;
  --serif: "Bodoni Moda", "Bodoni 72", Didot, "Bodoni MT", Georgia, serif;
  --sans: Inter, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  color-scheme: dark;
}
* { box-sizing: border-box; min-width: 0; }
[hidden] { display: none !important; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; min-height: 100vh; color: var(--text); font: 16px/1.5 var(--sans); background: var(--wand-tief); overflow-x: clip; }
body::before { content: ""; position: fixed; inset: 0; z-index: -1;
  background: radial-gradient(130% 70% at 50% -10%, #6c2030 0%, var(--wand) 46%, var(--wand-tief) 100%); }
button, input, select { font: inherit; color: inherit; }
button { cursor: pointer; -webkit-tap-highlight-color: transparent; }
:focus-visible { outline: 3px solid var(--messing-hell); outline-offset: 2px; }
h1, h2, h3 { text-wrap: balance; }
.unsichtbar { position: absolute; width: 1px; height: 1px; opacity: 0; overflow: hidden; pointer-events: none; }
.leise { color: var(--text-leise); font-size: 14.5px; margin: 0; }
.zahl { font-variant-numeric: tabular-nums; white-space: nowrap; }

/* ---------- Knöpfe und Felder ---------- */
.knopf { display: inline-flex; align-items: center; justify-content: center; gap: 8px; width: 100%; min-height: 50px;
  padding: 12px 20px; border: 0; border-radius: 999px; font-weight: 650; font-size: 16.5px; color: #26170a;
  background: linear-gradient(180deg, var(--messing-hell), var(--messing));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .45), 0 6px 18px rgba(0, 0, 0, .32); }
.knopf:disabled { opacity: .45; cursor: not-allowed; }
.knopf.zweit { background: transparent; color: var(--messing-hell); box-shadow: inset 0 0 0 1.5px var(--messing); }
.knopf.gefahr { background: transparent; color: var(--warn); box-shadow: inset 0 0 0 1.5px var(--warn); }
.knopf.klein { width: auto; min-height: 44px; padding: 8px 16px; font-size: 15px; }
.link { border: 0; background: none; padding: 10px 4px; color: var(--messing-hell); text-decoration: underline;
  text-underline-offset: 3px; font-size: 15px; min-height: 44px; }
.leise .link { min-height: 0; padding: 0 2px; font-size: inherit; }
.feld { display: grid; gap: 6px; }
.feld > span { font-size: 14px; font-weight: 550; color: var(--text-leise); }
.feld input, .feld select { width: 100%; min-height: 50px; padding: 12px 14px; border-radius: 12px; font-size: 16px;
  border: 1.5px solid var(--linie); background: rgba(0, 0, 0, .28); color: var(--text); }
.feld input:focus, .feld select:focus { outline: none; border-color: var(--messing); box-shadow: 0 0 0 3px rgba(207, 169, 90, .25); }
.reihe { display: flex; gap: 10px; flex-wrap: wrap; }
.reihe > * { flex: 1 1 160px; }
.karte { display: grid; gap: 14px; padding: 18px; border-radius: 18px; background: var(--flaeche); border: 1px solid var(--linie); }
.karte h2 { margin: 0; font: 600 24px/1.1 var(--serif); }
.hinweis { padding: 12px 14px; border-radius: 12px; background: rgba(207, 169, 90, .14); border: 1px solid rgba(207, 169, 90, .4); font-size: 15px; }
.hinweis strong { color: var(--messing-hell); }
.fehlertext { color: var(--warn); font-size: 14.5px; margin: 0; }

/* ---------- Goldrahmen und Museumsschild ---------- */
.rahmen { position: relative; display: block; width: 100%; padding: 7px; border: 0; border-radius: 2px;
  background: linear-gradient(135deg, #7a5a22 0%, #e6c97f 22%, #9a7633 44%, #f3dea0 62%, #8a6728 82%, #d9b867 100%);
  box-shadow: 0 12px 26px rgba(0, 0, 0, .5), inset 0 0 0 1px rgba(255, 240, 200, .35); }
.rahmen::after { content: ""; position: absolute; inset: 7px; pointer-events: none;
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, .4), inset 0 3px 10px rgba(0, 0, 0, .35); }
.rahmen img { display: block; width: 100%; aspect-ratio: 1 / 1; object-fit: cover; background: #e8e0d2; }
.rahmen.frei img { aspect-ratio: auto; object-fit: contain; background: #1b0b0e; }
.schild { position: relative; background: var(--papier); color: var(--tinte); border-radius: 3px; padding: 10px 12px 12px;
  box-shadow: 0 5px 14px rgba(0, 0, 0, .38); }
.losnr { display: flex; align-items: center; gap: 8px; font: 600 13px/1.2 var(--sans); color: var(--tinte-leise); }
.titel { margin: 4px 0 0; font: italic 600 17px/1.22 var(--serif); color: var(--tinte); overflow-wrap: anywhere; }
.neu { padding: 2px 7px; border-radius: 999px; background: #7d1d2c; color: #fff; font: 700 11px/1.4 var(--sans); }
.eigen-marke { margin-top: 10px; padding: 9px 10px; border-radius: 999px; text-align: center; background: var(--papier-2);
  color: var(--tinte-leise); font-size: 14px; font-weight: 600; }

/* ---------- Gäste-App: Kopf und Reiter ---------- */
.kopf { position: sticky; top: 0; z-index: 20; display: flex; align-items: center; gap: 12px;
  padding: calc(env(safe-area-inset-top) + 8px) 16px 8px; background: rgba(36, 6, 13, .9);
  -webkit-backdrop-filter: blur(12px); backdrop-filter: blur(12px); border-bottom: 1px solid var(--linie); }
.kopf-text { flex: 1; display: grid; gap: 1px; }
.marke { font: 600 19px/1.15 var(--serif); }
.uhr { font-size: 13.5px; color: var(--text-leise); font-variant-numeric: tabular-nums; }
.uhr.bald { color: var(--messing-hell); font-weight: 600; }
.paddle { position: relative; display: grid; place-items: center; width: 46px; height: 56px; padding: 0; border: 0; background: none; flex: none; }
.paddle svg { position: absolute; inset: 0; width: 100%; height: 100%; }
.paddle b { position: relative; top: -6px; font: 700 15px/1 var(--serif); color: var(--tinte); }
.netz { width: 10px; height: 10px; border-radius: 50%; background: #79c38c; box-shadow: 0 0 0 3px rgba(121, 195, 140, .2); flex: none; }
.netz.weg { background: var(--warn); box-shadow: 0 0 0 3px rgba(255, 179, 163, .25); }
.reiter { display: flex; gap: 8px; max-width: 680px; margin: 0 auto; padding: 12px 16px 0; }
.reiter button { flex: 1; min-height: 44px; border-radius: 999px; border: 1.5px solid var(--linie); background: transparent;
  font-weight: 600; font-size: 15px; color: var(--text-leise); }
.reiter button[aria-selected="true"] { background: var(--papier); color: var(--tinte); border-color: var(--papier); }
.inhalt { max-width: 680px; margin: 0 auto; padding: 16px 16px 40px; display: grid; gap: 18px; }
.inhalt.mit-konto { padding-bottom: calc(env(safe-area-inset-bottom) + 120px); }

/* ---------- Willkommen ---------- */
.willkommen { display: grid; gap: 18px; padding-top: 4px; }
.vitrine { display: block; width: 168px; height: auto; margin: 0 auto -6px; }
.gross-titel { margin: 0; text-align: center; font: 700 clamp(34px, 9vw, 46px)/1.04 var(--serif); }
.unter { margin: -8px 0 0; text-align: center; color: var(--text-leise); }
.ablauf { margin: 0; padding: 0; list-style: none; counter-reset: s; display: grid; gap: 12px; }
.ablauf li { counter-increment: s; display: grid; grid-template-columns: 34px minmax(0, 1fr); gap: 12px; align-items: start; font-size: 15.5px; }
.ablauf li::before { content: counter(s); display: grid; place-items: center; width: 34px; height: 34px; border-radius: 50%;
  border: 1.5px solid var(--messing); color: var(--messing-hell); font: 700 16px/1 var(--serif); }
.ablauf b { color: var(--text); }
.ablauf span { color: var(--text-leise); }

/* ---------- Einreichen ---------- */
.foto-wahl { position: relative; display: grid; place-items: center; min-height: 220px; border-radius: 14px; cursor: pointer;
  border: 2px dashed rgba(236, 211, 147, .5); background: rgba(0, 0, 0, .22); overflow: hidden; text-align: center; }
.foto-wahl:focus-within { border-color: var(--messing-hell); }
.foto-leer { display: grid; justify-items: center; gap: 8px; padding: 24px; color: var(--text-leise); }
.foto-leer svg { width: 44px; height: 44px; }
.foto-leer b { color: var(--text); font-size: 17px; }
.foto-wahl img { display: block; width: 100%; max-height: 360px; object-fit: contain; }
.foto-wahl .wechseln { position: absolute; right: 10px; bottom: 10px; padding: 7px 12px; border-radius: 999px;
  background: rgba(20, 4, 8, .82); color: var(--text); font-size: 13.5px; font-weight: 600; }
.mein-los { display: grid; gap: 14px; justify-items: center; }
.mein-los .rahmen { max-width: 340px; }
.mein-los .schild { width: min(300px, 92%); text-align: center; }
.mein-los .losnr { justify-content: center; }
.gross-nr { font: 700 44px/1 var(--serif); color: var(--tinte); margin-top: 2px; }
.geheim { margin: 8px 0 0; font-size: 13.5px; color: var(--tinte-leise); }

/* ---------- Bieten ---------- */
.lose { display: grid; grid-template-columns: repeat(auto-fill, minmax(148px, 1fr)); gap: 22px 14px; }
@media (max-width: 335px) { .lose { grid-template-columns: minmax(0, 1fr); } }
.los { display: grid; gap: 12px; align-content: start; }
.los .rahmen { cursor: zoom-in; }
.los .schild { margin: 0 2px; }
.los.geboten .schild { box-shadow: 0 0 0 2.5px var(--messing-hell), 0 5px 14px rgba(0, 0, 0, .38); }
.stepper { display: grid; grid-template-columns: 44px minmax(0, 1fr) 44px; align-items: center; margin-top: 10px;
  border-radius: 999px; background: var(--papier-2); }
.stepper button { height: 44px; border: 0; border-radius: 999px; background: transparent; color: var(--tinte);
  font: 600 24px/1 var(--sans); display: grid; place-items: center; }
.stepper button:disabled { opacity: .28; cursor: default; }
.stepper input { width: 100%; height: 44px; border: 0; background: transparent; text-align: center; color: var(--tinte);
  font: 700 18px/1 var(--sans); font-variant-numeric: tabular-nums; padding: 0; border-radius: 8px; }
.stepper input:focus { outline: 2px solid var(--messing-tief); }
.stepper input:disabled { color: var(--tinte-leise); opacity: 1; -webkit-text-fill-color: var(--tinte-leise); }
.los.geboten .stepper { background: var(--messing-hell); }
.leer { text-align: center; padding: 32px 12px; color: var(--text-leise); }
.leer b { display: block; color: var(--text); font: 600 22px/1.2 var(--serif); margin-bottom: 6px; }
.banner { padding: 14px 16px; border-radius: 14px; background: var(--papier); color: var(--tinte); font-weight: 600; text-align: center; }
.konto { position: fixed; left: 0; right: 0; bottom: 0; z-index: 20; padding: 10px 16px calc(env(safe-area-inset-bottom) + 12px);
  background: rgba(36, 6, 13, .94); -webkit-backdrop-filter: blur(12px); backdrop-filter: blur(12px); border-top: 1px solid var(--linie); }
.konto-innen { max-width: 680px; margin: 0 auto; display: grid; gap: 8px; }
.konto-zeile { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.konto-zahl { font: 700 30px/1 var(--serif); color: var(--messing-hell); font-variant-numeric: tabular-nums; }
.speicher { margin-left: auto; font-size: 13.5px; color: var(--text-leise); white-space: nowrap; }
.speicher.fehler { color: var(--warn); }
.balken { height: 7px; border-radius: 4px; background: rgba(255, 255, 255, .12); overflow: hidden; }
.balken i { display: block; height: 100%; border-radius: 4px; background: linear-gradient(90deg, var(--messing-tief), var(--messing-hell)); transition: width .25s; }

/* ---------- Lightbox, Jurykarte, Toast ---------- */
.lb { position: fixed; inset: 0; z-index: 40; overflow-y: auto; background: rgba(22, 3, 8, .95);
  display: grid; place-items: center; padding: calc(env(safe-area-inset-top) + 64px) 16px calc(env(safe-area-inset-bottom) + 20px); }
.lb-fig { margin: 0; width: min(560px, 100%); display: grid; gap: 16px; }
.lb .rahmen img { max-height: 60vh; }
.lb-zu { position: fixed; top: calc(env(safe-area-inset-top) + 10px); right: 12px; z-index: 41; width: 48px; height: 48px;
  border: 0; border-radius: 50%; background: rgba(255, 255, 255, .14); color: var(--text); font-size: 28px; line-height: 1; }
.karten-blatt { display: grid; gap: 14px; justify-items: center; text-align: center; padding: 22px 18px; width: min(380px, 100%);
  background: var(--papier); color: var(--tinte); border-radius: 18px; }
.karten-blatt .gross-nr { font-size: 64px; }
.karten-blatt p { margin: 0; color: var(--tinte-leise); }
.karten-blatt .knopf.zweit { color: var(--tinte); box-shadow: inset 0 0 0 1.5px var(--tinte-leise); }
.toast { position: fixed; left: 50%; bottom: calc(env(safe-area-inset-bottom) + 110px); z-index: 60; max-width: calc(100% - 32px);
  transform: translate(-50%, 16px); opacity: 0; transition: opacity .25s, transform .25s; pointer-events: none;
  padding: 11px 18px; border-radius: 16px; background: var(--papier); color: var(--tinte); font-weight: 600; text-align: center;
  box-shadow: 0 10px 28px rgba(0, 0, 0, .45); }
.toast.an { opacity: 1; transform: translate(-50%, 0); }

/* ---------- Ergebnis ---------- */
.ergebnis { display: grid; gap: 22px; }
.ergebnis h1 { margin: 6px 0 0; text-align: center; font: 700 clamp(38px, 11vw, 54px)/1 var(--serif); color: var(--messing-hell); }
.ergebnis h2 { margin: 8px 0 0; font: 600 24px/1.1 var(--serif); }
.sieger { display: grid; gap: 14px; justify-items: center; margin: 0; }
.sieger .rahmen { max-width: 380px; }
.sieger .rosette.angeheftet { top: -14px; right: -8px; width: 68px; }
.sieger .schild { width: min(340px, 94%); text-align: center; }
.sieger .losnr { justify-content: center; }
.sieger .titel { font-size: 23px; }
.sieger .von { margin: 8px 0 0; font-size: 15px; color: var(--tinte-leise); }
.sieger .von b { color: var(--tinte); }
.taler { margin: 6px 0 0; font-weight: 700; font-variant-numeric: tabular-nums; }
.rang { margin: 0; padding: 0; list-style: none; display: grid; gap: 10px; }
.rang li { display: grid; grid-template-columns: 34px 56px minmax(0, 1fr) auto; gap: 12px; align-items: center;
  padding: 8px 12px 8px 8px; border-radius: 14px; background: var(--flaeche); border: 1px solid var(--linie); }
.rang li.ich { border-color: var(--messing); background: rgba(207, 169, 90, .14); }
.rang .platz { font: 700 20px/1 var(--serif); text-align: center; color: var(--messing-hell); }
.rang img { width: 56px; height: 56px; object-fit: cover; border-radius: 4px; border: 2px solid var(--messing); }
.rang .was { display: grid; gap: 1px; }
.rang .was b { font: italic 600 16px/1.2 var(--serif); }
.rang .was span { font-size: 13px; color: var(--text-leise); }
.rang .anz { font-weight: 700; text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }

/* ---------- Bühne (Fernseher / Beamer) ---------- */
body.buehne { overflow: hidden; height: 100vh; cursor: default; }
.live { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 4vw; height: 100vh; padding: 5vh 4.5vw; align-items: center; }
.spot { position: relative; display: grid; justify-items: center; align-content: center; gap: 3vh; height: 100%; }
.spot::before { content: ""; position: absolute; inset: -5vh -2vw auto; height: 70%; z-index: -1;
  background: radial-gradient(50% 60% at 50% 0%, rgba(255, 233, 176, .22), transparent 70%); }
.spot .rahmen { width: auto; padding: 1.1vw; }
.spot .rahmen::after { inset: 1.1vw; }
.spot .rahmen img { width: auto; height: 58vh; max-width: 48vw; aspect-ratio: auto; object-fit: contain; background: #e8e0d2; }
.spot .schild { min-width: 22vw; max-width: 44vw; padding: 1.4vh 1.4vw 1.8vh; text-align: center; }
.spot .losnr { justify-content: center; font-size: clamp(13px, 1.25vw, 22px); }
.spot .titel { font-size: clamp(20px, 2.3vw, 42px); }
.spot .von { margin: .6vh 0 0; font-size: clamp(12px, 1.05vw, 18px); color: var(--tinte-leise); }
.spot.wechsel .rahmen, .spot.wechsel .schild { animation: auftritt .9s ease both; }
@keyframes auftritt { from { opacity: 0; transform: translateY(14px); } to { opacity: 1; transform: none; } }
.leere-wand { display: grid; place-items: center; width: 40vw; height: 52vh; border: 2px dashed var(--linie); border-radius: 6px;
  text-align: center; color: var(--text-leise); font: italic 600 clamp(18px, 2vw, 34px)/1.3 var(--serif); padding: 3vw; }
.tafel { display: grid; gap: 2.8vh; align-content: center; }
.tafel h1 { margin: 0; font: 700 clamp(28px, 3.6vw, 70px)/1.04 var(--serif); }
.nowrap { white-space: nowrap; }
.tafel .unter { margin: -1.4vh 0 0; text-align: left; font-size: clamp(14px, 1.3vw, 24px); }
.cd-block { display: grid; gap: .4vh; }
.cd-label { font-size: clamp(14px, 1.3vw, 24px); color: var(--text-leise); }
.cd { font: 700 clamp(40px, 6.4vw, 124px)/1 var(--serif); color: var(--messing-hell); font-variant-numeric: tabular-nums; letter-spacing: .01em; }
.cd.datum { font-size: clamp(28px, 3.6vw, 70px); }
.zahlen { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 1.4vw; margin: 0; }
.zahlen div { padding: 1.4vh 1vw; border-top: 1px solid var(--linie); }
.zahlen dt { font-size: clamp(12px, 1.05vw, 20px); color: var(--text-leise); }
.zahlen dd { margin: .3vh 0 0; font: 700 clamp(22px, 2.8vw, 54px)/1 var(--serif); font-variant-numeric: tabular-nums; }
.qr-karte { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 1.6vw; align-items: center; padding: 1.4vw;
  border-radius: 14px; background: var(--papier); color: var(--tinte); }
.qr-karte .qr { width: clamp(120px, 11.5vw, 230px); }
.qr svg { display: block; width: 100%; height: auto; }
.qr-karte b { display: block; font: 700 clamp(18px, 1.9vw, 36px)/1.1 var(--serif); }
.qr-karte span { display: block; margin-top: .6vh; font-size: clamp(12px, 1.1vw, 20px); color: var(--tinte-leise); }
.qr-karte .url { color: var(--tinte); font-weight: 700; overflow-wrap: anywhere; }
.ecke { position: fixed; left: 14px; bottom: 12px; z-index: 30; display: flex; gap: 8px; opacity: .35; transition: opacity .2s; }
.ecke:hover, .ecke:focus-within { opacity: 1; }
.zeigt .ecke { display: none; }
.ecke a, .ecke button { padding: 8px 12px; border-radius: 999px; border: 1px solid var(--linie); background: rgba(0, 0, 0, .3);
  color: var(--text); font-size: 13px; text-decoration: none; }
.show { position: fixed; inset: 0; z-index: 20; display: grid; place-items: center; padding: 6vh 6vw; text-align: center;
  background: radial-gradient(90% 70% at 50% 0%, #6c2030 0%, var(--wand) 50%, var(--wand-tief) 100%); }
.folie { display: grid; gap: 3vh; justify-items: center; width: 100%; animation: auftritt .7s ease both; }
.folie h1 { margin: 0; font: 700 clamp(36px, 6vw, 120px)/1.02 var(--serif); }
.folie h2 { margin: 0; font: 600 clamp(22px, 3vw, 56px)/1.1 var(--serif); color: var(--messing-hell); }
.folie p { margin: 0; font-size: clamp(16px, 1.7vw, 32px); color: var(--text-leise); }
.folie .tipp { font-size: clamp(13px, 1.1vw, 20px); opacity: .7; }
.folie .knopf { width: auto; padding: 1.6vh 3vw; font-size: clamp(16px, 1.6vw, 30px); }
.folie-lose { display: flex; justify-content: center; gap: 4vw; flex-wrap: wrap; width: 100%; }
.folie-los { display: grid; gap: 2.4vh; justify-items: center; }
.folie-los .rahmen { width: auto; padding: 1vw; }
.folie-los .rahmen::after { inset: 1vw; }
.folie-los .rahmen img { width: auto; height: 46vh; max-width: 40vw; aspect-ratio: auto; object-fit: contain; background: #e8e0d2; }
.folie-los .schild { min-width: 24vw; max-width: 40vw; padding: 1.4vh 1.6vw 2vh; }
.folie-los .losnr { justify-content: center; font-size: clamp(13px, 1.2vw, 22px); }
.folie-los .titel { font-size: clamp(20px, 2.4vw, 44px); }
.folie-los .taler { font-size: clamp(14px, 1.4vw, 26px); color: var(--tinte); }
.folie-los .von { margin: 1vh 0 0; font-size: clamp(15px, 1.6vw, 30px); color: var(--tinte-leise); animation: auftritt .8s 1.4s ease both; }
.folie-los .von b { color: var(--tinte); }
.folie.sieg .folie-los .rahmen img { height: 42vh; }
.folie.sieg { gap: 2.4vh; }
.folie.sieg h1 { color: var(--messing-hell); font-size: clamp(44px, 6.8vw, 130px); }
.ruf { font: italic 700 clamp(40px, 7vw, 140px)/1.1 var(--serif); min-height: 1.2em; }
.ruf span { animation: auftritt .35s ease both; }
.rosette { display: block; width: clamp(110px, 11vw, 210px); height: auto; overflow: visible; filter: drop-shadow(0 8px 14px rgba(0, 0, 0, .4)); }
.rosette.angeheftet { position: absolute; z-index: 2; top: -16px; right: -22px; width: clamp(70px, 7.5vw, 140px); transform: rotate(10deg); }
.rosette.pop { animation: pop .8s .3s cubic-bezier(.2, 1.5, .4, 1) both; }
.rosette.zittert { animation: zittern .14s linear infinite; }
@keyframes pop { from { opacity: 0; transform: scale(.2) rotate(-30deg); } to { opacity: 1; transform: scale(1) rotate(10deg); } }
@keyframes zittern { 0%, 100% { transform: rotate(-2.5deg); } 50% { transform: rotate(2.5deg); } }
.blitz { animation: blitz .9s ease-out; }
@keyframes blitz { 0% { box-shadow: inset 0 0 0 100vmax rgba(255, 240, 200, .35); } 100% { box-shadow: inset 0 0 0 100vmax rgba(255, 240, 200, 0); } }
.ehren { margin: 0; padding: 0; list-style: none; display: grid; gap: 1.6vh; width: min(80vw, 1100px); text-align: left; }
.ehren li { display: grid; grid-template-columns: 6vw 7vw minmax(0, 1fr) auto; gap: 2vw; align-items: center;
  padding: 1.2vh 1.6vw; border-radius: 12px; background: var(--flaeche); border: 1px solid var(--linie); }
.ehren .platz { font: 700 clamp(24px, 3vw, 56px)/1 var(--serif); color: var(--messing-hell); text-align: center; }
.ehren img { width: 7vw; height: 7vw; object-fit: cover; border: 3px solid var(--messing); border-radius: 4px; }
.ehren b { display: block; color: var(--text); font: italic 600 clamp(18px, 2vw, 38px)/1.15 var(--serif); }
.ehren span { font-size: clamp(13px, 1.3vw, 24px); color: var(--text-leise); }
.ehren .anz { font: 700 clamp(18px, 2vw, 38px)/1 var(--serif); white-space: nowrap; color: var(--messing-hell); }
.pin-form { display: flex; gap: 10px; justify-content: center; flex-wrap: wrap; }
.pin-form input { width: 12em; min-height: 50px; padding: 10px 14px; border-radius: 12px; border: 1.5px solid var(--linie);
  background: rgba(0, 0, 0, .3); color: var(--text); font-size: 20px; text-align: center; letter-spacing: .2em; }
@media (max-aspect-ratio: 1/1) {
  body.buehne { overflow: auto; height: auto; }
  .live { grid-template-columns: minmax(0, 1fr); height: auto; }
  .spot .rahmen img { height: 40vh; max-width: 80vw; }
  .spot .schild { max-width: 80vw; }
}

/* ---------- Verwaltung ---------- */
.verwaltung .inhalt { max-width: 1100px; }
.admin-raster { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 18px; align-items: start; }
.status-zeile { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.status-zeile b { font: 700 26px/1.1 var(--serif); color: var(--messing-hell); }
.liste { width: 100%; border-collapse: collapse; font-size: 15px; }
.liste th { text-align: left; font-size: 13px; color: var(--text-leise); font-weight: 600; padding: 6px 8px; border-bottom: 1px solid var(--linie); }
.liste td { padding: 8px 6px; border-bottom: 1px solid rgba(236, 211, 147, .12); vertical-align: middle; }
.liste td:last-child { padding-right: 0; }
.liste td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.liste img { width: 44px; height: 44px; object-fit: cover; border-radius: 4px; border: 2px solid var(--messing); display: block; }
.liste .knopf { min-height: 38px; padding: 6px 12px; font-size: 13.5px; }
.lauftext { overflow-x: auto; }
.unterkarte { padding: 14px; background: rgba(0, 0, 0, .18); }
.verwaltung .pin-form { justify-content: flex-start; }
a.knopf { text-decoration: none; }
.code { display: block; padding: 10px 12px; border-radius: 10px; background: rgba(0, 0, 0, .3); font: 600 14.5px/1.4 ui-monospace, Menlo, Consolas, monospace; overflow-wrap: anywhere; }

/* ---------- Eingangsschild (A4) ---------- */
body.schildseite { background: #d9d2c7; color: var(--tinte); }
body.schildseite::before { display: none; }
.werkzeug { display: flex; gap: 10px; justify-content: center; padding: 16px; }
.schildseite .knopf.zweit { color: var(--tinte); box-shadow: inset 0 0 0 1.5px var(--tinte-leise); }
.schildseite #pin-ein { width: 12em; font-size: 20px; padding: 10px; text-align: center; border-radius: 10px; border: 1px solid #b9ada0; background: #fff; color: var(--tinte); }
.a4 { width: 210mm; min-height: 297mm; margin: 0 auto 24px; padding: 16mm 16mm 14mm; background: var(--papier); display: grid;
  grid-template-rows: auto auto 1fr auto; gap: 9mm; box-shadow: 0 10px 40px rgba(0, 0, 0, .25); }
.a4 header { text-align: center; display: grid; gap: 3mm; justify-items: center; }
.a4 .ober { font: 600 12pt/1.2 var(--sans); color: var(--tinte-leise); }
.a4 h1 { margin: 0; font: 700 40pt/1 var(--serif); color: var(--wand); }
.a4 header p { margin: 0; font: italic 600 15pt/1.3 var(--serif); }
.qr-paar { display: grid; grid-template-columns: repeat(auto-fit, minmax(0, 1fr)); gap: 10mm; }
.qr-box { display: grid; gap: 3mm; justify-items: center; text-align: center; padding: 7mm 5mm; border: 1.2mm solid var(--messing); border-radius: 3mm; }
.qr-box .qr { width: 62mm; }
.qr-box h2 { margin: 0; font: 700 20pt/1.1 var(--serif); }
.qr-box p { margin: 0; font-size: 12pt; color: var(--tinte-leise); }
.qr-box .fest { color: var(--tinte); font-weight: 700; font-size: 13pt; overflow-wrap: anywhere; }
.schritte { margin: 0; padding: 0; list-style: none; counter-reset: s; display: grid; gap: 5mm; align-content: start; }
.schritte li { counter-increment: s; display: grid; grid-template-columns: 12mm minmax(0, 1fr); gap: 5mm; align-items: center; font-size: 14pt; line-height: 1.35; }
.schritte li::before { content: counter(s); display: grid; place-items: center; width: 12mm; height: 12mm; border-radius: 50%;
  background: var(--wand); color: var(--messing-hell); font: 700 16pt/1 var(--serif); }
.a4 footer { text-align: center; font: italic 600 13pt/1.4 var(--serif); color: var(--wand); border-top: 0.4mm solid var(--messing); padding-top: 5mm; }
@media print {
  @page { size: A4; margin: 0; }
  body.schildseite { background: #fff; }
  .werkzeug { display: none; }
  .a4 { margin: 0; box-shadow: none; }
}
@media (max-width: 820px) { .a4 { width: 100%; min-height: 0; padding: 8mm; } }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: .01ms !important; animation-delay: 0s !important; transition-duration: .01ms !important; }
}
""")

SEITEN['/static/app.js'] = ('application/javascript; charset=utf-8', r"""/* Gemeinsame Helfer für alle Seiten des Vitrinen-Wettbewerbs */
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
""")

SEITEN['/static/gast.js'] = ('application/javascript; charset=utf-8', r"""/* Gäste-App: Jurykarte holen, Exponat einreichen, Taler vergeben, Ergebnis ansehen */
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
""")

SEITEN['/static/buehne.js'] = ('application/javascript; charset=utf-8', r"""/* Bühne: Diashow, Countdown und QR-Code; um Mitternacht die Siegerehrung */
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
""")

SEITEN['/static/admin.js'] = ('application/javascript; charset=utf-8', r"""/* Verwaltung: Abstimmung steuern, Zeit, Einstellungen, Exponate und Jury */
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
""")

SEITEN['/static/schild.js'] = ('application/javascript; charset=utf-8', r"""/* Eingangsschild: A4 mit QR-Codes für WLAN und Wettbewerb */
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
""")

SEITEN['/favicon.svg'] = ('image/svg+xml', r"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#44111b"/><path d="M22 36L16 60L24 55L28 61L32 40Z" fill="#b02a3a"/><path d="M42 36L48 60L40 55L36 61L32 40Z" fill="#8f1d2c"/><circle cx="32" cy="26" r="19" fill="#d9b45a"/><circle cx="32" cy="26" r="14" fill="#f4e2a6"/><text x="32" y="33" text-anchor="middle" font-family="Georgia, serif" font-weight="700" font-size="19" fill="#44111b">1</text></svg>
""")


def main():
    global PORT
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="Best Object Contest")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--online", action="store_true")
    ap.add_argument("--kein-browser", action="store_true")
    args = ap.parse_args()
    PORT = args.port
    laden()
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError:
        print("Port %d is already in use. Try:  python3 %s --port 8080"
              % (PORT, os.path.basename(__file__)))
        sys.exit(1)
    pin = S["pin"]
    zuschlag = dt.datetime.fromtimestamp(S["closeAt"] / 1000).strftime("%d %b %Y at %H:%M")
    buehne = "http://localhost:%d/buehne?pin=%s" % (PORT, pin)
    print("")
    print("  ==========================================================")
    print("   BEST OBJECT CONTEST is running")
    print("  ==========================================================")
    print("   Guests (QR code is on the stage):     %s" % gaeste_url())
    print("   Stage for the TV:                     %s" % buehne)
    print("   Admin:                                http://localhost:%d/admin?pin=%s" % (PORT, pin))
    print("   Entrance sign to print:               http://localhost:%d/schild?pin=%s" % (PORT, pin))
    print("   Admin PIN (for the hosts' phones):    %s" % pin)
    print("   Voting ends: %s" % zuschlag)
    print("   Data folder: %s" % DATEN)
    print("")
    print("   Keep the laptop plugged in and awake. Stop with Ctrl+C.")
    print("   When you start it again, everything is still there.")
    print("  ==========================================================")
    print("")
    if args.online:
        programm = cloudflared_finden()
        if programm:
            atexit.register(tunnel_stoppen)
            print("   ONLINE: starting the free online link, this takes a few seconds ...", flush=True)
            tunnel_starten(programm)
        else:
            cloudflared_hilfe()
    if not args.kein_browser:
        try:
            webbrowser.open(buehne)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        tunnel_stoppen()
        print("\n  Contest stopped. Thanks for playing!")


if __name__ == "__main__":
    main()
