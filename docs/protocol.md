# War of Mercenaries client protocol

Recovered from the client binary (v1.5.2, Adobe AIR). Everything here was read out
of the decompiled ActionScript, not guessed.

## 1. Boot: HTTP

The mobile build's whole login chain is HTTP, then one raw TCP socket. Exact order,
with the class that issues each call (`/downloads/wom/decompiled/scripts`):

| # | Call | Body | Response the client needs |
| - | ---- | ---- | ------------------------- |
| 1 | `POST /ab/mobile/language/get` | `id`, `version`, `platform`, `mobile_udid` | `{"success":true,"data":<language document as JSON text>}`. The client hands `data` to its own strict JSON decoder; base64 or a byte prefix breaks it. |
| 2 | `POST /ab/mobile/handshake` | `body` (JSON), `sig` (HMAC-SHA256 of `body`) | `{"success":true,"data":{"token":..,"expires":..,"mobile_udid":..}}`. Sent only after the login screen decides to connect (guest tap, or a stored `Peak-Last-Login-Type_2`). |
| 3 | `POST /ab/mobile/authenticate` | `token` | `{"success":true,"data":{"ip":..,"port":..,"gameid":..,"sig":..,"timestamp":..,"kid":..}}`. `ip` and `port` are what `WomDocumentConfiguration.init()` turns into `serverUrl`/`serverPort`; without `ip` the connect goes to `undefined`. |
| 4 | raw TCP | - | see section 2; the first frame is `{"t":"authenticate","c":{"gameUid":..,...}}` |

The web/desktop build uses the older `END_POINT` calls below instead; both are served.

The client talks to `END_POINT` (`wom/controller/command/mobile/MobileExternalInterfaceEventCommand`),
currently `http://womel.falixsrv.me:21871/ab/`.

| Call | Body | Response |
| --- | --- | --- |
| `POST /ab/api` | `action=getMobileUsers` | JSON array of player ids, e.g. `["1","2"]` |
| `POST /ab/api` | `action=getMobileUser&pid=<id>` | JSON object: `ip`, `port`, `gameid`, plus optional `name`, `axess` |
| `POST /account/register` | `email`, `password` (form) | `{"data":{"ok":true,"gameid":N}}` or `{"data":{"ok":false,"error":"..."}}` |

`port` is read as a comma-separated failover list (`ConnectToGameServerCommand` pops
the last one). Every key returned by `getMobileUser` is copied into the client's
document configuration, so extra keys are harmless.

## 2. Game transport: raw TCP

`peak.network.NullTerminatedCipheredUtfSocketConnection`

- One TCP socket to `ip:port`. No TLS, no HTTP.
- Each message is UTF-8 JSON followed by a `0x00` byte, then the whole byte stream
  is scrambled.
- Cipher: `peak.network.XORCipher`, constructed as
  `new XORCipher("if (reg==true)", "// TODO")` — first key for client→server,
  second for server→client. The key array mutates as it is used:
  `out = in ^ key[i]; i = (i+1) % n; key[i] ^= ciphertext_byte`. State carries
  across messages for the life of the connection, per direction.
- Keepalive: the client sends `"0"` every 15 s; the server answers `"1"` and the
  client silently swallows it.

## 3. Message shape

```json
{"t": "authenticate", "m": 1, "c": {"...": "..."}}
{"t": "authResponse",  "m": 1, "c": {"...": "..."}}
```

`t` is the message type, `m` an id the client uses to match replies, `c` the payload.
Responses are named `<type>Response`. The city is *not* a response to anything: the
client asks for it with `status` and the server pushes `statusNotification`.

Success payloads carry `resultCode: 0`, `resultMessage: ""`. A refusal adds `_r: 1`.

## 4. Boot sequence

0. `{"t":"authenticate","c":{"gameUid":<id>,"fbid":..,"and_id":..,"ts":..,"sig":..}}` → `authResponse`
1. `chatAuthenticate` → `chatAuthenticateResponse`
2. `userStatus` → `userStatusResponse`
3. `status` → `statusNotification` (the whole city)
4. `getMapInfo`, `getLeagueMembers`, `getAlliancesPage` … fill the world screens

## 5. Message types the client sends

78 types are implemented in the offline simulation inside the client, and the client
contains 130 request / 92 response class names in total. The full list handled by the
offline layer (which is the reference for a real server):

activateBuilding, addFpsDeltaTime, addWaypoint, allianceChat, applyCityPlan,
authenticate, bankAllResources, bankGold, bankResources, basesize, beastDeployed,
buildEventItem, buildingspace, buyDecoration, buyItem, buyPart, buyUnits,
cancelActiveHiring, cancelAllianceInvitation, cancelConstruction, cancelEventItemBuild,
cancelRecruitment, cancelUnitTraining, captureBeast, catapultUsed, chatAnomalyDetected,
chatAuthenticate, claimQuest, clientRequest, confirmCaptcha, constructBuilding,
createAlliance, delayNPCAttack, deployUnitsToWatchPost, editAlliance, endAttack,
endNPCAttack, endTuskhornAttack, endVisitingCity, evolveBeast, executeUnit,
extendBattleDuration, finishAllHires, finishEventItemBuild, fortifyBuilding,
forwardNPCAttack, freezeBeast, getAllianceCandidates, getAllianceInfo,
getAllianceMemberContributions, getAllianceMembers, getAlliancesPage, getAttackLogs,
getBattleReport, getCityPlans, getHiringStatus, getLeagueMembers, getMapInfo,
getNewCaptcha, getRankingPage, getRequestedAlliances, getTournamentsPage,
getUnitsOfAllianceMember, getUserIdsOfFriends, getVisibleQuests,
getWatchPostUnitsOfFriend, healBeast, helpFriend, hireStaff, hireUnit, hireWorker,
inviteToAlliance, joinAlliance, kickAllianceMember, killUnitsInWatchPost, leaveAlliance,
loadCityPlan, mobileApplicationStatusChanged, moveBuilding, prepareNPCAttack,
progressTutorialStep, quickAttack, readAttackLog, rearmTraps, rechargeBeastCannon,
rechargeCatapults, recruitUnit, recycleBuilding, removeDeployedUnits, removeQueuedHires,
removeRejectedAllianceInvitation, replyToAllianceInvitation, replyToAllianceJoinRequest,
saveCityPlan, searchAlliance, searchUserForAlliance, sellPart, setAttackerNPCUnits,
setAvatar, setCityPlanSlots, setMandatoryTutorialCompleted, size, skipAllQuestTasks,
skipNPCAttack, skipQuestTask, startAttack, startNPCAttack, startRepairs, startSpyingCity,
startTuskhornAttack, startVisitingCity, startVisitingNPCCity, status, tavernSpin,
thawBeast, tournamentAttack, trainBeast, trainUnit, transferUnitsToAllianceMember,
transferUnitsToFriendWatchPost, unlockEventItem, updateNPCAttackChoice,
updatePigeonPostSubscriptionsMessage, updateTutorial, upgradeBuilding, useItem,
useResourceGift, useUnitGift, userStatus, worldChat

## 6. What has to change in the client

- `MobileConnectionService.offlineEnabled` is hard-coded `true`, so the client never
  opens a socket. A build that talks to a real server needs it `false`.
- The bootstrap host is compiled in (`END_POINT`, `WomDocumentConfiguration._remoteAssetUrlPrefix`,
  the register URL in `MobileGuestNamingPopUp`). Point them at the real host.

## 7. Notifications this server adds

The client answers requests with `<type>Response`; everything else it receives is a
push. Besides the city (`statusNotification`), chat and alliance pushes the client
already knows, this server sends three of its own:

| Notification | Payload | When |
| --- | --- | --- |
| `captchaRequiredEventNotification` | `captchaId`, `question`, `reason` | the session looks automated (see `womserver/anticheat.py`) or the client reported `chatAnomalyDetected` |
| `eventItemBuildStartedEventNotification` | `eventItemTypeId`, `name`, `remainingDuration` | an event reward started being prepared in the Blacksmith |
| `npcAttackTimeUpdatedEventNotification` | `remainingTime`, `delayed` | an NPC raid was delayed or skipped |

The first one is the only name in this list the server had to invent: the client's
own captcha popup exists ("NEED SOME SLEEP?"), but the push that opens it could not
be recovered from the binary. The gate that makes the challenge matter is
server-side either way - while it is pending, chat, attacks, transfers and store
purchases are refused with `captchaRequired`, `captchaId` and `question` in the
refusal.
