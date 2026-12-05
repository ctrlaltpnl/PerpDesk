"""Tries the web version on this PC before it goes to Vercel: serves web/dist and follows vercel.json's rewrites.
    node web/build.mjs  then  python web/serve-local.py   ->   http://localhost:8790
"""
import json
import re
import sys
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parent
DIST = WEB / "dist"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8790
RULES = []
for r in json.loads((WEB.parent / "vercel.json").read_text(encoding="utf-8"))["rewrites"]:
    names = re.findall(r":(\w+)", r["source"])
    pattern = "^" + re.sub(r":(\w+)", r"(?P<\1>[^/]+)", re.escape(r["source"]).replace("\\:", ":")) + "$"
    RULES.append((re.compile(pattern), r["destination"], names))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(DIST), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        for rx, dest, names in RULES:
            m = rx.match(path)
            if not m:
                continue
            for n in names:
                dest = dest.replace(":" + n, m.group(n))
            if dest.startswith("http"):
                try:
                    req = urllib.request.Request(dest, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=15) as r:
                        data, ctype = r.read(), r.headers.get("Content-Type") or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except Exception:
                    self.send_error(404)
                return
            self.path = dest
            break
        super().do_GET()


print(f"Perp Desk web (local test) at http://localhost:{PORT}", flush=True)
ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
