"""Proves the cipher round-trips the way the client needs it to."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from womserver.cipher import XORCipher, server_cipher
from womserver.framing import FrameDecoder, encode_frame


def test_roundtrip_matches_client_behaviour():
    # The client encodes with "if (reg==true)" and decodes with "// TODO".
    client = XORCipher("if (reg==true)", "// TODO")
    server = server_cipher()

    plain = '{"t":"authenticate","m":1,"c":{"a":1}}'
    wire = client.encode(plain.encode() + b"\x00")
    # The server decodes what the client encoded...
    assert server.decode(wire[:-1]) == plain.encode()

    # ...and the client can decode what the server encodes back.
    reply = '{"t":"authResponse","m":1,"c":{}}'
    back = server.encode(reply.encode() + b"\x00")
    assert client.decode(back[:-1]) == reply.encode()


def test_state_carries_across_frames():
    client = XORCipher("if (reg==true)", "// TODO")
    server = server_cipher()
    dec = FrameDecoder(server)

    stream = client.encode(b'{"t":"a"}\x00' + b'{"t":"b"}\x00' + b"1\x00")
    msgs = dec.feed(stream)
    assert msgs == ['{"t":"a"}', '{"t":"b"}', "1"], msgs


def test_frame_helper():
    client = XORCipher("if (reg==true)", "// TODO")
    server = server_cipher()
    wire = encode_frame(server, '{"t":"statusNotification"}')
    dec = FrameDecoder(client)
    assert dec.feed(wire) == ['{"t":"statusNotification"}']


if __name__ == "__main__":
    test_roundtrip_matches_client_behaviour()
    test_state_carries_across_frames()
    test_frame_helper()
    print("cipher/framing tests OK")
