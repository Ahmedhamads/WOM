# War of Mercenaries server

Backend for the client in `../src` (War of Mercenaries 1.5.2, Adobe AIR).
Python 3, standard library only, no dependencies.

## Two entry points

- `app_fastapi.py` - FastAPI + uvicorn for HTTP, the TCP game server alongside it,
  both in one process. This is the main one; `requirements.txt` has the two packages.
- `app.py` - the same server on the standard library only, no dependencies. Kept as
  a fallback for a host that cannot install packages.

Both read the same environment variables and serve the same contracts, and both
share `womserver/handlers.py`, `womserver/city.py`, `womserver/combat.py` and the DB.

## Run on Falix (free plan works)

Falix runs `python app.py` and passes the web port in `SERVER_PORT`. To use the
FastAPI entry, set the entry file to `app_fastapi.py` on the Environment tab; Falix
installs `requirements.txt` on every start.

1. Upload this folder to the server.
2. Network page -> Ports -> Add Port. That is the game socket port.
3. Environment tab: set `WOM_TCP_PORT` to that new port, and `WOM_PUBLIC_HOST`
   to `womdam.falix.app`. The HTTP port is 55400 (Falix passes it in SERVER_PORT).
   With `WOM_PUBLIC_HOST` unset the server advertises the `Host` header of each request
   instead, so the phone is never told `0.0.0.0`.
4. Start. The console prints which port serves the bootstrap and which serves
   the game.

Two of the four free ports are used. Free plan: 512 MB RAM, 25% CPU, 2 GB disk,
7-day renewal.

## Run locally

```bash
WOM_PUBLIC_HOST=127.0.0.1 WOM_TCP_PORT=21872 WOM_HTTP_PORT=55400 python3 run.py
```

- HTTP on `WOM_HTTP_PORT`: `/ab/api` bootstrap, `/account/register`, `/health`, `/diag`,
  `/ab/mobile/*` (language/get, handshake, authenticate, inbox, announcements) and
  `/audio/...` for remote assets.
- `language/get` returns `data/lang-en.bin` as **JSON text** (`data/lang-ar.bin` for
  Arabic): the client's own language document, exactly as the SWF embeds it. The client
  feeds that value straight into its own strict JSON decoder
  (`BootstrapInternationalizationCommand`), so it must not be base64 and must not carry a
  length prefix. `WOM_LANG_FORMAT=base64` restores the old shape.
- `/diag` returns the advertised host, the ports, the language sizes and the last requests
  as JSON, so the host can be checked from the phone's own browser.
- `docs/first-run.md` walks the client's boot chain and what a first phone run looks like.
- TCP on `WOM_TCP_PORT`: the game protocol (see `docs/protocol.md`).
- SQLite file at `WOM_DB` (default `data/wom.sqlite3`).

The client's bootstrap call returns the TCP host and port, so the two can live on
different ports. Two ports must be reachable from the phone.


## Environment variables

Every variable the server reads. `.env.example` has the same list ready to copy.

| Variable | Default | Required | What it does |
| --- | --- | --- | --- |
| `SERVER_PORT` | Falix sets it | no | HTTP port. Falix passes it in; leave it alone. |
| `WOM_HTTP_PORT` | `55400` | no | HTTP port when `SERVER_PORT` is empty (local runs). |
| `WOM_TCP_PORT` | HTTP port + 1 (`55401`) | **yes on Falix** | The game socket. Must be a port allocated on the Network page. |
| `WOM_PUBLIC_HOST` | empty -> the request's `Host` header | recommended | Address the phone is told to connect to. Example: `womdam.falix.app`. |
| `MYSQL_HOST` | empty | for MySQL | Database host from the Falix database page. |
| `MYSQL_PORT` | `3306` | no | Database port from the Falix database page. |
| `MYSQL_DATABASE` | empty | for MySQL | Database name, shaped `s{serverId}_yourname`. |
| `MYSQL_USER` | empty | for MySQL | Database user, shaped `u{serverId}_random`. |
| `MYSQL_PASSWORD` | empty | for MySQL | Database password (set it in the Environment tab, never in chat). |
| `WOM_DB_PATH` | `<server folder>/data/wom.sqlite3` | no | SQLite file used only when no MySQL variable is set. Relative paths resolve against the server folder. |
| `DATABASE_URL` | empty | no | Whole connection string in one variable: `mysql://user:pass@host:port/db` or `postgresql://user:pass@host:port/db`. Needs `PyMySQL` / `pg8000` in `requirements.txt`. Percent-encode special characters in the password (`@` -> `%40`, `#` -> `%23`, `/` -> `%2F`, `:` -> `%3A`, `%` -> `%25`); with the five `MYSQL_*` variables nothing needs encoding. |
| `WOM_DB` | empty | no | Old name for `WOM_DB_PATH`, still honoured. |
| `WOM_LANG_FORMAT` | `text` | no | `base64` restores the old `language/get` payload shape. |
| `WOM_DATA_DIR` | `<server folder>/data` | no | Where the language documents live. |
| `WOM_ASSET_DIR` | `<server folder>/assets-remote` | no | Where `/audio/...` serves files from. |

## The database

The server creates its own database on first start. There is nothing to add in a
hosting panel, and no SQL to run: `init_db()` creates every table, adds columns a
newer build needs, and then runs a write/read/delete self-test.

- Default: SQLite at `<server folder>/data/wom.sqlite3`. That folder is part of the
  server files, so it survives restarts and reinstalls on Falix. `/tmp` and the home
  folder do not.
- Startup prints one line with the resolved target, e.g.
  `database: sqlite file /home/container/data/wom.sqlite3`, and
  `database self-test: write + read + delete ok`.
- If the path is not writable the server stops with a loud block in the console
  instead of half-working, and `GET /diag` shows the same information as JSON.
- A password may contain `@`, `#`, `/`, `:` or `%` when it goes in `MYSQL_PASSWORD`: the
  five variables are passed to the driver as they are, never built into a URL and never
  parsed. In `DATABASE_URL` the password has to be percent-encoded, because that string
  is a URL.
- MySQL is the primary database on Falix. Create one in the panel (Databases -> MySQL),
  copy the five values into `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`,
  `MYSQL_PASSWORD`, and uncomment `PyMySQL` in `requirements.txt` (Falix installs it on
  start). Startup then prints
  `database: managed mysql at mysql://user:***@host:port/db` and creates the schema
  there. `DATABASE_URL=mysql://...` does the same in one variable.
- If none of the MySQL variables is set, the server falls back to the SQLite file and
  says so; nothing has to be configured for that to work.
- Tested: the whole suite (58 tests) and a full login + TCP session run against a real
  MySQL 8.0.36 server, and against SQLite. PostgreSQL support uses the same portable
  SQL and driver shim but has not been run against a live server.

`GET /diag` returns `db: {backend, target, selftest, tables, players, size_bytes,
server_version}` so the state can be checked from a browser.

### Where a player's gold actually lives

Gold is inside the city document: `cities.data` -> `{"gold": ...}`. That is the only
value the game reads and writes. `players.gold` is a mirror the server keeps in step
on every save, so a manual `SELECT` shows the same number, but **nothing reads it**:
editing that column by hand changes nothing in the game, and the next save overwrites
your edit. The same is true of anything else in `players` that looks like game state.

To change gold the way the game will see it, use the admin endpoint instead of SQL:

    POST /admin/gold   player=1&amount=500     # add 500
    POST /admin/gold   player=1&set=10000      # set exactly

It writes the city document, keeps the mirror in step, and pushes the new total to the
player's live session, so the number on screen moves at once. `/admin/gift` does the
same thing and also sends the "your friend sent you gold" popup. Both are limited to
localhost unless `WOM_ADMIN_KEY` is set, and then they need `&key=...`.

`GET /diag/gold?player=1` shows the authoritative `gold`, the City Center's
`gold_stock` (waiting to be collected), `gold_frac_center`, `gold_ms` (null until this
build has ticked that city once), and `players_table_gold` (the mirror) side by side.

Gold over time comes from the City Center: one piece every
`gold_production_periods_in_hours[level]` hours (3h at level 1) up to `gold_capacity`
(4), then the player collects it. Set `WOM_GOLD_MULTIPLIER=100` to make that a hundred
times faster for testing; the default is the game's own rate.

## Test without a device

```bash
python3 tests/run_all.py                    # every test, standard library only
python3 tests/test_traps.py                 # or one file at a time
python3 tools/fake_client.py <host> <tcp port>
python3 tools/smoke_session.py <host> <tcp port>   # the new rules over the wire
```

`tools/fake_client.py` speaks the exact wire protocol (same cipher keys, same framing),
so it exercises the server the way the real client does.

## State

Working:
- the whole login chain the client walks: /ab/mobile/handshake (HMAC-signed body,
  issues a token) -> /ab/mobile/authenticate (token -> gameid, server address and
  game port) -> /ab/api getMobileUsers / getMobileUser -> TCP connect
- /ab/mobile/language/get, announcements and inbox calls answered in the
  {"success":true,"data":{...}} envelope the client expects
- registration, bootstrap document, TCP connect, authenticate, chatAuthenticate
- userStatus and the full city status payload, persisted per player
- resource production from producer buildings, at the rates in the game data,
  with the totals counted for quests
- unit recruitment, training and worker hiring with queues, costs and timers
- attacks: startAttack hands the client the defender's real city and a seed,
  endAttack takes the reported damage and loot, clamps it to the defender's real
  health and resources, applies it to both cities, and writes an attack log both
  sides can read (getAttackLogs, getBattleReport, readAttackLog)
- traps: the defender's armed traps damage the attacking army before the walls,
  a fired trap stays spent until rearmTraps, and the report carries the trap losses
- building: construct, upgrade, move, cancel, recycle, with the real costs and
  build times from the client's own domain data (`data/domain.json`, extracted
  from the SWF's binary tags)
- quests: objectives evaluated from city state, rewards paid once, chain in order,
  skip closes without paying (`womserver/quests.py`)
- event items: prepared in the Blacksmith up to its level, bonuses applied to
  production, capacity, build and train time, trap damage, loot and gold
  (`data/event_items.json`)
- captcha: the server challenges a session that looks automated, holds back chat,
  attacks, transfers and purchases until it is answered, and drops the connection
  after three wrong answers (`womserver/anticheat.py`)
- the world map, league, ranking, alliances, tournaments, friends, repairs,
  banking, tavern, decorations, parts, city plans, beasts, watch posts, visiting,
  NPC attacks, unit execution and world chat

`docs/coverage.md` is the honest list of what is real, what is server-defined and
what is still a limit.

## Where the rest of the work is

`docs/message-map.json` maps the message types the client's offline layer
implements to the function that defines their behaviour (`offConstruct`,
`offUpgrade`, ... in `MobileConnectionService.as`). All 130 request types the
client can send have a handler, and `tests/test_messages.py` sends every one of them
twice with zero exceptions.

Features with real server state: login chain, city (build/upgrade/move/recycle),
resource production, units (recruit/train/hire), combat and attack logs, map,
league, alliances (create/join/leave/members/kick), repairs, banking, tavern,
decorations, parts, city plans, workers.

Features that answer but are not built yet, refusing with a clear message rather
than hanging: beasts, watch posts, city visiting, the NPC attack flow, the tusk
horn and unit execution.

The offline reference itself is at `../decompiled/scripts/` (3,563 ActionScript
files, produced with JPEXS Free Flash Decompiler from the SWF in `../src`).

## Layout

```
womserver/cipher.py    XORCipher, exact port of the client's
womserver/framing.py   null-terminated frame encoder/decoder
womserver/world.py     city model, defaults mirroring the client's offline world
womserver/render.py    auth / userStatus / status payload builders
womserver/handlers.py  message type -> handler
womserver/tcp.py       asyncio TCP game server, sessions
womserver/httpapi.py   bootstrap, register, assets
womserver/db.py        SQLite accounts, players, cities
womserver/domain.py    balance data loader (buildings, costs, durations, health)
womserver/city.py      build/upgrade/move/cancel/recycle rules and job completion
womserver/traps.py     trap damage in battle resolution
womserver/quests.py    quest table, objectives evaluated from city state, rewards
womserver/eventitems.py event item catalogue and the bonuses it applies
womserver/anticheat.py captcha scoring, issue, gate and verification
data/event_items.json  the event item catalogue and its effects
data/domain.json       the client's own game data, extracted from the SWF
data/lang-en.bin       the client's own language file (quest and task names)
tests/                 the test suite (python3 tests/run_all.py)
tools/smoke_session.py a scripted session over the real protocol
```

## One port or two

Falix publishes one port per app, so the game socket cannot rely on a second
port being reachable. By default the public port now carries both: a small front
door looks at the first bytes of every connection and sends HTTP to the web API,
a `<policy-file-request/>` to a socket policy reply, and everything else to the
game server. Every accept is logged as `wom.mux: accept from <ip>:<port>` plus
the routing decision, so a run from the phone shows exactly what arrived.

  WOM_SINGLE_PORT=1   (default) one public port for HTTP and the game socket
  WOM_SINGLE_PORT=0   the old layout: HTTP on SERVER_PORT, game on WOM_TCP_PORT

The game server still listens on WOM_TCP_PORT as well, so a host that does
publish both ports keeps working either way.

## Security switches

- Default: socket login needs the session `sig` from HTTP authenticate; chat needs a signed-in game socket; `/ab/api` web login is off.
- `WOM_INSECURE=1`: trust any player id (local testing only, needed by tools/smoke_session.py).
- `WOM_CAPTCHA=1`: hold actions behind the captcha (the client shows no popup).

Tests: `python3 -m unittest discover tests`
