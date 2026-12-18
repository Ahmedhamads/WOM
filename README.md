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
4. Start. The console prints which port serves the bootstrap and which serves
   the game.

Two of the four free ports are used. Free plan: 512 MB RAM, 25% CPU, 2 GB disk,
7-day renewal.

## Run locally

```bash
WOM_PUBLIC_HOST=127.0.0.1 WOM_TCP_PORT=21872 WOM_HTTP_PORT=55400 python3 run.py
```

- HTTP on `WOM_HTTP_PORT`: `/ab/api` bootstrap, `/account/register`, `/health`,
  `/ab/mobile/*` (handshake, authenticate, language, inbox, announcements) and
  `/audio/...` for remote assets.
- `language/get` returns `data/lang-en.bin` base64-encoded, which is the client's
  own language file (`data/lang-ar.bin` for Arabic). The client refuses to connect
  without it: `connectToGameServer` throws if `lang_definitions` is missing.
- TCP on `WOM_TCP_PORT`: the game protocol (see `docs/protocol.md`).
- SQLite file at `WOM_DB` (default `data/wom.sqlite3`).

The client's bootstrap call returns the TCP host and port, so the two can live on
different ports. Two ports must be reachable from the phone.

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
