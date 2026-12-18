#!/usr/bin/env python3
"""FastAPI entry point: ASGI HTTP (uvicorn) plus the TCP game server in one process.

Falix runs `python app.py` and passes the web port in SERVER_PORT. To use this
entry instead, point the entry-file setting at app_fastapi.py.

  SERVER_PORT / WOM_HTTP_PORT   HTTP (bootstrap, register, /ab/mobile/*)
  WOM_TCP_PORT                  game socket (second allocated port)
  WOM_PUBLIC_HOST               address the phone connects to
"""

import asyncio
import logging
import os
import threading

import uvicorn

from womserver import db
from womserver.api import create_app
from womserver.tcp import GameServer

HTTP_PORT = int(os.environ.get("SERVER_PORT") or os.environ.get("WOM_HTTP_PORT") or 55400)
TCP_PORT = int(os.environ.get("WOM_TCP_PORT") or (HTTP_PORT + 1))
PUBLIC_HOST = os.environ.get("WOM_PUBLIC_HOST", "womdam.falix.app")


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db.init_db()
    app = create_app(PUBLIC_HOST, TCP_PORT)

    loop = asyncio.new_event_loop()

    def run_tcp():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(GameServer(port=TCP_PORT).serve_forever())

    threading.Thread(target=run_tcp, daemon=True).start()
    logging.info("http (fastapi) on :%s, game socket on :%s, advertising %s",
                 HTTP_PORT, TCP_PORT, PUBLIC_HOST)
    uvicorn.run(app, host="0.0.0.0", port=HTTP_PORT, log_level="info")


if __name__ == "__main__":
    main()
