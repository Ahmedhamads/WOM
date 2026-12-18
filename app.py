#!/usr/bin/env python3
"""Falix entry point.

Falix's Python application runs `python app.py` and hands the web port in
SERVER_PORT. The game socket needs its own port, allocated on the server's
Network page: set WOM_TCP_PORT to it.

  SERVER_PORT        HTTP (bootstrap, register, /ab/mobile/*)   [Falix sets this]
  WOM_TCP_PORT       game socket                                [second port]
  WOM_PUBLIC_HOST    the address the phone should connect to    [node host]
  WOM_DB             sqlite file path
"""

import asyncio
import logging
import os
import threading

from womserver import db
from womserver.httpapi import serve
from womserver.tcp import GameServer


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    http_port = int(os.environ.get("SERVER_PORT") or os.environ.get("WOM_HTTP_PORT") or 55400)
    tcp_port = int(os.environ.get("WOM_TCP_PORT") or (http_port + 1))
    public_host = os.environ.get("WOM_PUBLIC_HOST") or "0.0.0.0"

    db.init_db()

    httpd = serve(public_host, tcp_port, port=http_port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    logging.info("bootstrap on :%s, game socket on :%s, advertising %s",
                 http_port, tcp_port, public_host)

    try:
        asyncio.run(GameServer(port=tcp_port).serve_forever())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
