# First real phone run: what the console showed, and why

Console from the Falix host (stdlib entry, `app.py`):

```
http api listening on 0.0.0.0:55400
bootstrap on :55400, game socket on :55401, advertising 0.0.0.0
POST /ab/mobile/language/get 200          <- the only request
socketserver ... ConnectionResetError: [Errno 104] Connection reset by peer
    in http/server.py handle_one_request
```

## What the client does, in order

Read from the 1.5.2 client itself (`/downloads/wom/decompiled/scripts`).

| # | Where | What happens |
| - | ----- | ------------ |
| 1 | `MobileClientContext.startup()` | maps `startupComplete` -> `MobileBootstrapInjectionsCommand`, then `HandleRetrieveFlashVarsCommand` |
| 2 | `HandleRetrieveFlashVarsCommand.getI18n()` | the **first** HTTP call of the whole app: `POST /ab/mobile/language/get` |
| 3 | `onComplete` | `PJSON.decode(response)`, then `setParameter("lang_definitions", data)` and `dispatch("flashVarsCompleted")` |
| 4 | `BootstrapInternationalizationCommand` | `pText.install(lang, PJSON.decode(getParameter("lang_definitions")))` - the language document goes through the client's **own strict JSON decoder** (`peak/serialization/json/JSONDecoder.as`) |
| 5 | `MobileBootstrapMediatorsCommand` | registers `MobileClientMediator`, whose `onRegister()` calls `mobileConnectionService.handleStartupConnection()` |
| 6 | `MobileConnectionService.handleStartupConnection()` | `offlineEnabled == false` and no stored login type -> `dispatch("activateLoginScreen")` |
| 7 | login screen | guest button -> `loginAsGuest()` -> `dispatch("connectToWebServer")` |
| 8 | `MobileExternalInterfaceEventCommand.execute()` | `case "connectToWebServer"` -> `handshake()` -> **`POST /ab/mobile/handshake`** |
| 9 | `onHandshakeCallCompleted` | stores the token, then `authenticateToWeb()` -> `POST /ab/mobile/authenticate` |
| 10 | `onAuthenticateCompleted` | `connectToGameServer(param1)` -> `documentConfiguration.init()` -> `ConnectToGameServerCommand` -> raw TCP to `ip:port` |
| 11 | TCP | `{"t":"authenticate","c":{"gameUid":..,"ts":..,"sig":..}}` |

So the request that should follow `language/get` is **`POST /ab/mobile/handshake`**, and
the only thing that starts it is the login screen: this build has no stored login type on
a first run, so it waits for the guest button. (Once a login succeeds, the type is stored
in `EncryptedLocalStore` as `Peak-Last-Login-Type_2` and the next launch connects by itself.)

## Why it stopped there

1. **The language document the client got was not a language document.**
   The old server answered `language/get` with base64 of `data/lang-en.bin`, and that file
   had been extracted from the SWF's `DefineBinaryData` tag with **two extra leading 0x00
   bytes** (266,765 bytes instead of the client's 266,763). Both parts break step 4:
   the client does not base64-decode this value (it decodes it in `WomDocumentConfiguration.init()`,
   which only runs later, in step 10), it hands it straight to `PJSON.decode`, which throws
   on the first character. `BootstrapInternationalizationCommand` therefore dies with the
   text table empty, which is the only thing the client does with that response.

2. **Nothing after that can start the handshake by itself.** With no stored login type the
   client sits on the login screen; if the app is closed there (which is what a reset on the
   keep-alive socket looks like from the server: the app is gone, the kernel sends RST), the
   console shows exactly one request and then the reset.

3. **The `ConnectionResetError` is a symptom, not a cause.** The stdlib handler is
   `HTTP/1.1` + keep-alive, so after answering `language/get` it waits on the same socket for
   the next request; the phone's app going away turns that read into Errno 104. The old
   handler let that traceback out.

4. Cleartext HTTP is **not** the blocker: the first call already went out over
   `http://womdam.falix.app:55400` and came back 200. The manifest is `targetSdkVersion 34`
   with no `usesCleartextTraffic`, which would block Android's own HTTP stacks, but AIR's
   `URLLoader` uses its own socket implementation, so the network security config does not
   apply. Nothing to change there.

5. `handshake` uses the same scheme and host as `language/get`
   (`MOBILE_END_POINT = END_POINT + "mobile/"`), so no separate patch is needed for it.

## What this server now does about it

- `language/get` returns the client's own language document as **JSON text**, with the two
  leading NULs cut, verified against the SWF's embedded copy at load time (byte-identical,
  266,763 bytes). `WOM_LANG_FORMAT=base64` brings the old shape back if it is ever needed.
- `authenticate` returns **`ip` and `port`**. `WomDocumentConfiguration.init()` sets
  `serverUrl` from `ip` and `serverPort` from `port`; the old response only had
  `serverUrl`/`serverPort`, so the TCP connect would have gone to `undefined`.
- `WOM_PUBLIC_HOST` unset no longer advertises `0.0.0.0`: the server falls back to the
  `Host` header of the request that just arrived, so the phone is always told the address
  it actually reached.
- `oparams` (base64 JSON with `raup`) now points the client's remote-asset prefix at this
  server's `/audio/` instead of the dead `womel.falixsrv.me:21871`.
- The TCP `authenticate` accepts `gameUid`, the field the client really sends.
- One handler that raises no longer drops the player's game socket.
- Every HTTP request logs one line: method, path, status, bytes, ms, client, what was asked,
  User-Agent. `/diag` returns the same information as JSON for a browser check.
- A reset, an abort mid-body or a half-sent request logs one quiet line instead of a traceback.

## What to check on the next phone run

Expected console, in this order:

```
POST /ab/mobile/language/get -> 200, 289018 bytes, ... mobile:language id=en bytes=266724 as=text
POST /ab/mobile/handshake -> 200, ... mobile:handshake device=<and_id>
POST /ab/mobile/authenticate -> 200, ... mobile:authenticate player=N host=womdam.falix.app
game server: connection from ('<phone ip>', ...)
game server: player N attached
```

- If `language/get` is again the last line, the app never got to the login screen: open
  `http://womdam.falix.app:55400/diag` in the phone's browser first to prove the host is
  reachable, then check what the screen shows (splash, login screen, error dialog).
- If `handshake` is missing but the login screen is up, the guest button was not pressed
  yet (or its label reads `[notext]`, which would mean the language document was rejected).
- If `authenticate` is logged but no TCP connection follows, the game socket port
  (`WOM_TCP_PORT`) is not open/reachable: Falix needs the second port added on the
  Network page, and the address it was given is in the `authenticate` log line.
