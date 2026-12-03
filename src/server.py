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
# @@SEITEN@@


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
