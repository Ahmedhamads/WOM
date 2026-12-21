#!/usr/bin/env python3
"""Falix entry point.

Falix's Python application runs `python app.py` and hands the web port in
SERVER_PORT. The game socket needs its own port, allocated on the server's
Network page: set WOM_TCP_PORT to it.

  SERVER_PORT        HTTP (language/get, handshake, authenticate)   [Falix sets this]
  WOM_TCP_PORT       game socket                                    [second port]
  WOM_PUBLIC_HOST    the address the phone should connect to        [node host]
  WOM_DB             sqlite file path
  WOM_LANG_FORMAT    text (default) or base64, how language/get answers
"""

import asyncio
import logging
import os
import socket
import threading

from womserver import db
from womserver.httpapi import BUILD, serve, lang_size
from womserver.mux import PortMux
from womserver.tcp import GameServer


def _free_port(preferred, avoid=()):
    """A port nothing is listening on, starting from `preferred`."""
    avoid = set(int(a) for a in avoid)
    for candidate in [preferred] + list(range(int(preferred) + 1, int(preferred) + 60)):
        if candidate in avoid or candidate > 65535:
            continue
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("0.0.0.0", candidate))
            return candidate
        except OSError:
            continue
        finally:
            probe.close()
    raise SystemExit("no free port near %s" % preferred)


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    public_port = int(os.environ.get("SERVER_PORT") or os.environ.get("WOM_HTTP_PORT") or 55400)
    raw_tcp = (os.environ.get("WOM_TCP_PORT") or "").strip()
    tcp_port = int(raw_tcp) if raw_tcp else public_port + 1
    public_host = (os.environ.get("WOM_PUBLIC_HOST") or "").strip()

    db.init_db()

    # Falix publishes one port per app, so by default that single port carries
    # both the HTTP API and the game socket: the mux looks at the first bytes of
    # each connection and routes it. WOM_SINGLE_PORT=0 goes back to two ports.
    single = os.environ.get("WOM_SINGLE_PORT", "1").strip().lower() not in ("0", "false", "no")
    if tcp_port == public_port:
        # Someone set the game port to the public one. That used to crash the
        # server on start; the mux carries both instead.
        logging.warning("WOM_TCP_PORT (%s) is the public port: the game socket will "
                        "share it through the mux", tcp_port)
        single = True

    if single:
        internal_http = int(os.environ.get("WOM_HTTP_INTERNAL_PORT") or 0) or \
            _free_port(public_port + 20, {public_port})
        game_bind = public_port + 1 if tcp_port == public_port else tcp_port
        if game_bind == public_port or game_bind == internal_http:
            game_bind = _free_port(public_port + 1, {public_port, internal_http})
        httpd = serve(public_host, public_port, host="127.0.0.1", port=internal_http)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        mux = PortMux("0.0.0.0", public_port, httpd.RequestHandlerClass,
                      ("127.0.0.1", internal_http), ("127.0.0.1", game_bind))
        threading.Thread(target=mux.serve_forever, daemon=True).start()
        logging.info("mode: ONE PUBLIC PORT - :%s carries HTTP and the game socket "
                     "(http internal :%s, game server :%s)",
                     public_port, internal_http, game_bind)
        if tcp_port != public_port and tcp_port != game_bind:
            logging.info("WOM_TCP_PORT %s is not used; the game socket answers on :%s",
                         tcp_port, public_port)
        tcp_port = game_bind
    else:
        httpd = serve(public_host, tcp_port, port=public_port)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        logging.info("mode: TWO PORTS - HTTP :%s, game socket :%s", public_port, tcp_port)

    if public_host and public_host not in ("0.0.0.0", "::", "[::]", "localhost"):
        logging.info("advertising %s for the game socket", public_host)
    else:
        logging.info("WOM_PUBLIC_HOST is not set: advertising the Host header of each "
                     "request instead (set it to the node host to be explicit)")
    logging.info("language documents: en %s bytes, ar %s bytes",
                 lang_size("en"), lang_size("ar"))
    logging.info("database: %s (%s)", db.DISPLAY, db.BACKEND)
    from womserver.handlers import _DEFINED
    dups = {k: v for k, v in _DEFINED.items() if len(v) > 1}
    if dups:
        logging.info("message handlers defined more than once (last module wins): %s",
                     ", ".join(sorted(dups)))
    # report the build the code actually carries, not a literal that goes stale:
    # this line is what tells an operator which files are really loaded
    from womserver import eventitems as _items
    logging.info("capacity multiplier: x%s (WOM_CAPACITY_MULTIPLIER, default 10)",
                 _items.capacity_multiplier())
    logging.info("ready: HTTP :%s, game socket :%s (build %s)", public_port, tcp_port,
                 BUILD)

    while True:
        try:
            asyncio.run(GameServer(port=tcp_port).serve_forever())
            return
        except OSError as exc:
            # never die on a port clash: move the game socket and keep serving
            logging.error("game socket could not bind :%s (%s); trying another port",
                          tcp_port, exc)
            tcp_port = _free_port(tcp_port + 1, {public_port})
            logging.info("game socket moved to :%s", tcp_port)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
