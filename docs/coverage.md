# What is real and what is not

Every message type the client can send (130) has a handler, and all 130 are sent
in one session against the running server: 130 answered, zero handler exceptions,
zero dropped connections. `tests/test_messages.py` re-proves it on every run, from
the list in `docs/protocol.md`.

## Real, backed by server state

| Feature | State |
| --- | --- |
| Registration, handshake, authenticate, language, bootstrap | accounts, tokens and the client's own language file |
| City: build, upgrade, move, cancel, recycle | costs and timers from the game's data |
| Resource production | rates from the game data, capped by storage, counted for quests |
| Units: recruit, train, hire, workers | server-side queues that complete on their own |
| Player attacks, battle reports, attack logs | server clamps damage and loot, writes logs for both sides |
| Traps in battle | the defender's armed traps damage the attacking army; a fired trap stays spent until it is rearmed |
| Map, league, ranking | every player with position, level, points; sorted leaderboard |
| Alliances: create, join, leave, kick, edit, members, contributions | database-backed |
| Alliance invitations | real invites: sent, listed for the invitee, accepted or declined, cancellable |
| Alliance tournaments | real ranking by points; every attack with stars scores for the attacker's alliance (3 stars = 60 points) |
| Friends | real friend graph: requests stored, accepted pairs recorded, help with a daily limit, friends' watch-post units visible |
| Repairs, banking, tavern, decorations, parts, city plans | real |
| Beasts: capture, train, heal, freeze, thaw, evolve | stats from the game's beast data, shown in the city payload |
| NPC attacks: prepare, start, end, delay, skip | NPC armies scale with player level; damage applied to real buildings; the player's traps kill raiders |
| Watch posts: deploy, kill, transfer | units actually move between stores |
| Visiting: NPC cities and players' cities | returns the target's real city |
| Unit execution, transfers, world chat | units move; chat broadcasts to every connected player |
| Quests | objectives evaluated from city state, rewards paid once, chain in order, skipping closes without paying |
| Event items | prepared in the Blacksmith, capped by its level, bonuses applied to production, capacity, build and train time, trap damage, loot and gold |
| Captcha | real challenge and response, and now the server asks for one on its own |
| Catapult and beast cannon | real cooldowns, refusing while still cooling down |

## The four rules that used to be missing

### Trap damage in battle resolution

`womserver/traps.py`. The client simulates the battle and only reports building
health, so the server cannot know which unit crossed which trap; traps are
therefore resolved against the army as a whole, once per battle, with the rules the
client itself states in its data and tips:

* **Buried Spikes (39)** - 1,000 damage from the client's building table, ground
  units only (air units are immune), impaling down the column.
* **Fire Trap (40)** - 10,000 damage, air and ground, splash to two more units, and
  it only goes off for an army carrying a Beast, Hezarfen, Rock'n Gaul, Pharaoh
  Warrior, Mongolian Gargantuan or Gentle Healer - the list the client's own tip
  gives.
* A trap fires once and is spent. `rearmTraps` costs resources and arms every trap
  again, which is the client's "re-arm all triggered traps".
* Damage runs through the units from the most powerful down, carrying what is left
  into the next one, and the killed units leave the attacker's real army.
* The battle report carries `trapLosses`, `trapsTriggered` and `trapDamage`
  alongside the keys the client already reads; NPC raids (`endNPCAttack`) report
  the same three and the raiders that survived.

### Quest objectives and rewards

`womserver/quests.py`. The client ships 79 quest titles and 179 task titles with
hints in `data/lang-en.bin`, and no objectives or reward table at all. So:

* every task id and title in the table is the client's own, so the quest screen
  shows the words the player expects;
* every objective is a server-side rule evaluated from the city - building counts,
  levels, "all of a type at level N", units, resource production totals, walls,
  towers, traps, decorations, workers, City Center level, victories;
* grouping tasks into quests, the order of the chain and the rewards
  (gold, resources, experience) are server-defined;
* the counter behind the harvest and battle objectives lives in `city["stats"]`,
  so it survives a reconnect: production totals per resource, attacks, wins, City
  Centers destroyed, best single-battle loot, and so on;
* a claim pays once, a second claim is refused, and `skipQuestTask` /
  `skipAllQuestTasks` close a quest without paying it.

### Event item bonuses

`womserver/eventitems.py`, catalogue in `data/event_items.json`. The client's own
event-item catalogue is not recoverable from the binary - only the screens that use
it are - so the server defines the items and applies the effects:

| Item | Effect |
| --- | --- |
| Golden Anvil | +15% production |
| Iron Convoy | +5,000 storage capacity |
| Master Blueprints | -20% build and upgrade time |
| Drill Sergeant | -25% recruitment and training time |
| Spike Oil | +25% trap damage |
| Loot Cart | +30% loot capacity |
| Gold Charter | +50 gold an hour |

The rules around them are the client's: the Blacksmith is described as the
building where "you can prepare unlocked Event Rewards", and its table unlocks one
queue slot per level, so the number of prepared items is capped by the Blacksmith's
level. An item is unlocked (`unlockEventItem`), prepared (`buildEventItem`, with a
cost and a timer), finished early (`finishEventItemBuild`) or cancelled for half
the gold back, and its effect is live while it is prepared.

### Automatic captcha trigger

`womserver/anticheat.py`. The challenge and the answer check existed; nothing ever
asked for one. Now a session is scored and challenged when it looks automated:

| Signal | Threshold |
| --- | --- |
| message rate | more than 120 messages a minute |
| refused actions | more than 25 in two minutes (protocol probing) |
| chat flooding | more than 8 world-chat lines in 15 seconds |
| new account | more than 150 messages in the first ten minutes |
| long session | more than 45 minutes and 2,000 messages without a pause |

The client's own `chatAnomalyDetected` message also asks for a challenge. While a
challenge is pending, chat, attacks, transfers, alliance changes and store
purchases are refused with `captchaRequired`, `captchaId` and the question in the
refusal, so the challenge has a consequence even before the client renders its
popup. Three wrong answers drop the connection (the client's own popup says to
reload), a solved challenge clears the score, and a challenge older than five
minutes stops holding anything.

## Honest limits

- **Quest grouping and rewards are server-defined.** The client's task titles and
  hints are used as they ship; the objectives, the order and the payouts are ours,
  because the client contains no data for them.
- **Event item ids are the server's.** The client's own event-item ids are not in
  the binary, so an id outside the server's catalogue is refused rather than
  silently doing nothing. Adding an item means adding a row to
  `data/event_items.json`.
- **Trap placement is not modelled.** The battle report carries no unit positions,
  so traps fire against the army as a whole instead of along the path a unit took.
- **The captcha popup name is a best guess.** The challenge, the gate and the
  timeout are real and enforced server-side; the push that tells the client to open
  its popup is `captchaRequiredEventNotification`, and the client's own handler for
  it could not be recovered from the binary.
- **Payments are off by design.** A private server sells nothing, and the validate
  calls say so rather than pretending.

## How it is tested

```
python3 tests/run_all.py          # 58 tests, standard library only
python3 tests/test_traps.py       # any file runs on its own
```

- `tests/test_messages.py` - the protocol list, the handler table, all 130 types
  answering twice, and old saves migrating.
- `tests/test_traps.py` - spikes against ground and air, the fire trap's trigger
  list, carry-over and splash, spent-until-rearmed, the rearm cost, the report keys,
  the attacker's real losses and the NPC raid path.
- `tests/test_quests.py` - evaluation from city state, the chain order, a claim
  paying once, claiming by task id, skipping, and production/unit counters.
- `tests/test_eventitems.py` - unlock and slot rules, each effect reaching the state
  it claims to change, cancel and refund, and the payload.
- `tests/test_captcha.py` - quiet sessions never challenged, each trigger, the gate,
  a correct and a wrong answer, three strikes, expiry, and the client's own anomaly
  message.
- `tests/test_cipher.py` - the cipher and framing the client needs.

`tools/smoke_session.py` does the same over the real wire protocol against a
running server: traps, a battle report with trap damage, the quest list, event item
refusals and a captcha the server asked for.
