#!/usr/bin/env python3
"""Start the War of Mercenaries backend: HTTP bootstrap + TCP game server."""

import asyncio
import logging
import os
import threading

from womserver import db
from womserver.httpapi import serve
from womserver.tcp import GameServer

PUBLIC_HOST = os.environ.get("WOM_PUBLIC_HOST", "127.0.0.1")
TCP_PORT = int(os.environ.get("WOM_TCP_PORT", "21872"))
HTTP_PORT = int(os.environ.get("WOM_HTTP_PORT", "55400"))


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db.init_db()
    # the balance knob, printed so an operator can see which number is live
    from womserver import eventitems
    logging.info("capacity multiplier: x%s (WOM_CAPACITY_MULTIPLIER, default 10)",
                 eventitems.capacity_multiplier())
    httpd = serve(PUBLIC_HOST, TCP_PORT, port=HTTP_PORT)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        asyncio.run(GameServer(port=TCP_PORT).serve_forever())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
