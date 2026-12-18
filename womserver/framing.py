"""Null-terminated UTF-8 JSON frames over the socket.

Client side (NullTerminatedCipheredUtfSocketConnection.write) does exactly this:
    buffer = utf8(json) + b"\\x00"
    send cipher.encodeByte(b) for each byte
and reads until a decoded byte equals 0x00, treating everything before it as one
message. The cipher state carries across frames, so framing and ciphering are
done on the raw stream, not per message.
"""

TERMINATOR = 0x00
KEEPALIVE_OUT = "0"   # client sends this every 15s
KEEPALIVE_IN = "1"    # the client swallows this without dispatching


class FrameDecoder:
    """Feed raw socket bytes in, get decoded JSON strings out."""

    def __init__(self, cipher):
        self._cipher = cipher
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[str]:
        out = []
        for raw in data:
            b = self._cipher.decode_byte(raw)
            if b == TERMINATOR:
                msg = bytes(self._buf).decode("utf-8", "replace")
                self._buf.clear()
                out.append(msg)
            else:
                self._buf.append(b)
        return out


def encode_frame(cipher, text: str) -> bytes:
    return cipher.encode(text.encode("utf-8") + bytes([TERMINATOR]))
