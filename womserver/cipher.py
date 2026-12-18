"""Exact port of the client's peak.network.XORCipher.

The client builds its connections with
    new XORCipher("if (reg==true)", "// TODO")
i.e. encodingKey = "if (reg==true)" (client -> server)
     decodingKey = "// TODO"       (server -> client)

Both directions run the same stateful algorithm: the key byte used is XORed into
the output, and the *next* key slot is then mutated with the ciphertext byte.
Encoding and decoding therefore stay in lockstep, and the server must keep one
cipher state per direction for the whole life of the connection.
"""


class XORCipher:
    def __init__(self, encoding_key: str = "0123456789", decoding_key: str = "0123456789"):
        self._encoding_key = encoding_key
        self._decoding_key = decoding_key
        self.reset()

    def reset(self) -> None:
        self._enc = [ord(c) for c in self._encoding_key]
        self._dec = [ord(c) for c in self._decoding_key]
        self._enc_i = 0
        self._dec_i = 0
        if not self._enc or not self._dec:
            raise ValueError("cipher keys must not be empty")

    # -- encoding (server -> client uses the client's decoding key) ----------
    def encode_byte(self, b: int) -> int:
        out = b ^ self._enc[self._enc_i]
        self._enc_i = (self._enc_i + 1) % len(self._enc)
        self._enc[self._enc_i] ^= out
        return out

    # -- decoding (client -> server uses the client's encoding key) ----------
    def decode_byte(self, b: int) -> int:
        out = b ^ self._dec[self._dec_i]
        self._dec_i = (self._dec_i + 1) % len(self._dec)
        self._dec[self._dec_i] ^= b
        return out

    def encode(self, data: bytes) -> bytes:
        return bytes(self.encode_byte(b) for b in data)

    def decode(self, data: bytes) -> bytes:
        return bytes(self.decode_byte(b) for b in data)


def server_cipher() -> XORCipher:
    """A cipher wired the way the server needs it.

    decode_byte() consumes what the client encoded with "if (reg==true)",
    encode_byte() produces what the client decodes with "// TODO".
    """
    c = XORCipher(encoding_key="// TODO", decoding_key="if (reg==true)")
    return c
