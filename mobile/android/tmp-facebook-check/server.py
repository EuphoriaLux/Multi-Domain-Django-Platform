import json, pathlib, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
FIX = pathlib.Path(sys.argv[1]); ANSWER = pathlib.Path(sys.argv[2])
class H(BaseHTTPRequestHandler):
    def do(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        path = self.path.split("?")[0]; status, answer, cookies = 200, {}, []
        if path.endswith("/config/"):
            answer = {"minSupportedVersion": "0.0.0", "storeUrl": "", "facebook": {"appId": "123456789", "clientToken": "abc"}}
        elif path.endswith("/auth/facebook/"):
            if ANSWER.read_text().strip() == "new": status, answer = 409, {"code": "use_browser"}
            else:
                answer = {"member": {}}
                cookies = ["csrftoken=c; Path=/; Max-Age=9999", "sessionid=s; Path=/; Max-Age=9999; HttpOnly"]
        elif path.endswith("/home/"): answer = json.loads((FIX / "home.json").read_text())
        elif path.endswith("/events/"): answer = json.loads((FIX / "events.json").read_text())
        elif path.endswith("/sign-out/"): answer = {"ok": True}
        elif path.startswith("/api/app/"): status, answer = 404, {"code": "not_found"}
        print(status, self.command, self.path, body[:400], flush=True)
        data = json.dumps(answer).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
        for c in cookies: self.send_header("Set-Cookie", c)
        self.end_headers(); self.wfile.write(data)
    do_GET = do_POST = do
    def log_message(self, *a): pass
ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
