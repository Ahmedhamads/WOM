"""FastAPI HTTP side: bootstrap, registration, /ab/mobile/*, assets, health.


Same contracts as httpapi.py (which stays as the stdlib fallback), but on
FastAPI so the whole server is one ASGI app plus the TCP game server.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from . import db

log = logging.getLogger("wom.api")

HANDSHAKE_KEY = b"PeakRocks2013z0_!"
DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
ASSET_DIR = os.environ.get("WOM_ASSET_DIR", os.path.join(os.path.dirname(__file__), "..", "assets-remote"))

PUBLIC_HOST = os.environ.get("WOM_PUBLIC_HOST", "womdam.falix.app")
TCP_PORT = int(os.environ.get("WOM_TCP_PORT", "55401"))


def create_app(public_host: str | None = None, tcp_port: int | None = None) -> FastAPI:
    host = public_host or PUBLIC_HOST
    port = int(tcp_port or TCP_PORT)
    app = FastAPI(title="War of Mercenaries server", version="1.0")

    async def form(request: Request) -> dict:
        try:
            raw = await request.body()
        except Exception:
            return {}
        from urllib.parse import parse_qs
        return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}

    # ---- health -----------------------------------------------------------
    @app.get("/health")
    async def health():
        return {"ok": True, "game_port": port, "host": host}

    # ---- bootstrap --------------------------------------------------------
    @app.post("/ab/api")
    async def bootstrap(request: Request):
        f = await form(request)
        action = f.get("action", "")
        if action == "getMobileUsers":
            return JSONResponse(db.all_player_ids())
        if action == "getMobileUser":
            try:
                gameid = int(f.get("pid") or f.get("id") or "1")
            except ValueError:
                return JSONResponse({"ok": False, "error": "bad pid"}, status_code=400)
            player = db.get_or_create_player(gameid)
            return {"ip": host, "port": str(port), "gameid": gameid,
                    "name": player.get("name"), "disabletutorials": True}
        return JSONResponse({"ok": False, "error": "unknown action %r" % action}, status_code=400)

    # ---- registration -----------------------------------------------------
    @app.post("/account/register")
    async def register(request: Request):
        f = await form(request)
        return {"data": db.register(f.get("email", ""), f.get("password", ""), f.get("name"))}

    # ---- /ab/mobile/* -----------------------------------------------------
    @app.post("/ab/mobile/{action:path}")
    async def mobile(action: str, request: Request):
        f = await form(request)

        if action == "handshake":
            body = f.get("body", "")
            sig = f.get("sig", "")
            if body:
                want = hmac.new(HANDSHAKE_KEY, body.encode(), hashlib.sha256).hexdigest()
                if sig and sig.lower() != want.lower():
                    log.warning("handshake signature mismatch")
            try:
                info = json.loads(body) if body else {}
            except ValueError:
                info = {}
            device = info.get("and_id") or info.get("ios_udid") or info.get("mobile_udid") or ""
            return {"success": True, "data": {
                "token": db.create_token(device),
                "expires": int(time.time()) + 2592000,
                "mobile_udid": device,
            }}

        if action == "authenticate":
            token = f.get("token", "")
            player = db.token_player(token) if token else None
            if player is None:
                return {"success": False, "data": {"error": "bad token"}}
            return {"success": True, "data": {
                "serverUrl": host, "serverPort": str(port),
                "chatServerUrl": host, "chatServerPort": port,
                "gameid": player["id"], "sig": "", "timestamp": int(time.time()),
                "fbid": "", "kid": "1", "cid": "1",
                "disabletutorials": True, "token": token,
            }}

        if action == "language/get":
            lang = (f.get("id") or "en").lower()
            name = "lang-ar.bin" if lang.startswith("ar") else "lang-en.bin"
            path = os.path.join(DATA_DIR, name)
            if not os.path.isfile(path):
                return {"success": False, "data": {"errorCode": 0}}
            with open(path, "rb") as fh:
                return {"success": True, "data": base64.b64encode(fh.read()).decode()}

        player = db.token_player(f["token"]) if f.get("token") else None
        pid = player["id"] if player else None

        if action == "language/set":
            return {"success": True, "data": {}}

        if action == "announcement/all":
            items = db.announcements_for(pid) if pid else []
            return {"success": True, "data": [
                {"id": a["id"], "title": a["title"], "text": a["body"],
                 "date": a["created_at"]} for a in items]}

        if action == "announcement/seen":
            if pid and f.get("id"):
                db.mark_announcement_seen(pid, int(f["id"]))
            return {"success": True, "data": {}}

        if action == "inbox/count":
            n = len(db.friend_requests_for(pid)) if pid else 0
            return {"success": True, "data": {"count": n}}

        if action == "inbox/retrieve":
            rows = db.friend_requests_for(pid) if pid else []
            return {"success": True, "data": [
                {"id": r["id"], "from": [r["from_id"], None, "0:Player"]} for r in rows]}

        if action in ("inbox/accept", "inbox/approve"):
            if pid and f.get("id"):
                req_id = int(f["id"])
                rows = [r for r in db.friend_requests_for(pid) if int(r["id"]) == req_id]
                db.resolve_friend_request(req_id, pid, "accepted")
                if rows:
                    db.add_friend(pid, int(rows[0]["from_id"]))
            return {"success": True, "data": {}}

        if action == "inbox/reject":
            if pid and f.get("id"):
                db.resolve_friend_request(int(f["id"]), pid, "rejected")
            return {"success": True, "data": {}}

        if action == "inbox/send":
            target = f.get("to") or f.get("playerId") or f.get("gameid")
            if pid and target:
                try:
                    db.add_friend_request(pid, int(target))
                except ValueError:
                    pass
            return {"success": True, "data": {}}

        if action == "inbox/acceptAndSend":
            if pid and f.get("id"):
                db.resolve_friend_request(int(f["id"]), pid, "accepted")
            return {"success": True, "data": {}}

        if action == "inbox/getBlockedFriends":
            return {"success": True, "data": []}

        if action == "inbox/makeWallPost":
            return {"success": True, "data": {}}

        if action == "client/updateSettings":
            if pid:
                settings = {k: v for k, v in f.items() if k != "token"}
                db.save_settings(pid, settings)
            return {"success": True, "data": db.load_settings(pid) if pid else {}}

        if action == "trackLogin":
            if pid:
                db.record_login(pid)
            return {"success": True, "data": {}}

        if action == "notify/updateDeviceToken":
            if pid:
                db.set_device_token(pid, f.get("token", ""))
            return {"success": True, "data": {}}

        if action == "notify/fbLogin":
            return {"success": True, "data": {}}

        if action == "external/getUrls":
            base = "http://%s" % host
            return {"success": True, "data": {
                "support": base + "/support", "privacy": base + "/privacy",
                "terms": base + "/terms", "facebook": ""}}

        if action == "payment/information":
            # a private server sells nothing
            return {"success": True, "data": {"products": []}}

        if action in ("payment/ios/validate", "payment/android/validate"):
            return {"success": False, "data": {"error": "purchases are disabled"}}

        if action in ("rateApp", "contact"):
            return {"success": True, "data": {}}

        log.info("mobile action %r acknowledged", action)
        return {"success": True, "data": {}}

    # ---- remote assets ----------------------------------------------------
    @app.get("/audio/{path:path}")
    async def audio(path: str):
        full = os.path.normpath(os.path.join(ASSET_DIR, path))
        if not full.startswith(os.path.abspath(ASSET_DIR)) or not os.path.isfile(full):
            return PlainTextResponse("not found", status_code=404)
        return FileResponse(full)

    return app


app = create_app()
