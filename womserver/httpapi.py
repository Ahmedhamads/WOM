"""HTTP side: bootstrap document, registration, health, remote assets.

The client calls, in this order:
  POST /ab/api            action=getMobileUsers          -> JSON array of ids
  POST /ab/api            action=getMobileUser&pid=<id>  -> {ip, port, gameid, ...}
  POST /account/register  email, password                -> {data:{ok, gameid}}
then it opens the TCP socket to ip:port.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import db

log = logging.getLogger("wom.http")

HANDSHAKE_KEY = b"PeakRocks2013z0_!"

ASSET_DIR = os.environ.get("WOM_ASSET_DIR", os.path.join(os.path.dirname(__file__), "..", "assets-remote"))


def make_handler(public_host, tcp_port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                return self._json({"ok": True})
            if path.startswith("/audio/"):
                return self._asset(path)
            if path == "/ab/api":
                return self._bootstrap({})
            if path.startswith("/ab/mobile/"):
                return self._mobile(path[len("/ab/mobile/"):], {})
            return self._json({"ok": False, "error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            if path == "/ab/api":
                return self._bootstrap(form)
            if path == "/account/register":
                return self._register(form)
            if path.startswith("/ab/mobile/"):
                return self._mobile(path[len("/ab/mobile/"):], form)
            return self._json({"ok": False, "error": "not found"}, 404)

        def _bootstrap(self, form):
            action = form.get("action", "")
            if action == "getMobileUsers":
                return self._json(db.all_player_ids())
            if action == "getMobileUser":
                pid = form.get("pid") or form.get("id") or "1"
                try:
                    gameid = int(pid)
                except ValueError:
                    return self._json({"ok": False, "error": "bad pid"}, 400)
                player = db.get_or_create_player(gameid)
                return self._json({
                    "ip": public_host,
                    "port": str(tcp_port),
                    "gameid": gameid,
                    "name": player.get("name"),
                    "disabletutorials": True,
                })
            return self._json({"ok": False, "error": "unknown action %r" % action}, 400)

        def _mobile(self, action, form):
            """The /ab/mobile/* calls. Envelope is {"success":true,"data":{...}}."""
            if action == "handshake":
                body = form.get("body", "")
                sig = form.get("sig", "")
                if body:
                    want = hmac.new(HANDSHAKE_KEY, body.encode(), hashlib.sha256).hexdigest()
                    if sig and sig.lower() != want.lower():
                        log.warning("handshake signature mismatch")
                try:
                    info = json.loads(body) if body else {}
                except ValueError:
                    info = {}
                device = info.get("and_id") or info.get("ios_udid") or info.get("mobile_udid") or ""
                token = db.create_token(device)
                return self._json({"success": True, "data": {
                    "token": token,
                    "expires": int(__import__("time").time()) + 2592000,
                    "mobile_udid": device,
                }})

            if action == "authenticate":
                token = form.get("token", "")
                player = db.token_player(token) if token else None
                if player is None:
                    return self._json({"success": False, "data": {"error": "bad token"}})
                return self._json({"success": True, "data": {
                    "serverUrl": public_host,
                    "serverPort": str(tcp_port),
                    "chatServerUrl": public_host,
                    "chatServerPort": tcp_port,
                    "gameid": player["id"],
                    "sig": "",
                    "timestamp": int(__import__("time").time()),
                    "fbid": "",
                    "kid": "1",
                    "cid": "1",
                    "disabletutorials": True,
                    "token": token,
                }})

            if action == "language/get":
                # The client puts this straight into documentConfiguration.lang_definitions
                # and Base64-decodes it, then refuses to connect without it.
                # Serve the client's own language file, base64-encoded.
                lang = (form.get("id") or "en").lower()
                name = "lang-ar.bin" if lang.startswith("ar") else "lang-en.bin"
                path = os.path.join(os.path.dirname(__file__), "..", "data", name)
                if not os.path.isfile(path):
                    return self._json({"success": False, "data": {"errorCode": 0}})
                with open(path, "rb") as fh:
                    blob = base64.b64encode(fh.read()).decode()
                return self._json({"success": True, "data": blob})

            if action == "language/set":
                return self._json({"success": True, "data": {}})

            if action == "announcement/all":
                return self._json({"success": True, "data": []})

            if action == "inbox/count":
                return self._json({"success": True, "data": {"count": 0}})

            if action in ("inbox/retrieve", "inbox/getBlockedFriends"):
                return self._json({"success": True, "data": []})

            if action == "external/getUrls":
                return self._json({"success": True, "data": {}})

            # anything else the client may ask for: acknowledge, empty data
            log.info("mobile action %r acknowledged", action)
            return self._json({"success": True, "data": {}})

        def _register(self, form):
            result = db.register(form.get("email", ""), form.get("password", ""), form.get("name"))
            return self._json({"data": result})

        def _asset(self, path):
            rel = path[len("/audio/"):].replace("..", "")
            full = os.path.join(ASSET_DIR, rel)
            if not os.path.isfile(full):
                return self._send(404, b"not found", "text/plain")
            ctype = "audio/mpeg" if full.endswith(".mp3") else "application/octet-stream"
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), ctype)

    return Handler


def serve(public_host, tcp_port, host="0.0.0.0", port=21871):
    httpd = ThreadingHTTPServer((host, port), make_handler(public_host, tcp_port))
    log.info("http api listening on %s:%s", host, port)
    return httpd
