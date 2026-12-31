"""Stand-in for crush.lu (10.0.2.2:8000) and a provider (port 8001)."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

CRUSH = "http://10.0.2.2:8000"
TARGETS = {
    # A sign-in of nobody's app: Facebook answers with a page of its own.
    "facebook": "https://www.facebook.com/v24.0/dialog/oauth?client_id=1&state=x",
    "consent": "http://localhost:8001/dialog?to=consent",
    "auto": "http://localhost:8001/dialog?to=auto",
    "hop": "http://localhost:8001/dialog?to=hop",
}
BUTTON = (
    "<!doctype html><meta name=viewport content='width=device-width'>"
    "<title>{0}</title><form method=post action='{1}'>"
    "<button style='position:fixed;inset:0;width:100%;font-size:40px'>{0}</button></form>"
)


def intent(url, package):
    parts = urlsplit(url)
    return (
        f"intent://{url.split('://', 1)[1]}#Intent;scheme={parts.scheme};"
        f"package={package};S.browser_fallback_url={quote(url, safe='')};end"
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def note(self):
        print(self.command, self.headers.get("Host"), self.path, flush=True)

    def page(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def to(self, url):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.note()
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/start":
            self.page(BUTTON.format("Continue", f"/go?{url.query}"))
        elif url.path == "/dialog" and q["to"] == "auto":
            self.to(f"{CRUSH}/callback?code=1")
        elif url.path == "/dialog":
            self.to(f"http://127.0.0.1:8001/m-dialog?to={q['to']}")
        elif url.path == "/m-dialog":
            self.page(BUTTON.format("Consent", f"/confirm?to={q['to']}"))
        elif url.path == "/hop":
            self.to(f"{CRUSH}/callback?code=1")
        elif url.path == "/callback":
            self.to(f"{CRUSH}/complete")
        elif url.path == "/complete":
            self.page(
                "<!doctype html><meta name=viewport content='width=device-width'>"
                "<a id=b href='crushlutest://auth?code=1' style='position:fixed;"
                "inset:0;font-size:40px'>Back to the app</a>"
                "<script>location.href = document.getElementById('b').href</script>"
            )
        else:
            self.send_error(404)

    def do_POST(self):
        self.note()
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/confirm":
            hop = "http://localhost:8001/hop"
            self.to(hop if q["to"] == "hop" else f"{CRUSH}/callback?code=1")
            return
        target = TARGETS[q["t"]]
        how, _, package = q["v"].partition("-")
        package = {"ours": "lu.crush.app", "installed": "com.android.settings"}.get(package)
        if how == "plain":
            self.to(target)
        elif how == "redirect":
            self.to(intent(target, package))
        else:
            address = json.dumps(intent(target, package))
            self.page(f"<!doctype html><p>...<script>location.replace({address})</script>")


for port in (8001, 8000):
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever).start()
print("ready", file=sys.stderr, flush=True)
