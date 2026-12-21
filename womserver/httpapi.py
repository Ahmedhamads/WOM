"""HTTP side: the mobile login chain, bootstrap document, registration, health.

The client's boot order, read out of the 1.5.2 client itself
(`wom/controller/command/mobile/HandleRetrieveFlashVarsCommand.as`,
`MobileExternalInterfaceEventCommand.as`, `wom/service/mobile/MobileConnectionService.as`):

  1. POST /ab/mobile/language/get   id, version, platform, mobile_udid
       <- {"success":true,"data": <the language document, JSON text>}
     The client stores `data` as documentConfiguration.lang_definitions and then
     runs its own strict JSON decoder over it (BootstrapInternationalizationCommand:
     `pText.install(lang, PJSON.decode(getParameter("lang_definitions")))`).
     A parse error there leaves the app without text; it must be plain JSON,
     and it must not be base64 and must not carry a length prefix.

  2. POST /ab/mobile/handshake      body=<json>, sig=<HMAC-SHA256 of body>
       <- {"success":true,"data":{"token":..,"expires":..,"mobile_udid":..}}
     Only sent once the app decides to connect: either a stored login type
     ("Peak-Last-Login-Type_2") or a tap on the guest button on the login screen.

  3. POST /ab/mobile/authenticate   token
       <- {"success":true,"data":{"ip":..,"port":..,"gameid":..,"sig":..,"timestamp":..}}
     The client copies this whole object over its document configuration and runs
     init(), which sets serverUrl from `ip` and serverPort from `port`. No `ip`
     means it tries to connect to "undefined" - so `ip` and `port` are the two
     keys that actually matter here.

  4. TCP connect to ip:port, then {"t":"authenticate", ...} over the game protocol.
"""

import base64
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import struct
import zlib
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import db, render
from .registry import ONLINE

log = logging.getLogger("wom.http")

HANDSHAKE_KEY = b"PeakRocks2013z0_!"

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("WOM_DATA_DIR", os.path.join(_HERE, "..", "data"))
ASSET_DIR = os.environ.get("WOM_ASSET_DIR", os.path.join(_HERE, "..", "assets-remote"))

def _silent_wav(seconds=1.0, rate=22050):
    """A real, fully formed silent WAV.

    A hand-made one-frame MP3 is not a valid stream for every decoder, and the
    client loads these on the main thread, so a malformed file is the last thing
    it should get. This is plain 16-bit mono PCM.
    """
    frames = int(rate * seconds)
    data = b"\x00\x00" * frames
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    header += b"data" + struct.pack("<I", len(data))
    return header + data


SILENT_WAV = _silent_wav()
# silent | 404 | empty  - the client's own audio fetch is what it is; 404 is the
# safest answer (no decoder involvement), the others are there to switch without
# a new build.
AUDIO_MODE = (os.environ.get("WOM_AUDIO_MODE") or "404").strip().lower()
# which zip is running, so a stale deployment is visible in the log and in /diag
BUILD = (os.environ.get("WOM_BUILD") or "m36").strip()

# Remote assets: the client asks the server for art and sound under this prefix.
# We serve none of it. The client answers a 404 for an asset it needs by asking
# again, about ten times a second and forever, which stalls whatever was loading
# it - so the safe default is to advertise no prefix at all and let the client
# use the art bundled in the APK, exactly as the offline build did.
# Persisted in data/server-settings.json; /admin/assets flips it.
SETTINGS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "server-settings.json")


def _client_unharvested(remaining_ms, period_hours, capacity):
    """What ConstructableActionCommandHelper.calculateUnharvestedGoldAmount returns.

    (full - remaining) * capacity / full, with full = period * capacity * 3.6e6.
    Anything above zero means the client treats a City Center tap as a collect
    and never opens the panel.
    """
    full = float(period_hours) * float(capacity) * 3600000.0
    if full <= 0:
        return 0
    remaining = max(0.0, min(full, float(remaining_ms)))
    return int((full - remaining) * float(capacity) / full)


def _experience_for_level(level):
    """The client's own level table (ExperienceUtil.calculateExperienceOfLevel)."""
    level = int(level)
    if level >= 5:
        return 7500.0 * (1.4 ** (level - 5))
    return {4: 5000.0, 3: 3500.0, 2: 900.0}.get(level, 0.0)


def _load_settings():
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}


def _save_settings(values):
    try:
        os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(values, fh, indent=1, sort_keys=True)
        os.replace(tmp, SETTINGS_PATH)
        return True
    except OSError:
        log.exception("could not save %s", SETTINGS_PATH)
        return False


_SETTINGS = _load_settings()
ASSET_FALLBACK = os.environ.get("WOM_ASSET_FALLBACK") or _SETTINGS.get("asset_fallback", "swf")
_env_assets = os.environ.get("WOM_REMOTE_ASSETS")
if _env_assets is None:
    REMOTE_ASSETS = bool(_SETTINGS.get("remote_assets", False))
else:
    REMOTE_ASSETS = _env_assets.strip() not in ("0", "no", "false", "")
# every /audio/ path asked for, so a retry loop is visible in one look
ASSET_HITS = collections.Counter()


def _png(width, height, rgba=(0, 0, 0, 0)):
    """A tiny valid PNG, built with the standard library."""
    raw = b"".join(b"\x00" + bytes(rgba) * width for _ in range(height))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


PLACEHOLDER_PNG = _png(2, 2)


def _minimal_swf():
    """A valid 1-frame SWF, 25 bytes.

    The client's remote-asset loader wants a display object, not an image: a real
    PNG at 200 still made it ask again, which is what an unparseable answer looks
    like from the outside. This is the smallest thing that is a SWF.
    """
    bits = "01111" + "0" * 60
    bits += "0" * ((8 - len(bits) % 8) % 8)
    rect = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
    body = (rect + struct.pack("<H", 0x000C) + struct.pack("<H", 1)
            + struct.pack("<H", 0x0001) + struct.pack("<H", 0x0000))
    return b"FWS" + bytes([6]) + struct.pack("<I", 8 + len(body)) + body


PLACEHOLDER_SWF = _minimal_swf()
SILENT_WAV = (b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 8000, 1, 8)
              + b"data" + struct.pack("<I", 0))

# What to answer for an asset we do not have. A 404 makes the client ask again
# immediately and forever, so the default is a real, decodable placeholder:
# 200 with a transparent PNG for anything that looks like art, the silent WAV
# for anything that looks like sound. ASSET_FALLBACK can be 404 to go back.
IMAGE_HINTS = ("icon", "sd", "hd", "portrait", "background", "texture", "atlas",
               "button", "panel", "logo", "flag", "banner", "image", "pic")
SOUND_HINTS = ("sound", "sfx", "music", "voice", "audio", "click", "loop", "ambient")

# text (default) serves the language document the way the client's own i18n
# bootstrap reads it; base64 is kept only to reproduce the old behaviour.
LANG_FORMAT = (os.environ.get("WOM_LANG_FORMAT") or "text").lower()

RECENT = collections.deque(maxlen=60)
# the instrumented client posts one beacon per step of its status handling here
CLIENT_STEPS = collections.deque(maxlen=120)


def _redact(path):
    """Never keep a credential that arrived in the query string.

    The admin key can be sent as a header (preferred) or as a key field for
    convenience; if it does arrive in the URL it must not reach the log file or
    the recent-request list that /diag shows.
    """
    if not path:
        return path
    return re.sub(r"(?i)(key=)[^&]*", r"\1***", path)
_LANG_CACHE = {}

DROPPED = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, socket.timeout)


# --------------------------------------------------------------------------- lang

def lang_text(lang="en"):
    """The client's own language document, as the JSON text the client parses.

    `data/lang-*.bin` came out of the SWF's DefineBinaryData tags with two extra
    leading 0x00 bytes; the client's copy starts at '{' (266,763 bytes for en).
    The client decodes this with its own strict JSON tokenizer, so the leading
    NULs make the whole document unparsable. Cut them and check the result here,
    at startup, instead of on the phone.
    """
    key = "ar" if str(lang or "").lower().startswith("ar") else "en"
    if key in _LANG_CACHE:
        return _LANG_CACHE[key]
    path = os.path.join(DATA_DIR, "lang-%s.bin" % key)
    with open(path, "rb") as fh:
        raw = fh.read()
    cut = raw.find(b"{")
    if cut > 0:
        log.info("language file %s: dropped %d leading byte(s) before the JSON",
                 os.path.basename(path), cut)
        raw = raw[cut:]
    text = raw.decode("utf-8")
    try:
        json.loads(text)
    except ValueError as exc:
        raise RuntimeError("language file %s is not valid JSON: %s"
                           % (os.path.basename(path), exc))
    _LANG_CACHE[key] = text
    return text


def lang_size(lang="en"):
    try:
        return len(lang_text(lang).encode("utf-8"))
    except Exception as exc:                                  # pragma: no cover
        return "error: %s" % exc


# ----------------------------------------------------------------------- handler

def make_handler(public_host, tcp_port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "wom/1.1"
        sys_version = ""
        timeout = 30

        # -- plumbing -------------------------------------------------------

        def log_message(self, fmt, *args):
            # every request gets one structured line from _finish(); the stdlib
            # line is only useful when debugging the handler itself.
            log.debug("%s %s", self.client_ip(), fmt % args)

        def client_ip(self):
            try:
                return self.client_address[0]
            except Exception:
                return "-"

        def _admin_ok(self, form=None):
            """Is this caller allowed to use the privileged routes?

            With WOM_ADMIN_KEY set the key is required, from the X-Admin-Key
            header or a key field. Without it, only a genuine loopback caller is
            allowed, and only when no forwarding header says the request came
            through a proxy: through a proxy the peer address is the proxy's, so
            a loopback peer with X-Forwarded-For is really a remote caller.
            """
            key = (os.environ.get("WOM_ADMIN_KEY") or "").strip()
            if key:
                given = ""
                try:
                    given = (self.headers.get("X-Admin-Key") or "").strip()
                except Exception:
                    given = ""
                if not given:
                    given = str((form or {}).get("key") or "").strip()
                if not given and "?" in (self.path or ""):
                    given = str((parse_qs(self.path.split("?", 1)[1]).get("key") or [""])[0]).strip()
                return bool(given) and hmac.compare_digest(given, key)
            forwarded = ""
            try:
                forwarded = " ".join(
                    (self.headers.get(h) or "") for h in
                    ("X-Forwarded-For", "X-Real-IP", "Forwarded", "CF-Connecting-IP"))
            except Exception:
                forwarded = ""
            return self.client_ip() in ("127.0.0.1", "::1") and not forwarded.strip()

        def _advertise(self):
            """Host and port the phone should use for the game socket.

            WOM_PUBLIC_HOST wins when it is a real address; otherwise fall back to
            the Host header of the request that just arrived, so an unset variable
            can no longer advertise 0.0.0.0 to the client.
            """
            configured = (public_host or "").strip()
            if configured and configured not in ("0.0.0.0", "::", "[::]", "localhost"):
                return configured, int(tcp_port)
            host_header = self.headers.get("Host") if self.headers else None
            if host_header:
                name, _, port = host_header.partition(":")
                if name:
                    return name, int(tcp_port)
            return configured or "127.0.0.1", int(tcp_port)

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            return len(body)

        def _json(self, obj, code=200):
            return self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

        def handle_one_request(self):
            try:
                BaseHTTPRequestHandler.handle_one_request(self)
            except (DROPPED + (OSError,)) as exc:
                # the phone's app closing the keep-alive socket is normal, and
                # must never show up as a traceback in the console
                self.close_connection = True
                log.info("client %s closed the connection (%s)",
                         self.client_ip(), type(exc).__name__)

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def _handle(self, method):
            started = time.time()
            self._status = 0
            self._size = 0
            self._note = ""
            path = urlparse(self.path).path
            try:
                form = {}
                if method == "POST":
                    try:
                        length = int(self.headers.get("Content-Length") or 0)
                    except ValueError:
                        length = 0
                    raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
                    form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                # query parameters count too, so an admin can use a plain browser
                # URL for /admin/gold and /admin/gift; a body value still wins
                if "?" in (self.path or ""):
                    for k, v in parse_qs(self.path.split("?", 1)[1], keep_blank_values=True).items():
                        form.setdefault(k, v[0])
                self._route(method, path, form)
            except (DROPPED + (OSError,)):
                self.close_connection = True
                self._note = (self._note + " | client aborted the request").strip(" |")
            except Exception:
                log.exception("unhandled error on %s %s", method, path)
                try:
                    self._json({"ok": False, "error": "server error"}, 500)
                except Exception:
                    self.close_connection = True
            finally:
                self._finish(method, path, started)

        def _finish(self, method, path, started):
            ms = (time.time() - started) * 1000.0
            ua = "-"
            try:
                ua = (self.headers.get("User-Agent") or "-")[:70]
            except Exception:
                pass
            shown_path = _redact(self.path)
            line = "%s %s -> %s, %s bytes, %.0f ms, %s" % (
                method, shown_path, self._status or "?", self._size, ms, self.client_ip())
            if self._note:
                line += ", " + self._note
            log.info("%s ua=%s", line, ua)
            RECENT.append({
                "at": int(time.time()), "method": method, "path": shown_path,
                "status": self._status, "bytes": self._size, "ip": self.client_ip(),
                "note": self._note, "ua": ua,
            })

        # -- routing --------------------------------------------------------

        def _route(self, method, path, form):
            # a patched client can hand us "//ab/mobile/..." (its base URL keeps
            # the original byte length); treat it as the same path
            while "//" in path:
                path = path.replace("//", "/")
            if path == "/health":
                self._status = 200
                self._size = self._json({"ok": True, "time": int(time.time())})
                return
            if path.startswith("/diag/gold"):
                self._diag_gold()
                return
            if path.startswith("/diag/capacity"):
                self._diag_capacity()
                return
            if path.startswith("/diag/city"):
                self._diag_city()
                return
            if path.startswith("/diag/assets"):
                self._diag_assets()
                return
            if path.startswith("/diag/status"):
                self._diag_status()
                return
            if path.startswith("/admin/status"):
                self._admin_status()
                return
            if path.startswith("/admin/assets"):
                self._admin_assets()
                return
            if path.startswith("/diag"):
                if "ui" in path or "btn=" in (self.path or ""):
                    btn = ""
                    err = ""
                    if "?" in self.path:
                        qs_ui = parse_qs(self.path.split("?", 1)[1])
                        btn = (qs_ui.get("btn") or [""])[0]
                        err = (qs_ui.get("err") or [""])[0]
                    if err:
                        log.info("CLIENT STEP %s FAILED: %s (from %s)", btn or "?", err[:400], self.client_ip())
                        CLIENT_STEPS.append({"at": int(time.time()), "step": btn, "err": err[:400],
                                             "ip": self.client_ip()})
                    else:
                        log.info("UI tap: %s (from %s)", btn or "?", self.client_ip())
                        CLIENT_STEPS.append({"at": int(time.time()), "step": btn, "err": "",
                                             "ip": self.client_ip()})
                    self._note = "UI tap: %s" % (btn or "?")
                    self._status = 200
                    self._size = self._json({"ok": True, "btn": btn})
                    return
                self._diag()
                return
            if path.startswith("/audio/"):
                self._asset(path)
                return
            if path == "/ab/api":
                self._bootstrap(form)
                return
            if path == "/admin/gift":
                self._admin_gift(form)
                return
            if path == "/admin/gold":
                self._admin_gold(form)
                return
            if path.startswith("/admin/repair"):
                self._admin_repair()
                return
            if path.startswith("/admin/capacity"):
                self._admin_capacity()
                return
            if path.startswith("/admin/level"):
                self._admin_level()
                return

            if path == "/account/register":
                self._register(form)
                return
            if path == "/account/login":
                self._login(form)
                return
            if path.startswith("/ab/mobile/"):
                self._mobile(path[len("/ab/mobile/"):], form)
                return
            self._note = "not found"
            self._status = 404
            self._size = self._json({"ok": False, "error": "not found"}, 404)

        def _admin_repair(self):
            """Turn the save repairs on or off at runtime.

            GET /admin/repair?on=0   stop repairing building state
            GET /admin/repair?on=1   repair again
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            if not self._admin_ok():
                self._status = 403
                self._size = self._json({"ok": False, "error": "admin key required"}, 403)
                return
            on = str((qs.get("on") or ["1"])[0]).strip() not in ("0", "false", "off", "no")
            from . import city as cityrules
            state = cityrules.set_repair(on)
            self._status = 200
            self._size = self._json({"ok": True, "build": BUILD, "repair": state})
            self._note = "admin repair on=%s" % state

        def _admin_capacity(self):
            """Change the capacity multiplier without a restart.

            GET /admin/capacity?x=10
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            if not self._admin_ok():
                self._status = 403
                self._size = self._json({"ok": False, "error": "admin key required"}, 403)
                return
            raw = (qs.get("x") or qs.get("multiplier") or [""])[0]
            from . import eventitems
            try:
                value = float(raw)
            except (TypeError, ValueError):
                self._status = 400
                self._size = self._json({"ok": False, "build": BUILD,
                                         "error": "x must be a number",
                                         "current": eventitems.capacity_multiplier()}, 400)
                return
            applied = eventitems.set_capacity_multiplier(value)
            log.info("admin: capacity multiplier set to x%s", applied)
            self._status = 200
            self._size = self._json({"ok": True, "build": BUILD,
                                     "capacity_multiplier": applied,
                                     "note": "applies on the next tick for every player"})
            self._note = "admin capacity x=%s" % applied

        def _admin_level(self):
            """Put a player at a given level, the way the client measures it.

            GET /admin/level?player=1&level=9
            The client derives the level from experiencePoints with
            ExperienceUtil.calculateLevelOfExperience: 0/900/3500/5000 for
            levels 1-4, then 7500 * 1.4^(level-5). Attack targets are gated on
            that number, so this is the switch that opens them.
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            if not self._admin_ok():
                self._status = 403
                self._size = self._json({"ok": False, "error": "admin key required"}, 403)
                return
            try:
                pid = int((qs.get("player") or ["1"])[0])
                level = int((qs.get("level") or ["9"])[0])
            except (TypeError, ValueError):
                self._status = 400
                self._size = self._json({"ok": False, "error": "player and level must be numbers"}, 400)
                return
            level = max(1, min(60, level))
            experience = int(_experience_for_level(level))
            try:
                db.get_or_create_player(pid)
                city = db.load_city(pid)
                city["experience"] = experience
                db.save_city(pid, city)
            except Exception as exc:
                self._status = 500
                self._size = self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
                return
            # an online session holds its own copy of the city and would write
            # the old experience back on its next save, so the change goes into
            # that copy too and the client is told the new number at once
            pushed = False
            try:
                from .tcp import ONLINE
                sess = ONLINE.get(pid)
                if sess is not None and getattr(sess, "city", None) is not None:
                    sess.city["experience"] = experience
                    sess.send("experiencePointsChangedEventNotification", 1,
                              {"experiencePoints": experience})
                    pushed = True
            except Exception:
                log.exception("could not push the new experience to player %s", pid)
            log.info("admin: player %s set to level %s (%s experience)%s",
                     pid, level, experience, " (pushed live)" if pushed else "")
            self._status = 200
            self._size = self._json({"ok": True, "player": pid, "level": level,
                                     "experience": experience, "pushed": pushed,
                                     "note": "the client reads the level from experiencePoints; "
                                             "if pushed is false, reload the game"})
            self._note = "admin level player=%s level=%s" % (pid, level)

        def _diag_gold(self):
            """Everything about one player's gold, so nobody has to paste a city row.

            /diag/gold?player=1
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            try:
                pid = int((qs.get("player") or ["1"])[0])
            except (TypeError, ValueError):
                pid = 1
            try:
                known = [int(p) for p in db.all_player_ids()]
            except Exception:
                known = []
            if pid not in known:
                # a city row cannot exist without its player, and a made-up id
                # would only fail the foreign key. The id list is only for the
                # operator: this route is open, so it must not enumerate players.
                self._status = 200
                body = {"ok": False, "player": pid, "error": "no such player", "build": BUILD}
                if self._admin_ok():
                    body["players"] = known[:50]
                self._size = self._json(body)
                self._note = "diag gold player=%s missing" % pid
                return
            try:
                city = db.load_city(pid)
            except Exception as exc:
                self._status = 500
                self._size = self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
                return
            now = int(time.time() * 1000)
            prod = int(city.get("prod_ms") or now)
            level = 1
            for b in city.get("buildings", []):
                if int(b.get("y", 0)) == 10:
                    level = int(b.get("l", 1))
                    break
            try:
                from . import domain
                amount, period_hours, capacity = domain.gold_center(level)
            except Exception:
                amount, period_hours, capacity = 1, 3, 4
            self._status = 200
            self._size = self._json({
                "ok": True,
                "build": BUILD,
                "player": pid,
                "gold": int(city.get("gold", 0) or 0),
                "gold_stock": float(city.get("gold_stock", 0) or 0),
                "gold_frac_center": round(float(city.get("gold_frac_center", 0) or 0), 4),
                "gold_ms": city.get("gold_ms"),
                "gold_ms_set": city.get("gold_ms") is not None,
                "center_level": level,
                "pieces_per_period": amount,
                "period_hours": period_hours,
                "capacity": capacity,
                "prod_age_seconds": max(0, (now - prod) // 1000),
                # the exact number the client is handed in cityStatus, and what
                # it makes of it: unharvested > 0 means a tap collects instead of
                # opening the City Center panel
                "gold_capacity_remaining_time": render.gold_remaining_ms(city),
                "client_full_cycle_ms": int(period_hours * capacity * 3600000),
                "client_unharvested": _client_unharvested(render.gold_remaining_ms(city),
                                                          period_hours, capacity),
                "tap_would_collect": _client_unharvested(render.gold_remaining_ms(city),
                                                         period_hours, capacity) > 0,
                "players_table_gold": db.mirror_gold(pid),
                "note": ("gold_ms is null until a tick of this build has run: log in once, "
                         "then reload this page"),
            })
            self._note = "diag gold player=%s" % pid

        @staticmethod
        def _city_verdict(unfinished, buildings):
            broken = [b for b in unfinished if not b.get("has_job")]
            damaged = [b for b in buildings if not b.get("healthy")]
            zero = [b for b in buildings if not b.get("level_ok", True)]
            if zero:
                return ("buildings at level 0: the client indexes its per-level "
                        "tables with level-1 and throws, which freezes its frame loop")
            if broken:
                return ("unfinished buildings with no job: the client opens the "
                        "ask-friends window on them")
            if damaged:
                return ("these buildings are not at full health for their level: "
                        "the client draws them damaged and asks friends for parts")
            return "every building is finished and healthy: the client shows normal windows"

        def _diag_capacity(self):
            """Where a player's resource capacity comes from, and what it blocks.

            /diag/capacity?player=1
            Capacity is a total split four ways: each resource is capped at a
            quarter of it, which is the number that actually decides whether an
            upgrade is affordable.
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            try:
                pid = int((qs.get("player") or ["1"])[0])
            except (TypeError, ValueError):
                pid = 1
            try:
                known = [int(p) for p in db.all_player_ids()]
            except Exception:
                known = []
            if pid not in known:
                self._status = 200
                body = {"ok": False, "player": pid, "error": "no such player", "build": BUILD}
                if self._admin_ok():
                    body["players"] = known[:50]
                self._size = self._json(body)
                return
            try:
                city = db.load_city(pid)
            except Exception as exc:
                self._status = 500
                self._size = self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
                return
            from . import domain, eventitems
            bare = eventitems.bare_capacity(city)
            total = int(city.get("total_resource_capacity", 10000) or 10000)
            boosts = int(city.get("stockpile_boost_count", 0) or 0)
            piles = []
            for b in city.get("buildings") or []:
                if int(b.get("y", 0)) == 15:
                    level = int(b.get("l", 1) or 1)
                    per = (domain.building(15) or {}).get("storage_capacities_per_level") or []
                    piles.append({"instance": int(b.get("i", -1)), "level": level,
                                  "adds": int(per[level - 1]) if len(per) >= level else 0})
            next_pile = None
            for p in piles:
                cost = domain.cost_for(15, p["level"] + 1)
                if next_pile is None:
                    next_pile = {"instance": p["instance"], "to_level": p["level"] + 1,
                                 "lumber": cost["1"], "stone": cost["2"]}
            center = None
            for b in city.get("buildings") or []:
                if int(b.get("y", 0)) == 10:
                    cost = domain.cost_for(10, int(b.get("l", 1)) + 1)
                    center = {"level": int(b.get("l", 1)),
                              "next_level": int(b.get("l", 1)) + 1,
                              "lumber": cost["1"], "stone": cost["2"],
                              "capacity_needed_for_it": max(cost["1"], cost["2"]) * 4}
            self._status = 200
            self._size = self._json({
                "ok": True, "build": BUILD, "player": pid,
                "capacity_bare": bare,
                "capacity_multiplier": eventitems.capacity_multiplier(),
                "capacity_total": total,
                "per_resource_cap": total >> 2,
                "store_boosts": boosts,
                "stock_piles": piles,
                "next_stock_pile_upgrade": next_pile,
                "city_center": center,
                "note": ("capacity_total is what the client holds in all four resources "
                         "together; per_resource_cap is the quarter a single resource can "
                         "reach, which is the number an upgrade cost has to fit under"),
            })
            self._note = "diag capacity player=%s total=%s" % (pid, total)

        def _diag_city(self):
            """Which buildings the client will draw as construction sites.

            /diag/city?player=1
            A building with c=false and no construction job is a dead end in the
            client: it opens the "ask friends for help" window and nothing else.
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            try:
                pid = int((qs.get("player") or ["1"])[0])
            except (TypeError, ValueError):
                pid = 1
            try:
                known = [int(p) for p in db.all_player_ids()]
            except Exception:
                known = []
            if pid not in known:
                self._status = 200
                body = {"ok": False, "player": pid, "error": "no such player", "build": BUILD}
                if self._admin_ok():
                    body["players"] = known[:50]
                self._size = self._json(body)
                return
            try:
                city = db.load_city(pid)
            except Exception as exc:
                self._status = 500
                self._size = self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
                return
            jobs = [{"instanceId": int(j.get("instanceId", -1)),
                     "targetLevel": int(j.get("targetLevel", 1))}
                    for j in (city.get("construction_jobs") or [])]
            from . import domain
            buildings = []
            for b in (city.get("buildings") or []):
                btype = int(b.get("y", 0))
                level = int(b.get("l", 1))
                hp = int(round(float(b.get("h", 0) or 0)))
                try:
                    expected = int(domain.health_for(btype, level))
                except Exception:
                    expected = None
                # the client's isHealthy() is an exact comparison against its
                # own health table: anything else is drawn as a damaged
                # building, and a damaged building's tap asks friends for parts
                has_job = int(b.get("i", -1)) in {j["instanceId"] for j in jobs}
                buildings.append({"instance": int(b.get("i", -1)), "type": btype,
                                  "level": level, "finished": bool(b.get("c")),
                                  "health": hp, "expected_health": expected,
                                  "healthy": (expected is None or hp == expected),
                                  "level_ok": level >= 1,
                                  "has_job": has_job,
                                  # c:false with no job is what makes the client
                                  # walk a type's part tables and throw #1010
                                  "throws_incomplete_walk": (not bool(b.get("c")))
                                                             and not has_job,
                                  "staffs_in_save": "s" in b,
                                  # False means this type has no part table, so
                                  # the client must never see it as incomplete
                                  "can_be_incomplete": domain.carries_incomplete(btype)})
            unfinished = [b for b in buildings if not b["finished"]]
            zero_level = [b for b in buildings if not b["level_ok"]]
            self._status = 200
            self._size = self._json({
                "ok": True,
                "build": BUILD,
                "player": pid,
                "buildings_total": len(buildings),
                "unfinished": unfinished,
                "damaged": [b for b in buildings if not b["healthy"]],
                "zero_level": zero_level,
                "construction_jobs": jobs,
                "verdict": self._city_verdict(unfinished, buildings),
                "buildings": buildings,
            })
            self._note = "diag city player=%s unfinished=%d" % (pid, len(unfinished))

        def _diag_assets(self):
            """What the client has been asking for under /audio/, and the switch.

            /diag/assets
            A path with a count in the hundreds is the client retrying an asset
            we do not have; that loop is what stalls its city load.
            """
            top = ASSET_HITS.most_common(12)
            self._status = 200
            self._size = self._json({
                "ok": True,
                "build": BUILD,
                "client_steps": list(CLIENT_STEPS)[-40:],
                "remote_assets_advertised": REMOTE_ASSETS,
                "audio_mode": AUDIO_MODE,
                "asset_fallback": ASSET_FALLBACK,
                "total_asset_requests": sum(ASSET_HITS.values()),
                "paths": [{"path": k, "count": v} for k, v in top],                "note": ("with remote_assets_advertised false the client uses the art "
                         "inside the APK and never asks us for any of this"),
            })
            self._note = "diag assets"

        def _diag_status(self):
            """Exactly the statusNotification payload for one player.

            /diag/status?player=1 - paste-friendly JSON, so the payload that the
            client parses can be read without a phone in hand.
            """
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            try:
                pid = int((qs.get("player") or ["1"])[0])
            except (TypeError, ValueError):
                pid = 1
            try:
                known = [int(p) for p in db.all_player_ids()]
            except Exception:
                known = []
            if pid not in known:
                self._status = 200
                body = {"ok": False, "player": pid, "error": "no such player", "build": BUILD}
                if self._admin_ok():
                    body["players"] = known[:50]
                self._size = self._json(body)
                return
            try:
                city = db.load_city(pid)
                player = db.get_player(pid) if hasattr(db, "get_player") else {"id": pid}
            except Exception as exc:
                self._status = 500
                self._size = self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
                return
            payload = render.status(player or {"id": pid}, city)
            self._status = 200
            self._size = self._json({"ok": True, "build": BUILD, "player": pid,
                                     "variant": render.variant_of(pid),
                                     "bytes": len(json.dumps(payload)),
                                     "payload": payload})
            self._note = "diag status player=%s" % pid

        def _admin_status(self):
            """Pick a reduced status payload for one player, to bisect a stuck client.

            /admin/status?player=1&variant=minimal   (variants: %s)
            /admin/status?player=1&variant=full      (back to normal)
            """ % ", ".join(render.VARIANTS)
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            if not self._admin_ok():
                self._status = 403
                self._size = self._json({"ok": False, "error": "admin key required"}, 403)
                return
            try:
                pid = int((qs.get("player") or ["1"])[0])
            except (TypeError, ValueError):
                pid = 1
            name = (qs.get("variant") or [""])[0]
            try:
                applied = render.set_variant(pid, name)
            except ValueError as exc:
                self._status = 400
                self._size = self._json({"ok": False, "error": str(exc),
                                         "variants": list(render.VARIANTS)}, 400)
                return
            log.info("status variant for player %s set to %s", pid, applied)
            self._status = 200
            self._size = self._json({"ok": True, "player": pid, "variant": applied,
                                     "note": "reload the game; the next status uses this"})
            self._note = "admin status player=%s variant=%s" % (pid, applied)

        def _diag(self):
            host, port = self._advertise()
            try:
                dbinfo = db.status()
            except Exception as exc:
                dbinfo = {"error": "%s: %s" % (type(exc).__name__, exc)}
            self._status = 200
            self._size = self._json({
                "server": "wom 1.1",
            "build": BUILD,
                "http_port": self.server.server_address[1],
                "tcp_port": int(tcp_port),
                "public_host": host,
                "public_host_source": ("WOM_PUBLIC_HOST" if (public_host or "").strip()
                                       not in ("", "0.0.0.0", "::", "[::]", "localhost")
                                       else "request Host header"),
                "lang_format": LANG_FORMAT,
                "lang_en_bytes": lang_size("en"),
                "lang_ar_bytes": lang_size("ar"),
                "db": dbinfo,
                # request paths and client IPs are for the operator only; the
                # build and port fields above are what the player's phone needs
                "recent_requests": list(RECENT)[-20:] if self._admin_ok() else [],
            })

        def _bootstrap(self, form):
            action = form.get("action", "")
            self._note = "action=%s" % (action or "-")
            if os.environ.get("WOM_INSECURE") != "1":
                # the old web login hands out any account to anyone
                self._status = 403
                self._size = self._json({"ok": False, "error": "disabled"}, 403)
                return
            if action == "getMobileUsers":
                self._status = 200
                self._size = self._json(db.all_player_ids())
                return
            if action == "getMobileUser":
                pid = form.get("pid") or form.get("id") or "1"
                try:
                    gameid = int(pid)
                except ValueError:
                    self._status = 400
                    self._size = self._json({"ok": False, "error": "bad pid"}, 400)
                    return
                player = db.get_or_create_player(gameid)
                host, port = self._advertise()
                self._status = 200
                self._size = self._json({
                    "ip": host,
                    "port": str(port),
                    "gameid": gameid,
                    "name": player.get("name"),
                    "disabletutorials": True,
                    "oparams": self._oparams(host),
                })
                return
            self._status = 400
            self._size = self._json({"ok": False, "error": "unknown action %r" % action}, 400)

        def _oparams(self, host):
            """The client-side options blob. raup is the remote asset prefix."""
            global REMOTE_ASSETS
            opts = {}
            if REMOTE_ASSETS:
                opts["raup"] = self._asset_prefix(host)
            self._note = "oparams: raup %s" % ("on" if REMOTE_ASSETS else "off")
            return base64.b64encode(json.dumps(opts).encode()).decode()

        def _admin_assets(self):
            """Turn the remote-asset prefix on or off.

            /admin/assets?off=1  - client uses the assets inside the APK
            /admin/assets?off=0  - client asks the server (which has none)
            """
            global REMOTE_ASSETS
            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            if not self._admin_ok():
                self._status = 403
                self._size = self._json({"ok": False, "error": "admin key required"}, 403)
                return
            off = (qs.get("off") or [""])[0].strip().lower()
            if off in ("1", "yes", "true", "on"):
                REMOTE_ASSETS = False
            elif off in ("0", "no", "false", "off"):
                REMOTE_ASSETS = True
            settings = _load_settings()
            settings["remote_assets"] = bool(REMOTE_ASSETS)
            mode = (qs.get("mode") or [""])[0].strip().lower()
            global ASSET_FALLBACK
            if mode in ("swf", "png", "wav", "404"):
                ASSET_FALLBACK = mode
                settings["asset_fallback"] = mode
            saved = _save_settings(settings)
            log.info("remote assets %s (saved: %s)", "on" if REMOTE_ASSETS else "off", saved)
            self._status = 200
            self._size = self._json({"ok": True, "remote_assets": REMOTE_ASSETS,
                                     "asset_fallback": ASSET_FALLBACK,
                                     "saved": saved,
                                     "note": ("reload the game so it asks for the bootstrap "
                                              "again; this setting survives a restart")})
            self._note = "admin assets off=%s" % off

        def _asset_prefix(self, host):
            # the port the phone actually reached us on, not the internal one: the
            # internal port is not exposed, so anything pointing at it just hangs
            port = None
            host_header = self.headers.get("Host") if self.headers else None
            if host_header and ":" in host_header:
                try:
                    port = int(host_header.rsplit(":", 1)[1])
                except (TypeError, ValueError):
                    port = None
            if not port:
                port = int(tcp_port)
            return "http://%s:%s/audio/" % (host, port)

        def _mobile(self, action, form):
            """The /ab/mobile/* calls. Envelope is {"success":true,"data":{...}}."""
            self._note = "mobile:%s" % action

            if action == "handshake":
                body = form.get("body", "")
                sig = form.get("sig", "")
                if body:
                    want = hmac.new(HANDSHAKE_KEY, body.encode(), hashlib.sha256).hexdigest()
                    if sig and sig.lower() != want.lower():
                        log.warning("handshake signature mismatch (client %s)", self.client_ip())
                try:
                    info = json.loads(body) if body else {}
                except ValueError:
                    info = {}
                if not isinstance(info, dict):
                    info = {}
                device = (info.get("and_id") or info.get("ios_udid")
                          or info.get("mobile_udid") or "")
                fbid = info.get("fbid")
                fb_token = info.get("fb_token")
                player = None
                device_account = db.take_device_login(device)
                if device_account is None:
                    device_account = db.take_device_login("ip:" + self.client_ip())
                if device_account is not None:
                    player = db.get_or_create_player(device_account)
                    log.info("handshake on a device that just signed in: player %s", device_account)
                if fbid:
                    player = db.player_for_facebook(fbid)
                    log.info("handshake with a Facebook id (%s): %s", str(fbid)[:24],
                             "bound to player %s" % player["id"] if player else "not bound")
                    if fb_token:
                        self._note = "mobile:handshake fbid=%s (token seen)" % str(fbid)[:20]
                token = db.create_token(device, player["id"] if player else None)
                self._note = self._note or ("mobile:handshake device=%s" % (str(device)[:24] or "-"))
                self._status = 200
                self._size = self._json({"success": True, "data": {
                    "token": token,
                    "expires": int(time.time()) + 2592000,
                    "mobile_udid": device,
                    "and_id": info.get("and_id"),
                    "platform": info.get("platform"),
                }})
                return

            if action == "authenticate":
                token = form.get("token", "")
                player = db.token_player(token) if token else None
                if player is None:
                    self._note = "mobile:authenticate bad token"
                    self._status = 200
                    self._size = self._json({"success": False,
                                             "data": {"errorCode": 4, "error": "bad token"}})
                    return
                host, port = self._advertise()
                self._note = "mobile:authenticate player=%s host=%s" % (player["id"], host)
                self._status = 200
                self._size = self._json({"success": True, "data": {
                    # ip/port are what the client reads (documentConfiguration.init()
                    # maps ip -> serverUrl, port -> serverPort); the *Url keys are
                    # harmless duplicates for older builds.
                    "ip": host,
                    "port": str(port),
                    "serverUrl": host,
                    "serverPort": str(port),
                    "chatServerUrl": host,
                    "chatServerPort": port,
                    "gameid": player["id"],
                    "user": player["id"],
                    "name": player.get("name"),
                    "sig": db.new_session(player["id"]),
                    "timestamp": int(time.time()),
                    "fbid": "",
                    "kid": "1",
                    "cid": "1",
                    "disabletutorials": True,
                    "token": token,
                    "oparams": self._oparams(host),
                }})
                return

            if action == "language/get":
                try:
                    text = lang_text(form.get("id") or "en")
                except Exception as exc:
                    log.error("language document unavailable: %s", exc)
                    self._status = 200
                    self._size = self._json({"success": False, "data": {"errorCode": 0}})
                    return
                if LANG_FORMAT == "base64":
                    payload = base64.b64encode(text.encode("utf-8")).decode()
                else:
                    payload = text
                self._note = "mobile:language id=%s bytes=%d as=%s" % (
                    form.get("id") or "en", len(payload), LANG_FORMAT)
                self._status = 200
                self._size = self._json({"success": True, "data": payload})
                return

            if action == "language/set":
                self._status = 200
                self._size = self._json({"success": True, "data": {}})
                return

            if action == "announcement/all":
                self._status = 200
                self._size = self._json({"success": True, "data": []})
                return

            if action == "inbox/count":
                self._status = 200
                self._size = self._json({"success": True, "data": {"count": 0}})
                return

            if action in ("inbox/retrieve", "inbox/getBlockedFriends"):
                self._status = 200
                self._size = self._json({"success": True, "data": []})
                return

            if action == "external/getUrls":
                self._status = 200
                self._size = self._json({"success": True, "data": {}})
                return

            # anything else the client may ask for: acknowledge, empty data
            self._note = "mobile:%s (acknowledged)" % action
            self._status = 200
            self._size = self._json({"success": True, "data": {}})

        def _admin_gift(self, form):
            """Give a player gold from another player.

            The client has no send-gift request, so gifts are started here: the
            recipient gets the gold at once and, if they are online, the thanks
            popup straight away. Guarded by WOM_ADMIN_KEY when it is set.
            """
            if not self._admin_ok(form):
                self._status = 403
                self._size = self._json({"ok": False,
                                         "error": "admin key required: set WOM_ADMIN_KEY and send "
                                                  "it in the X-Admin-Key header"})
                return
            try:
                to_player = int(form.get("to", 0))
                from_player = int(form.get("from", 0) or 0)
                amount = int(form.get("amount", 0))
            except (TypeError, ValueError):
                self._status = 400
                self._size = self._json({"ok": False, "error": "to, from and amount must be numbers"})
                return
            try:
                db.add_gold_gift(from_player, to_player, amount)
            except ValueError as exc:
                self._status = 400
                self._size = self._json({"ok": False, "error": str(exc)})
                return
            other = ONLINE.get(int(to_player))
            gold_now = int(db.load_city(int(to_player)).get("gold", 0) or 0)
            if other is not None:
                # the credit went into the database; the live session holds the
                # older copy of the city and would write it back, so hand it the
                # fresh one before telling it the new total
                fresh = db.refresh_online_city(int(to_player))
                if fresh is not None:
                    other = fresh
                    gold_now = int(fresh.city.get("gold", 0) or 0)
                sender = db.get_or_create_player(from_player) if from_player else {"name": ""}
                try:
                    other.send("goldGiftReceivedEventNotification", 1, {
                        "gift": {"sender": {"gid": int(from_player), "pid": int(from_player),
                                            "a": render.avatar(sender.get("name"))},
                                 "amount": int(amount)}})
                    other.send("goldAmountChangedEventNotification", 1,
                               {"numberOfGolds": gold_now})
                except Exception:
                    log.exception("gift push to player %s failed", to_player)
            log.info("gold gift %s -> %s: %s (now %s, %s)",
                     from_player, to_player, amount, gold_now,
                     "live session" if other is not None else "offline")
            self._note = "admin gift %s -> %s (%s gold)" % (from_player, to_player, amount)
            self._status = 200
            self._size = self._json({"ok": True, "to": to_player, "amount": amount})

        def _admin_gold(self, form):
            """Set or add gold the way the game will actually see it.

            POST /admin/gold  player=1&amount=500      (add)
            POST /admin/gold  player=1&set=10000       (set exactly)
            Guarded like /admin/gift. The city document is the source of truth;
            players.gold is only a mirror, so editing that column does nothing.
            """
            if not self._admin_ok(form):
                self._status = 403
                self._size = self._json({"ok": False,
                                         "error": "admin key required: set WOM_ADMIN_KEY and send "
                                                  "it in the X-Admin-Key header"})
                return
            try:
                player = int(form.get("player") or form.get("to") or 0)
            except (TypeError, ValueError):
                player = 0
            if player <= 0:
                self._status = 400
                self._size = self._json({"ok": False, "error": "player is required"})
                return
            set_raw = form.get("set")
            amount_raw = form.get("amount")
            # an admin may name a player id before that player has ever logged
            # in; creating the row here is what keeps the write from failing the
            # city's foreign key
            try:
                db.get_or_create_player(player)
            except Exception as exc:
                self._status = 400
                self._size = self._json({"ok": False, "error": str(exc)})
                return
            try:
                if set_raw not in (None, ""):
                    new = db.set_gold(player, value=int(set_raw))
                    how = "set %s" % set_raw
                else:
                    new = db.set_gold(player, delta=int(amount_raw or 0))
                    how = "add %s" % amount_raw
            except (TypeError, ValueError) as exc:
                self._status = 400
                self._size = self._json({"ok": False, "error": str(exc)})
                return
            sess = db.refresh_online_city(player)
            if sess is not None:
                try:
                    sess.send("goldAmountChangedEventNotification", 1, {"numberOfGolds": new})
                except Exception:
                    log.exception("gold push to player %s failed", player)
            log.info("admin gold player=%s %s -> %s (%s)",
                     player, how, new, "live session" if sess is not None else "offline")
            self._note = "admin gold %s -> %s" % (player, new)
            self._status = 200
            self._size = self._json({"ok": True, "player": player, "gold": new,
                                     "live": sess is not None})

        def _login(self, form):
            """Email + password -> the player id the client then logs in with."""
            self._note = "login"
            gameid = db.check_password(form.get("email", ""), form.get("password", ""))
            self._status = 200
            if gameid:
                # A token bound to that player is what lets the client's normal
                # authenticate step land in this account's city instead of a new guest.
                token = db.create_token(form.get("device", ""), int(gameid))
                db.bind_device_login(form.get("device", ""), int(gameid))
                # A build that does not send a device id still has to reach its
                # account, so remember it for the address that just signed in.
                # Only then: with a device id the binding is exact and this
                # weaker one is skipped.
                if not form.get("device"):
                    db.bind_device_login("ip:" + self.client_ip(), int(gameid))
                self._note = "login ok player=%s" % gameid
                self._size = self._json({"data": {"ok": True, "gameid": gameid,
                                                  "token": token,
                                                  "expires": int(time.time()) + 2592000}})
            else:
                self._note = "login refused"
                self._size = self._json({"data": {"ok": False,
                                                  "error": "Wrong email or password"}})

        def _register(self, form):
            self._note = "register"
            result = db.register(form.get("email", ""), form.get("password", ""), form.get("name"))
            if result.get("ok"):
                result["token"] = db.create_token(form.get("device", ""), int(result["gameid"]))
                db.bind_device_login(form.get("device", ""), int(result["gameid"]))
                if not form.get("device"):
                    db.bind_device_login("ip:" + self.client_ip(), int(result["gameid"]))
                result["expires"] = int(time.time()) + 2592000
            self._status = 200
            self._size = self._json({"data": result})

        def _asset(self, path):
            # The client asks for "<name>.cache<version>"; the version is a cache
            # buster, so look for the plain name in any audio format we can serve.
            rel = path[len("/audio/"):].replace("..", "").split("?")[0]
            name = re.sub(r"\.cache\d+$", "", rel)
            ASSET_HITS[name] += 1
            hits = ASSET_HITS[name]
            if hits <= 3 or hits % 50 == 0:
                log.info("asset request %s (x%d)", name[:60], hits)
            for candidate in (rel, name, name + ".mp3", name + ".ogg", name + ".wav"):
                full = os.path.join(ASSET_DIR, candidate)
                if os.path.isfile(full):
                    ctype = ("audio/mpeg" if full.endswith(".mp3") else
                             "audio/ogg" if full.endswith(".ogg") else
                             "audio/wav" if full.endswith(".wav") else
                             "application/octet-stream")
                    with open(full, "rb") as fh:
                        self._status = 200
                        self._size = self._send(200, fh.read(), ctype)
                    return
            # The asset is not in the APK or the SWF: it lived on the original
            # game's CDN. A 404 makes the client ask again immediately and
            # forever, which stalls whatever was waiting for it, so the default
            # answer is a real decodable placeholder with a 200.
            lower = name.lower()
            is_sound = (any(h in lower for h in SOUND_HINTS)
                        and not any(h in lower for h in IMAGE_HINTS))
            if ASSET_FALLBACK == "swf" and not is_sound:
                self._status = 200
                self._size = self._send(200, PLACEHOLDER_SWF, "application/x-shockwave-flash")
                self._note = "placeholder swf: %s" % name[:40]
                return
            if ASSET_FALLBACK in ("swf", "png") and is_sound:
                self._status = 200
                self._size = self._send(200, SILENT_WAV, "audio/wav")
                self._note = "placeholder sound: %s" % name[:40]
                return
            if ASSET_FALLBACK == "png":
                if any(h in lower for h in SOUND_HINTS) and not any(h in lower for h in IMAGE_HINTS):
                    self._status = 200
                    self._size = self._send(200, SILENT_WAV, "audio/wav")
                    self._note = "placeholder sound: %s" % name[:40]
                    return
                self._status = 200
                self._size = self._send(200, PLACEHOLDER_PNG, "image/png")
                self._note = "placeholder image: %s" % name[:40]
                return
            self._note = "audio %s: %s" % (AUDIO_MODE, name[:40])
            if AUDIO_MODE == "silent":
                self._status = 200
                self._size = self._send(200, SILENT_WAV, "audio/wav")
                return
            if AUDIO_MODE == "empty":
                self._status = 200
                self._size = self._send(200, b"", "audio/mpeg")
                return
            self._status = 404
            self._size = self._send(404, b"not found", "text/plain")

    return Handler


class QuietServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that treats a client reset as one log line, not a traceback."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        ip = client_address[0] if client_address else "-"
        if isinstance(exc, DROPPED):
            log.info("client %s dropped the connection (%s)", ip, type(exc).__name__)
            return
        log.exception("error handling a request from %s", ip)


def serve(public_host, tcp_port, host="0.0.0.0", port=21871):
    httpd = QuietServer((host, port), make_handler(public_host, tcp_port))
    log.info("http api listening on %s:%s (game socket advertised as %s:%s)",
             host, port, public_host or "(request host)", tcp_port)
    return httpd
