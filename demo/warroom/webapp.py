"""A tiny intranet web app for the War Room range (the web-attack and slow-DoS target).

It has a login form and a search page so that SQL-injection, XSS and login guessing produce realistic
HTTP traffic. It stores nothing and runs no queries: the IDS only sees flow records (sizes, timing,
counts), so what matters is the traffic's shape, not a real vulnerability.
"""
import html
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PAGE = """<!doctype html><title>Intranet</title><h1>ACME intranet</h1>
<form method=post action=/login><input name=user><input name=password type=password><button>Log in</button></form>
<form action=/search><input name=q><button>Search</button></form>{body}"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body):
        data = PAGE.format(body=body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/search":
            q = parse_qs(u.query).get("q", [""])[0]
            rows = "".join(f"<li>result {i} for {html.escape(q)}</li>" for i in range(5))
            return self._send(200, f"<ul>{rows}</ul>")
        return self._send(200, "<p>Welcome.</p>")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(n).decode(errors="replace"))
        ok = form.get("user", [""])[0] == "alice" and form.get("password", [""])[0] == "correct-horse"
        return self._send(200 if ok else 401, "<p>Welcome back.</p>" if ok else "<p>Wrong user or password.</p>")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 80), Handler).serve_forever()
