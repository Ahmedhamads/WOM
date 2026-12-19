"""One public port for both the HTTP API and the game socket.

Falix (like most cheap hosts) publishes a single port for a Python app, so the
phone's game socket to a second port never arrives. This front door accepts
every connection on the public port, looks at the first bytes without consuming
them, and hands the socket to the right side:

  * "GET /", "POST /" ...          -> the HTTP API handler, on the same socket
  * "<policy-file-request/>"       -> a socket policy file, then close
  * anything else (the ciphered
    JSON game protocol)            -> relayed to the game server

Every accept and routing decision is logged, so a run from the phone shows
exactly what reached the server.
"""

import logging
import socket
import threading

log = logging.getLogger("wom.mux")

HTTP_PREFIXES = (b"GET ", b"POST", b"HEAD", b"PUT ", b"OPTI", b"DELE")

# A browser that upgrades the URL to https:// opens with a TLS ClientHello
# (0x16 0x03 0x0X). Handing that to the game server produces a stream of
# "bad json" warnings and tells the person nothing, so it gets a plain answer.
TLS_HINT = (b"HTTP/1.0 400 Bad Request\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Connection: close\r\n\r\n"
            b"This port speaks plain HTTP only, not HTTPS.\r\n"
            b"Open it as http://<host>:<port>/... (no s), or use curl:\r\n"
            b"  curl http://127.0.0.1:<port>/diag\r\n")
POLICY = (b'<?xml version="1.0"?><!DOCTYPE cross-domain-policy SYSTEM '
          b'"/xml/dtds/cross-domain-policy.dtd"><cross-domain-policy>'
          b'<site-control permitted-cross-domain-policies="all"/>'
          b'<allow-access-from domain="*" to-ports="*"/>'
          b'</cross-domain-policy>\x00')


class PortMux:
    def __init__(self, listen_host, listen_port, http_handler_class,
                 http_server_address, game_addr, peek_timeout=10.0):
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.handler_class = http_handler_class
        self.http_server_address = http_server_address
        self.game_addr = game_addr
        self._tls_hits = 0
        self.peek_timeout = peek_timeout
        self._sock = None

    # -- plumbing -----------------------------------------------------------
    def _server_like(self):
        class _Fake:
            server_address = self.http_server_address
            server_name = ""
            RequestHandlerClass = self.handler_class

        return _Fake()

    def _http(self, conn, addr):
        try:
            # BaseHTTPRequestHandler.__init__ runs the request itself; calling
            # handle() again would read from the closed socket.
            self.handler_class(conn, addr, self._server_like())
        except Exception:
            log.exception("http handler failed for %s", addr)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _policy(self, conn, addr):
        log.info("mux: socket policy request from %s -> policy sent", addr[0])
        try:
            conn.sendall(POLICY)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _game(self, conn, addr):
        log.info("mux: game connection from %s:%s -> game server %s:%s",
                 addr[0], addr[1], self.game_addr[0], self.game_addr[1])
        try:
            upstream = socket.create_connection(self.game_addr, timeout=10)
        except OSError as exc:
            log.error("mux: cannot reach the game server %s: %s", self.game_addr, exc)
            conn.close()
            return
        upstream.settimeout(None)
        conn.settimeout(None)
        done = threading.Event()

        def pump(src, dst, label):
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                done.set()

        threading.Thread(target=pump, args=(conn, upstream, "up"), daemon=True).start()
        threading.Thread(target=pump, args=(upstream, conn, "down"), daemon=True).start()
        done.wait()
        for s in (conn, upstream):
            try:
                s.close()
            except OSError:
                pass

    def _tls(self, conn, addr):
        """A browser tried https:// on this port. Say so, then hang up.

        Without this the ClientHello is relayed to the game server, which logs a
        wall of "bad json" and buries the lines that matter.
        """
        self._tls_hits += 1
        # first few in full, then every 20th, so a retry loop cannot flood the log
        if self._tls_hits <= 3 or self._tls_hits % 20 == 0:
            log.info("mux: %s:%s spoke TLS on the plain port (%d so far) - answered "
                     "with \"this port is HTTP only\"", addr[0], addr[1], self._tls_hits)
        try:
            conn.sendall(TLS_HINT)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle(self, conn, addr):
        conn.settimeout(self.peek_timeout)
        try:
            head = conn.recv(16, socket.MSG_PEEK)
        except OSError:
            head = b""
        conn.settimeout(None)
        if not head:
            log.info("mux: connect from %s:%s closed before sending anything", addr[0], addr[1])
            conn.close()
            return
        if head.startswith(b"<"):
            self._policy(conn, addr)
            return
        if head.startswith(HTTP_PREFIXES):
            log.info("mux: http connection from %s:%s (%s ...)", addr[0], addr[1],
                     head.split(b" ")[0].decode("ascii", "replace"))
            self._http(conn, addr)
            return
        if len(head) >= 2 and head[0] == 0x16 and head[1] == 0x03:
            self._tls(conn, addr)
            return
        log.info("mux: binary connection from %s:%s (%02x %02x %02x %02x ...) treated as game",
                 addr[0], addr[1], head[0], head[1] if len(head) > 1 else 0,
                 head[2] if len(head) > 2 else 0, head[3] if len(head) > 3 else 0)
        self._game(conn, addr)

    def serve_forever(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.listen_host, self.listen_port))
        srv.listen(128)
        self._sock = srv
        log.info("mux listening on %s:%s (http + game socket on one port)",
                 self.listen_host, self.listen_port)
        while True:
            try:
                conn, addr = srv.accept()
            except OSError:
                return
            log.info("mux: accept from %s:%s", addr[0], addr[1])
            threading.Thread(target=self._handle, args=(conn, addr), daemon=True).start()
