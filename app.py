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
import threading

from womserver import db
from womserver.httpapi import serve, lang_size
from womserver.tcp import GameServer


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    http_port = int(os.environ.get("SERVER_PORT") or os.environ.get("WOM_HTTP_PORT") or 55400)
    tcp_port = int(os.environ.get("WOM_TCP_PORT") or (http_port + 1))
    public_host = (os.environ.get("WOM_PUBLIC_HOST") or "").strip()

    db.init_db()

    httpd = serve(public_host, tcp_port, port=http_port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if public_host and public_host not in ("0.0.0.0", "::", "[::]", "localhost"):
        logging.info("advertising %s for the game socket", public_host)
    else:
        logging.info("WOM_PUBLIC_HOST is not set: advertising the Host header of each "
                     "request instead (set it to the node host to be explicit)")
    logging.info("language documents: en %s bytes, ar %s bytes",
                 lang_size("en"), lang_size("ar"))
    logging.info("database: %s (%s)", db.DISPLAY, db.BACKEND)
    logging.info("ready: HTTP :%s, game socket :%s", http_port, tcp_port)

    try:
        asyncio.run(GameServer(port=tcp_port).serve_forever())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
