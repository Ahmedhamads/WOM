#!/usr/bin/env python3
"""Stand-in for the game client: speaks the exact wire protocol so the server can
be tested without an Android device."""

import json
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from womserver.cipher import XORCipher
from womserver.framing import FrameDecoder, encode_frame


class FakeClient:
    def __init__(self, host="127.0.0.1", port=21872):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.cipher = XORCipher("if (reg==true)", "// TODO")
        self.decoder = FrameDecoder(self.cipher)

    def send(self, msg_type, content, msg_id=1):
        payload = json.dumps({"t": msg_type, "m": msg_id, "c": content}, separators=(",", ":"))
        self.sock.sendall(encode_frame(self.cipher, payload))

    def recv(self, count=1, timeout=5):
        self.sock.settimeout(timeout)
        out = []
        while len(out) < count:
            data = self.sock.recv(4096)
            if not data:
                break
            out.extend(self.decoder.feed(data))
        return out

    def close(self):
        self.sock.close()


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 21872
    c = FakeClient(host, port)

    c.send("authenticate", {"gameid": 1})
    for raw in c.recv(1):
        print("authResponse  ->", json.dumps(json.loads(raw)["c"], ensure_ascii=False)[:260])

    c.send("userStatus", {})
    for raw in c.recv(1):
        print("userStatus    ->", json.dumps(json.loads(raw)["c"]["status"], ensure_ascii=False)[:260])

    c.send("status", {})
    for raw in c.recv(1):
        msg = json.loads(raw)
        city = msg["c"]["cityStatus"]
        print("city          ->", msg["t"],
              "| buildings:", [(b["y"], b["l"], b["p"]) for b in city["buildings"]],
              "| resources:", city["resourceAmounts"],
              "| level:", city["ownerLevel"])
    c.close()


if __name__ == "__main__":
    main()
