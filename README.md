# Autopilot Plugin

Automatic heat sequencing for the **Run** page. Adds Start / Pause / Stop
controls and three timing fields under the main race timer, and runs the event's
heats back-to-back without an operator touching the timer between groups.

---

## Installation

1. Copy this folder into RotorHazard's plugin directory, e.g.
   `src/server/bundled_plugins/rh_autopilot/` (auto-loaded at startup) or
   `src/server/plugins/rh_autopilot/`.
2. Apply the small **Run page patch** (see `RUN_PATCH.md`) so the panel renders
   under the main timer.
3. Restart the server.

---

## What it does

Under the main race timer the plugin shows a compact panel with:

- **Start** — begin the automatic sequence
- **Start now** — start the *pending* heat early (skips the between-groups countdown)
- **Pause / Resume** — freeze the between-groups countdown; resume continues it
- **Stop** — end the sequence (does not stop a race already in progress)
- **Time between groups (s)** — the autopilot's own pausable countdown between heats
- **Start delay (s)** — countdown before the race actually starts (passed to schedule race)
- **Post-finish delay (s)** — hold after a heat finishes before it is saved

### Sequence

1. On **Start**, the autopilot runs its **own** countdown of *time between groups*.
2. When that countdown elapses it schedules the race through RotorHazard's standard
   *schedule race* mechanism using **only the start delay**. The server auto-stages
   and starts the race as usual.
3. When the heat **finishes** (timed-race timer expiry, or a manual/auto stop),
   the autopilot waits the **post-finish delay** instead of ending immediately.
4. When that delay elapses it calls **Save** — which stores the race and
   automatically advances to the next heat — and starts the between-groups
   countdown for the following group.
5. This repeats until there are no more heats (each heat runs once per session;
   the autopilot then turns itself off).

**Pause** freezes the between-groups countdown (and cancels a pending scheduled
start); **Resume** continues it from where it left off. **Start now** skips the
remaining between-groups time and goes straight to the start-delay staging.

---

## Routes

| Method | Path                       | Purpose                                  |
|--------|----------------------------|------------------------------------------|
| GET    | `/autopilot/autopilot.js`  | Front-end script injected into Run page  |
| GET    | `/autopilot/api/status`    | Current state, config, countdown targets |
| POST   | `/autopilot/api/config`    | Update timing fields                     |
| POST   | `/autopilot/api/start`     | Begin the sequence                       |
| POST   | `/autopilot/api/start_now` | Start the pending heat early             |
| POST   | `/autopilot/api/pause`     | Pause                                    |
| POST   | `/autopilot/api/resume`    | Resume                                   |
| POST   | `/autopilot/api/stop`      | Stop the sequence                        |

`/autopilot/api/status` returns `countdown_kind` (`next` | `start` | `post`),
`countdown_target` (epoch seconds, `null` while paused), `countdown_remaining`
(seconds) and `server_now`, so the browser renders a smooth countdown and a
frozen value while paused.

---

## State machine

```
idle ─start─▶ counting ─(countdown done / start_now)─▶ waiting ─(auto-stage)─▶ racing
  ▲              │ ▲                                                            │
  │         pause│ │resume (continues countdown)              RACE_FINISH / RACE_STOP
  │              ▼ │                                                            ▼
  └─ stop ◀ (no more heats) ◀─ save + advance ◀──────────────────────── post_finish
                                      (then back to counting for the next heat)
```

- **counting** — autopilot-owned between-groups countdown (a gevent loop that
  decrements by wall-clock delta; pausing kills the loop and freezes the value,
  resuming respawns it from the frozen remaining).
- **waiting** — `schedule(start_delay)` issued; server auto-stages.
- **RACE_START** → `racing` (heat id marked visited).
- **RACE_FINISH** (timed races) / **RACE_STOP** while still `racing` → post-finish
  hold (ignored once already in `post_finish`).
- After the hold, `save()` is called and the code **polls** until the timer is
  READY and the heat actually advanced (the save/advance is deferred when stopping
  a running race), then starts the next countdown — or finishes when the next heat
  is `None` / already visited.
- A stale-greenlet token guards every timer so Pause/Stop/Start-now cancel pending
  actions cleanly.

---

## Files

```
bundled_plugins/rh_autopilot/
    __init__.py            Backend: state machine, events, Flask routes
    manifest.json          Plugin metadata
    autopilot_config.json  Saved timing fields (auto-created)
    static/
        autopilot.js       Run-page UI (REST-driven, no socket dependency)

src/server/templates/
    run.html               Modified — adds #autopilot-panel + script under the main timer (see RUN_PATCH.md)
```

---

## Notes / limitations

- Timing fields are stored in `autopilot_config.json` next to the plugin.
- The automatic finish trigger relies on `RACE_FINISH` for timed formats; for
  formats with no time limit the hold begins when the race is stopped.
- **Start** is only allowed when the timer is in the READY state (finish/clear
  any current race first).
- Stopping the autopilot does not force-stop a race that is already running.
