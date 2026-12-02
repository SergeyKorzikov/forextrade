"""Local controller and dashboard, standard library only."""
import argparse
import hmac
import http.cookies
import json
from pathlib import Path
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import webbrowser
from controller import Controller

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    def __init__(self, address, data_dir):
        self.controller = Controller(data_dir)
        self.lock = threading.RLock()
        token_file = Path(data_dir) / "connection.key"
        if not token_file.exists():
            token_file.write_text(secrets.token_hex(24), encoding="ascii")
            try:
                token_file.chmod(0o600)
            except OSError:
                pass
        self.token = token_file.read_text(encoding="ascii").strip()
        if len(self.token)<32:
            raise ValueError("connection.key is invalid")
        super().__init__(address, Handler)
        self.origin = "http://127.0.0.1:" + str(self.server_address[1])

class Handler(BaseHTTPRequestHandler):
    server_version = "ForexH1/1.0"
    def log_message(self, *_):
        pass  # Keep token-bearing login URLs out of the access log.

    def send(self, status, content, kind="application/json; charset=utf-8", headers=None):
        body = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; connect-src 'self'")
        for key,value in (headers or {}).items():
            self.send_header(key,value)
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        authorization = self.headers.get("Authorization","")
        if authorization.startswith("Bearer "):
            return hmac.compare_digest(authorization[7:], self.server.token)
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie",""))
        except http.cookies.CookieError:
            return False
        return "fx_session" in cookie and hmac.compare_digest(cookie["fx_session"].value,self.server.token)

    def do_GET(self):
        from urllib.parse import urlsplit, parse_qs
        parsed = urlsplit(self.path)
        if parsed.path=="/" and "token" in parse_qs(parsed.query):
            token=parse_qs(parsed.query)["token"][0]
            if hmac.compare_digest(token,self.server.token):
                return self.send(303,"","text/plain",{"Location":"/","Set-Cookie":"fx_session="+token+"; HttpOnly; SameSite=Strict; Path=/"})
        if not self.authorized():
            return self.send(401,"Open the link shown in the launcher.","text/plain; charset=utf-8")
        if parsed.path=="/":
            return self.send(200,Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8"),"text/html; charset=utf-8")
        if parsed.path=="/api/status":
            with self.server.lock:
                view=self.server.controller.view()
                view["connection_token"]=self.server.token
            return self.send(200,json.dumps(view,ensure_ascii=False))
        return self.send(404,"{}")

    def do_POST(self):
        if not self.authorized():
            return self.send(401,'{"error":"unauthorized"}')
        origin=self.headers.get("Origin")
        if origin and origin!=self.server.origin:
            return self.send(403,'{"error":"origin"}')
        if self.headers.get_content_type()!="application/json":
            return self.send(415,'{"error":"application/json required"}')
        try:
            length=int(self.headers.get("Content-Length","0"))
            if length<=0 or length>1_048_576:
                return self.send(413,'{"error":"size"}')
            self.connection.settimeout(5)
            body=json.loads(self.rfile.read(length).decode("utf-8"),
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("NaN")))
            if not isinstance(body,dict):
                raise ValueError("Expected a JSON object")
            with self.server.lock:
                if self.path=="/v1/poll":
                    response=self.server.controller.accept(body)
                    return self.send(200,response,"text/plain; charset=utf-8")
                if self.path=="/api/clear-halt":
                    self.server.controller.clear_halt()
                    return self.send(200,'{"ok":true}')
                if self.path=="/api/config":
                    self.server.controller.configure(body)
                    return self.send(200,'{"ok":true}')
            return self.send(404,"{}")
        except (ValueError, KeyError, TypeError, OverflowError) as error:
            return self.send(400,json.dumps({"error":str(error)},ensure_ascii=False))
        except Exception:
            import traceback
            traceback.print_exc()
            return self.send(500,'{"error":"Application error. Check the launcher output."}')

def main():
    parser=argparse.ArgumentParser(description="Forex H1 / MT5")
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--data-dir",default=str(Path(__file__).parent/"data"))
    parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    if not 1024<=args.port<=65535:
        parser.error("Port must be between 1024 and 65535")
    server=Server(("127.0.0.1",args.port),args.data_dir)
    url=server.origin+"/?token="+server.token
    print("Forex H1 starts in signals-only mode on first launch.")
    print("Dashboard: "+url)
    print("Copy the connection key from the dashboard into the MT5 Expert Advisor.")
    print("State directory: "+str(Path(args.data_dir).resolve()))
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.controller.db.close()
if __name__=="__main__":
    main()
