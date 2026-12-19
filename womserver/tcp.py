"""The game server: raw TCP, null-terminated ciphered JSON frames."""

import asyncio
import json
import time
import logging

from . import anticheat, db
from .cipher import server_cipher
from .framing import FrameDecoder, KEEPALIVE_IN, KEEPALIVE_OUT, encode_frame
from .handlers import dispatch, _change_messages, _job_finished_messages
from .world import tick

from .registry import CHAT_ONLINE, ONLINE

# the messages the client sends on its chat socket, after chatAuthenticate
CHAT_TYPES = ("worldChat", "allianceChat", "chatAnomalyDetected")

log = logging.getLogger("wom.tcp")


def merged_gold(local_gold, last_saved_gold, db_gold):
    """Gold the database holds now, plus what this session changed since.

    Gold can be credited from outside a session: a gift, an admin credit, a
    manual edit of the row. The session keeps its own copy of the city and writes
    it back after every request, so without this the credit is silently
    overwritten and the number on the client never moves.
    """
    if last_saved_gold is None:
        return int(local_gold)
    return max(0, int(db_gold) + (int(local_gold) - int(last_saved_gold)))


class Session:
    def __init__(self, writer):
        self.writer = writer
        self.cipher = server_cipher()
        self.decoder = FrameDecoder(self.cipher)
        self.player_id = None
        self.player = None
        self.city = None
        self.pending_attack = None
        # captcha state, driven by womserver/anticheat.py
        self.risk = anticheat.Risk()
        self.captcha = None
        self.captcha_required = False
        self.captcha_failures = 0
        self._rate_start = time.time()
        self._rate_count = 0
        self._pushed = 0
        self.last_status_sig = None
        self.last_counters = {}
        # the gold value this session last wrote, so an outside credit can be
        # told apart from this session's own spending
        self.last_saved_gold = None

    def attach(self, player_id):
        self.player_id = int(player_id)
        self.player = db.get_or_create_player(self.player_id)
        self.city = tick(db.load_city(self.player_id))
        self.last_saved_gold = int(self.city.get("gold", 0) or 0)
        db.touch(self.player_id)
        ONLINE[self.player_id] = self
        log.info("player %s attached (%s)", self.player_id, self.player.get("name"))

    def save(self):
        if self.player_id is not None and self.city is not None:
            merged = self._merge_outside_gold()
            db.save_city(self.player_id, self.city)
            self.last_saved_gold = int(self.city.get("gold", 0) or 0)
            if merged:
                # the client only redraws the gold cell when it is told the new
                # number, so a credit that came from outside has to be announced
                try:
                    for msg_type, payload in _change_messages(self):
                        self.send(msg_type, 1, payload)
                except Exception:
                    # a closed or dead writer must not fail the save itself
                    log.warning("could not push the merged gold to player %s", self.player_id)

    def _merge_outside_gold(self):
        """Adopt gold the database holds that this session did not write.

        Returns True when the value changed, so the caller can tell the client.
        """
        if self.last_saved_gold is None:
            return False
        try:
            db_gold = int(db.load_city(self.player_id).get("gold", 0) or 0)
        except Exception:
            return False
        if db_gold == self.last_saved_gold:
            return False
        local = int(self.city.get("gold", 0) or 0)
        merged = merged_gold(local, self.last_saved_gold, db_gold)
        if merged == local:
            return False
        log.info("gold merge player=%s db=%s local=%s -> %s",
                 self.player_id, db_gold, local, merged)
        self.city["gold"] = merged
        return True

    def send(self, msg_type, msg_id, content):
        payload = json.dumps({"t": msg_type, "m": msg_id, "c": content}, separators=(",", ":"))
        self.writer.write(encode_frame(self.cipher, payload))
        self._note_push(msg_type, len(payload))

    def _note_push(self, msg_type, size):
        """Message-level log line, with the rate, so a flood is visible at once."""
        now = time.time()
        if now - self._rate_start >= 1.0:
            self._rate_start = now
            self._rate_count = 0
        self._rate_count += 1
        self._pushed += 1
        # first 150 lines in full, then one line every 50 so a flood cannot bury
        # the rest of the log
        if self._pushed <= 150 or self._pushed % 50 == 0:
            log.info("PUSH t=%s %dB player=%s (%.0f msg/s, %d total)",
                     msg_type, size, self.player_id, self._rate_count, self._pushed)
        if self._rate_count == 40:
            log.warning("push rate is high for player %s: %d messages this second",
                        self.player_id, self._rate_count)

    def send_keepalive(self):
        self.writer.write(encode_frame(self.cipher, KEEPALIVE_IN))

    def force_close(self):
        """Drop the connection: the client's own popup tells the player to reload."""
        try:
            self.writer.close()
        except Exception:
            pass


class GameServer:
    def __init__(self, host="0.0.0.0", port=21872):
        self.host = host
        self.port = port
        self._server = None

    async def start(self):
        self._server = await asyncio.start_server(self._client, self.host, self.port)
        log.info("game server listening on %s:%s", self.host, self.port)
        return self._server

    async def serve_forever(self):
        await self.start()
        async with self._server:
            await self._server.serve_forever()

    def _tick_idle(self, sess):
        """Advance a city while its player is just sitting in the game.

        The client never asks for status on its own: it sends a keepalive every
        few seconds and redraws only what we push. Without a tick here a
        construction job that runs out while the player watches the window
        stays unfinished until their next action, so the building keeps drawing
        as a construction site.
        """
        if sess.player_id is None or sess.city is None:
            return
        finished = []
        try:
            tick(sess.city, completed=finished)
        except Exception:
            log.exception("idle tick failed for player %s", sess.player_id)
            return
        if not finished:
            return
        try:
            for msg_type, payload in _job_finished_messages(sess, finished):
                sess.send(msg_type, 1, payload)
            for msg_type, payload in _change_messages(sess):
                sess.send(msg_type, 1, payload)
        except Exception:
            log.exception("could not push idle tick result to player %s", sess.player_id)
        sess.save()

    async def _client(self, reader, writer):
        peer = writer.get_extra_info("peername")
        sess = Session(writer)
        log.info("connection from %s", peer)
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                for text in sess.decoder.feed(data):
                    if text == KEEPALIVE_OUT:
                        sess.send_keepalive()
                        self._tick_idle(sess)
                        continue
                    try:
                        msg = json.loads(text)
                    except ValueError:
                        log.warning("bad json from %s: %r", peer, text[:120])
                        continue
                    msg_type = msg.get("t")
                    msg_id = msg.get("m", 1)
                    content = msg.get("c")
                    if msg_type is None:
                        continue
                    if sess.player_id is None and msg_type not in ("authenticate", "chatAuthenticate"):
                        # the chat socket never sends the game's authenticate: it
                        # identifies with chatAuthenticate, and only chat messages
                        # are allowed on it
                        if not (getattr(sess, "chat_player_id", None) and msg_type in CHAT_TYPES):
                            log.warning("unauthenticated %r from %s", msg_type, peer)
                            continue
                    log.info("REQ t=%s %dB player=%s", msg_type, len(text), sess.player_id)
                    try:
                        outs = dispatch(sess, msg_type, content)
                    except Exception:
                        # one bad handler must not drop the player's socket
                        log.exception("handler %r failed for player %s", msg_type, sess.player_id)
                        outs = [("%sResponse" % msg_type, {
                            "resultCode": 1,
                            "resultMessage": "Server error, try again",
                            "_r": 1,
                        })]
                    for out_type, out_content in outs:
                        try:
                            sess.send(out_type, msg_id, out_content)
                        except Exception:
                            # a dead writer is a disconnect, not a crash
                            log.warning("could not send %s to player %s",
                                        out_type, sess.player_id, exc_info=True)
                            raise ConnectionResetError
                    try:
                        sess.save()
                    except Exception:
                        # never drop the socket because a save failed: the client
                        # would only show "server stopped" with no clue
                        log.exception("could not save player %s", sess.player_id)
                await writer.drain()
        except (ConnectionResetError, asyncio.IncompleteReadError):
            pass
        finally:
            if sess.player_id is not None and ONLINE.get(sess.player_id) is sess:
                del ONLINE[sess.player_id]
            chat_pid = getattr(sess, "chat_player_id", None)
            if chat_pid is not None and CHAT_ONLINE.get(chat_pid) is sess:
                del CHAT_ONLINE[chat_pid]
            log.info("connection closed %s", peer)
            try:
                writer.close()
            except Exception:
                pass
