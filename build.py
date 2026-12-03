"""Builds the single file contest.py from the files in src/.

Run after changing anything in src/:   python3 build.py
"""
import os

HIER = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HIER, "src")
OUT = os.path.join(HIER, "contest.py")

dateien = [
    ("/", "gast.html", "text/html; charset=utf-8"),
    ("/buehne", "buehne.html", "text/html; charset=utf-8"),
    ("/admin", "admin.html", "text/html; charset=utf-8"),
    ("/schild", "schild.html", "text/html; charset=utf-8"),
    ("/static/app.css", "app.css", "text/css; charset=utf-8"),
    ("/static/app.js", "app.js", "application/javascript; charset=utf-8"),
    ("/static/gast.js", "gast.js", "application/javascript; charset=utf-8"),
    ("/static/buehne.js", "buehne.js", "application/javascript; charset=utf-8"),
    ("/static/admin.js", "admin.js", "application/javascript; charset=utf-8"),
    ("/static/schild.js", "schild.js", "application/javascript; charset=utf-8"),
    ("/favicon.svg", "favicon.svg", "image/svg+xml"),
]

teile = []
for pfad, name, ctype in dateien:
    with open(os.path.join(SRC, name), encoding="utf-8") as f:
        inhalt = f.read()
    # the files are embedded as raw triple-quoted strings
    assert '"""' not in inhalt, name
    assert not inhalt.rstrip("\n").endswith("\\"), name
    teile.append('SEITEN[%r] = (%r, r"""%s""")\n' % (pfad, ctype, inhalt))

with open(os.path.join(SRC, "server.py"), encoding="utf-8") as f:
    server = f.read()
assert "# @@SEITEN@@" in server
server = server.replace("# @@SEITEN@@\n", "\n".join(teile))

with open(OUT, "w", encoding="utf-8") as f:
    f.write(server)
print("built:", OUT, os.path.getsize(OUT), "bytes,", server.count("\n"), "lines")
