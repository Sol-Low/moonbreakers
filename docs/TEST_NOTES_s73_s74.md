# GUI test notes — s73 / s74 (branch `todo-cleanup`, 2026-11-12)

Nothing on this branch since the s72 admin API has been run against a real client. This is the
list to work through. Each item says how to provoke it, what you should see, and how to switch it
off if it misbehaves. Background and addresses: `docs/sessions/RETAIL_RULES_2026-11-12.md`.

## Setup
```sh
git switch todo-cleanup
./mb stop && ./mb host --bg      # restart: every item below is server-side
./mb play                                       # + ./mb play --client 2 for a 2nd client
./mb admin status                       # slots, modes, who is in
```
- No client re-bake is needed; none of this touches the exe.
- Flags are environment variables read when gs_stub starts, e.g.
  `MB_TURRET_TARGET_SHOTS=0 ./mb host --bg`.
- Server log: `gs_stub.log` (CA), `gs_stub_ctf.log`, `gs_stub_sad.log`. The lines to grep for are
  given per item.
- A crash on the client is the most useful result of all — note what you had just done and keep
  the tail of the server log.

## Quick order (about one session)
1. Join Rock Field → look around (item 1), launch, fly at the enemy carrier (items 2, 3).
2. Fire a rocket and press fire again (item 4).
3. Shoot a dummy / the second client with a cannon ship and a machine-gun ship (item 5).
4. Force a bounty with `mbadmin` (item 6).
5. Switch to Broken Moon, then Broadsides (item 1 again — also re-tests the s72 level-swap fix).
6. CTF: pick up the flag (item 7).
7. Win a Carrier Assault match early and check the Cred paid (item 8).

---

## 1. Level layouts (`MB_RETAIL_LEVELS`, default on)
Change level without restarting:
```sh
./mb admin match ca next --level broken-moon && ./mb admin match ca lobby
./mb admin match ca next --level broadsides  && ./mb admin match ca lobby
./mb admin match ca next --level rock-field  && ./mb admin match ca lobby
```
Expect:
- **Rock Field** — about 215 rocks, medium and large only, no moon; a wide slab plus a looser
  cloud of big rocks through the middle.
- **Broadsides** — about 335 rocks: a thin dense sheet of small and medium rocks just below the
  carriers' plane, plus four looser clumps off to the sides.
- **Broken Moon** — one moon **below** the midpoint between the carriers, a ring of rocks around
  it standing on edge, and debris clusters around that.

Check:
- [ ] Rocks appear at all after each swap (the s72 fix; rock net ids are now 6000.. / 7000..).
- [ ] No rock touches a carrier, and both launch directions are clear on every level.
- [ ] **Broken Moon: how big is the moon?** This settles an open question. If it is roughly one
      and a half carrier-lengths across, rocks render at 1× (expected). If it is about three
      carrier-lengths across and swallows the ring, they render at 2×. Write down which.
- [ ] Rocks visibly overlapping each other (would mean 2×, or the overlap rule is too loose).
- [ ] Join time / frame rate with ~335 rocks on Broadsides.

Off switch: `MB_RETAIL_LEVELS=0` (the old provisional layouts).
Known gap: the carriers are not moved or turned per level like retail.

## 2. Turrets shoot at rockets, missiles and torpedoes (`MB_TURRET_TARGET_SHOTS`, default on)
Fly a bomber toward the enemy carrier and fire a torpedo from ~2000 u; then try again with a
rocket ship firing a rocket first.
- [ ] Turrets swing onto the torpedo when it is nearer than you, and it is destroyed in flight.
      Log: `a turret SHOT DOWN torpedo_...`.
- [ ] A rocket draws fire but is **not** destroyed by it (rockets are bullet-proof).
- [ ] Barrels track smoothly; no turret gets stuck firing at nothing after the shot is gone.
- [ ] No client crash when a turret's target is a projectile (new: the turret's target reference
      now points at a shot's net id).
- [ ] **Balance:** can a torpedo reach the carrier at all while its turrets are alive? Retail
      expects you to kill turrets or screen with rockets. Note how it feels.

Off switch: `MB_TURRET_TARGET_SHOTS=0` (turrets only ever target ships, as before).
Also changed: turret range is 2500 u (was 2000); `MB_TURRET_RANGE=2000` restores it.

## 3. Shooting projectiles down (`MB_TORPEDO_HP`, default now 0)
- [ ] One gun hit destroys a torpedo or a tracking missile (was 150 damage worth of hits).
      Log: `<name> SHOT DOWN torpedo_...`.
- [ ] Guns do nothing to a rocket.
- [ ] Shooting down a **torpedo** shows the line "<name> has taken out a torpedo!" and adds a
      torpedo kill on the Tab screen; a missile gives neither.
- [ ] Shooting down your own torpedo gives no credit.

Old behaviour: `MB_TORPEDO_HP=150`. Note: the effect is still the full detonation flash, where
retail shows a small hit effect.

## 4. Rocket remote detonation (`MB_TRIGGER_DETONATE`, default on)
Fly a rocket ship (Mamba). Fire a rocket, then press the same fire button again while it is in
flight.
- [ ] The rocket explodes where it is. Log: `DETONATED on its trigger after N.Ns`.
- [ ] Ships and turrets inside the blast take damage (fire it past a dummy and detonate
      alongside).
- [ ] Nothing happens on a second press for torpedoes or missiles.
- [ ] No crash with two clients when a rocket is detonated right after launch (the guide calls
      this the original game's "pure virtual method" crash).
- If nothing happens at all: the client may not be sending the message (Player message type 7,
  bytes `02 01 07`). Say so and the next step is a receive-side log line in gs_stub's client loop.

Off switch: `MB_TRIGGER_DETONATE=0`.

## 5. Cannon damage scales with the target's health (`MB_PRIMARY_BONUS_DMG`, default on)
Machine guns are unchanged. Cannons and beams now do at least 35 % (cannon) of the target's
remaining health per shot, then halved by the existing server scale.
- [ ] Heavy-cannon ship vs a bomber or heavy fighter: it should lose health in big steps at
      first, then slower. Roughly 8 cannon hits to kill regardless of ship size.
- [ ] Machine-gun ship vs the same target: same time-to-kill as before.
- [ ] Is cannon time-to-kill acceptable? If cannons now feel overpowering, say so — the scale
      (`COMBAT_PRIMARY_SCALE`, 0.5) was tuned before this rule existed.

Off switch: `MB_PRIMARY_BONUS_DMG=0`.

## 6. Bounties (`MB_BOUNTIES`, default on)
Force one without playing for it (slot numbers from `./mb admin state ca`):
```sh
./mb admin pstats ca 0 kills=20     # Carrier Assault: 20 kills = 500 score in one life
./mb admin pstats ca 0 kills=32     # 800  -> raised to 500
```
- [ ] Line on every HUD: "A 250CR bounty has been placed on <name>!", then "...raised to 500CR!".
- [ ] A bounty marker / label on that player for the other client (the guide describes a yellow
      triangle). Note what, if anything, appears and where.
- [ ] Kill that player: "<killer> has collected <victim>'s 500CR bounty!"; the marker goes away.
- [ ] After the match, the killer's Cred includes the bounty (`./mb admin matches`, then
      `./mb admin match <id>` — the `bounty` extra and the CRED column).
- [ ] The dead player's bounty starts again from zero in their next life.
- [ ] Any oddity in the event lines (wrong name order, raw `%0%`, missing text) — the three lines
      are sent as retail format strings for the first time.

Off switch: `MB_BOUNTIES=0`.

## 7. Flag carrier slows down (CTF)
```sh
./mb admin match ctf start        # or join the CTF region from the client
```
- [ ] Pick up the enemy flag: your top speed drops (a Mamba from 108 to about 86). Throttle and
      afterburner should both feel capped.
- [ ] Speed returns when the flag is captured, returned, or you die.
- [ ] The other client sees nothing odd on the carrier's ship.
- [ ] Any HUD change while carrying (the HUD reads the same flag).

No off switch; if it causes trouble, say so and the one send in `_flag_tick` comes out.

## 8. Win bonus for time left (Carrier Assault)
End a CA match early by killing a carrier. `./mb admin score ca pirates 1` drops the
pirate carrier to 1 % so one torpedo finishes it. (An admin `match ca end` deliberately pays no
time bonus.)
- [ ] Winners get an extra 100 Cred per minute left on the 15-minute clock; losers don't.
      Log: `[stats] <name>: WIN counters=... -> score N`.

## 9. Regression checks (things that changed underneath)
- [ ] Two clients still see each other, launch, fight, die and respawn as before.
- [ ] Turret health bars, carrier health bar, torpedo hits on the carrier still work.
- [ ] Rematch → lobby → next match, with a level change in between.
- [ ] Docker, if you use it: `docker compose up -d --build`, then
      `curl -s http://127.0.0.1:8080/ping`.

## Still waiting from before (s72, roadmap item 13)
- [ ] Asteroids present after a level swap; none clipping a carrier or the launch path.
- [ ] Lobby shows a "Match starts in" countdown.
- [ ] Lobby chat notices each on their own line.
- [ ] Player ↔ player chat with two clients.

## What to send back
For each item: worked / didn't / crashed, and for a failure the last ~50 lines of the server log
around it. The three judgement calls are the Broken Moon moon size (item 1), whether torpedoes can
still get through (item 2) and cannon time-to-kill (item 5).

## After testing
```sh
git switch master && git merge todo-cleanup      # once you are happy with it
```
Not done on purpose: moving and turning the carriers per level like retail. It needs the client
open to check turret mounts, launch tubes and the hull mesh as they move; the retail positions are
in the session doc.

## Results — 2026-11-29 GUI test (two clients, one machine)
- **Testing tip:** an UNFOCUSED client window does not show HUD event lines or chat (the client
  stops updating its HUD while it has no focus; its UI also sticks). Keep the client you are
  checking focused; trigger server-side events on a timer (`sleep 15 && ./mb admin ...`).
- ✅ Item 6 bounties: marker "BOUNTY nCR" on the other client, ⚠ Bounty on the holder's HUD,
  "placed" / "raised to" / "collected" lines all shown on a focused client. Server logs every
  event line as `[toast] '<text>' [args] -> [recipients]`.
- ✅ Chat (s72 leftover): in-match chat is CMT_TeamChat (type 2) in the client — retail had no
  cross-team chat. gs_stub now relays it to both teams (`MB_CHAT_TEAM_ONLY=1` = retail) and no
  longer doubles the sender's name (3a385e1). Player→player and `./mb admin say` shown when focused.
- ✅ Item 4 rocket remote detonation (log: `DETONATED on its trigger`).
- ✅ Item 2 turrets shoot down torpedoes (log: `a turret SHOT DOWN torpedo_...`). Balance not judged.
- ✅ Item 7 flag carrier slows down (speed gauge drops while carrying).
- ✅ CTF fixes found during the test:
  - Flag base / capture point = the carrier model's `Flag_Platform` node, local (250, 430, 280) —
    the green ring on the carrier's top rear corner (was 200 u above the centre). d6aa1a7, d84d6e2.
  - Capture radius 100 u (was 350). abfd03c.
  - Carried flag ATTACHES like retail: flag dirty 0x20 = the carrier's PLAYER nid (per recipient)
    + state 1; the client draws it at the ship's `Attach` node. Attaching to the SHIP nid crashed
    both clients (AV 0x58A30D) — retail pickup FUN_004384d0 stores the ship's owner. 1b182e7.
    `MB_FLAG_ATTACH=0` = old server-streamed position.
- ⬜ Not yet tested: item 1 level layouts + Broken Moon moon size, item 3 a player's gun shooting
  down a torpedo, item 5 cannon time-to-kill (balance, deferred), item 8 win bonus, rematch →
  lobby countdown → next level.

## Retail carrier placement (2026-11-30, branch `retail-carriers`, flag off by default)
Server Manager → Settings → Advanced: `MB_RETAIL_CARRIERS=1` and `MB_LEVEL=broken-moon`
(or rock-field / broadsides), Save, restart the server. The level then stays fixed.
- [x] Both carriers appear, turned (Broken Moon: on opposite sides of the moon), no crash on join. (2026-11-30)
- [ ] Turrets sit on the hull, not floating; hangar turrets inside the bay.
- [x] Launch: the ship leaves its tube along the carrier's new heading (both teams, after 631e260). (2026-11-30)
- [ ] Torpedo into the enemy carrier hits the hull (not empty space beside it); turret LOS sane.
- [ ] CTF: flags on the green rings of the turned carriers; capture works.
- [x] Moon + asteroids look right at 1x, moon level with the carriers (Broken Moon, 2026-11-30). **Moon size:** fits between the carriers (rocks are 1×) or swallows them (2×)? Note which.
- [ ] Still to check with retail placement: Rock Field + Broadsides, turrets on the hull, torpedo hits, CTF flags.
