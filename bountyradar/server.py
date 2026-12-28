#!/usr/bin/env python3
"""Tiny dashboard server for the Sprite: GET / shows the latest digest,
GET /run rescans, GET /healthz for checks. Stdlib only."""
import html, os
from http.server import BaseHTTPRequestHandler, HTTPServer
from agent import run, DIGEST

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            body, code = b"ok", 200
        elif self.path == "/run":
            r = run()
            body, code = r["digest"].encode(), 200
        else:
            try:
                with open(DIGEST) as f: text = f.read()
            except Exception:
                text = run()["digest"]
            body = ("<!doctype html><meta charset=utf-8><title>BountyRadar ID</title>"
                    "<body style='font-family:system-ui;max-width:760px;margin:2rem auto;padding:0 1rem'>"
                    "<h1>🛰️ BountyRadar ID</h1><p>Personal agent di Fly Sprite buat bug bounty hunter Indonesia. "
                    "Scan tiap hari, filter pay-to-submit, ringkasan Bahasa Indonesia via Sprites connector.</p>"
                    f"<pre style='white-space:pre-wrap;background:#111;color:#eee;padding:1rem;border-radius:8px'>{html.escape(text)}</pre>"
                    "<p><a href=/run>Scan ulang</a></p></body>").encode()
            code = 200
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"BountyRadar ID di :{port}")
    HTTPServer(("0.0.0.0", port), H).serve_forever()
