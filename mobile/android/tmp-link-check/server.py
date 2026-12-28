"""A stand-in for crush.lu (8000) and a provider (9000)."""

import http.server
import threading

BACK = "http%3A%2F%2F10.0.2.2%3A8000%2Faccounts%2Fluxid%2Flogin%2Fcallback%2F"
FORM = b"""<form id=f method=post action="/accounts/luxid/login/?process=connect"></form>
<script>setTimeout(() => document.getElementById('f').submit(), 2000)</script>"""


class Site(http.server.BaseHTTPRequestHandler):
    def answer(self, status, body=b"ok", **headers):
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def note(self):
        app = "CrushLUAndroid" in self.headers.get("User-Agent", "")
        print(
            f"SEEN {self.server.server_port} {self.command} {self.path} "
            f"app={app} cookie={self.headers.get('Cookie', '-')}",
            flush=True,
        )

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.note()
        self.answer(
            302,
            Location=f"http://10.0.2.2:9000/authorize?state=s1&redirect_uri={BACK}",
        )

    def do_GET(self):
        self.note()
        if "/login/callback/" in self.path:
            return self.answer(302, Location="/en/linked/")
        if self.path.startswith("/en/dashboard/"):
            return self.answer(200, FORM, Set_Cookie="sid=webview; Path=/")
        self.answer(200)

    def log_message(self, *args):
        pass


for port in (9000, 8000):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Site)
    threading.Thread(target=server.serve_forever).start()
