import json, pathlib, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

FIX = pathlib.Path(sys.argv[1])
ALL = ["luxid", "apple", "facebook", "google", "microsoft"]
BACK = "crushlulocal://auth?code=c"
HANDOFF = "/api/mobile/android/auth/handoff/"


class H(BaseHTTPRequestHandler):
    def html(self, text):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<meta name=viewport content='width=device-width'><style>a{{display:block;padding:20px 0}}</style><h1>{text}</h1>".encode())

    def go(self, url, status=302):
        self.send_response(status)
        self.send_header("Location", url)
        self.end_headers()

    def do(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        url = urlsplit(self.path)
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        if "favicon" in path:
            return self.go("/none")
        print(self.command, self.path[:130], "| site:", self.headers.get("Sec-Fetch-Site"),
              "user:", self.headers.get("Sec-Fetch-User"), body[:80], flush=True)
        if path == HANDOFF:
            provider = query.get("provider")
            if query.get("done") == "facebook":
                return self.html(f"Signed in <a href='{BACK}'>Go back to the app</a>")
            if query.get("done"):
                return self.go(BACK)
            if provider == "facebook":
                page = "http://localhost:8000/facebook"
                return self.go("intent://localhost:8000/facebook#Intent;scheme=http;package=lu.crush.app.local;"
                               f"S.browser_fallback_url={quote(page, safe='')};end")
            if provider:
                return self.go(f"http://127.0.0.1:8000/{provider}")
            return self.html("The sign-in page")
        callback = "http://localhost:8000/callback?done="
        if path == "/other":
            return self.html(f"Other site <a href='http://localhost:8000{HANDOFF}?provider=google'>Win a prize</a>")
        if path == "/google":  # signed in there already: nothing to tap
            return self.go(callback + "google")
        if path == "/microsoft":  # the same, but a script goes on
            return self.html(f"Microsoft<script>setTimeout(()=>location.replace('{callback}microsoft'),700)</script>")
        if path in ("/luxid", "/facebook"):
            return self.html(f"{path[1:]} <a href='{callback}{path[1:]}'>Yes that is me</a>")
        if path == "/apple":
            return self.html(f"Apple <form method=post action='{callback}apple'><button>Yes that is me</button></form>")
        if path == "/callback":
            return self.go(f"{HANDOFF}?done={query['done']}")
        status, answer, cookies = 200, {}, []
        if path.endswith("/config/"):
            answer = {"minSupportedVersion": "0.0.0", "storeUrl": "", "facebook": None, "signInWith": ALL}
        elif path.endswith("/auth/exchange/"):
            answer = {"member": {}}
            cookies = ["csrftoken=c; Path=/; Max-Age=9999", "sessionid=s; Path=/; Max-Age=9999; HttpOnly"]
        elif path.endswith("/home/"):
            answer = json.loads((FIX / "home.json").read_text())
        elif path.endswith("/events/"):
            answer = json.loads((FIX / "events.json").read_text())
        else:
            status, answer = 404, {"code": "not_found"}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
