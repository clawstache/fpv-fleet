# Demo fleet

One note per drone: hardware, ports, switches, failsafe, open issues and a **Changelog** (newest first).
Config snapshots (`diff all`) live in `configs/<drone>/`; this folder is a git repository.

| Drone | Note | Flight controller |
|---|---|---|
| Demo 5" "Kestrel" | [[Demo 5in - Kestrel]] | F722 stack, BF 2025.12.1 |
| Demo 3.5" "Sparrow" | [[Demo 3in - Sparrow]] | F405 AIO, BF 2025.12.0 |
| Demo 10" long range | [[Demo 10in long range]] | H7 board (build in progress) |
| Demo whoop | [[Demo whoop]] | F4 AIO with onboard receiver |
| Radio | [[Demo radio]] | 16-channel handset |

## Fleet-wide standard switches (target)
| Channel | Function | Notes |
|---|---|---|
| CH5 / AUX1 | ARM | two-position |
| CH6 / AUX2 | Rate profile cruise / sport / race | three-position |
| CH7 / AUX3 | Turtle mode | high = on |
| CH8 / AUX4 | Beeper | high = on |
| CH9 / AUX5 | Prearm | high = on |
| CH10 / AUX6 | Angle | planned |
| CH12 / AUX8 | GPS Rescue | planned |
Common settings: failsafe GPS Rescue on GPS quads, DShot beacon RX_LOST, Galileo on.

## Updating
Paste a `version` + `diff all` dump on the Snapshot page, or read it over Web Serial.
Drone keys: `demo-5in`, `demo-3in`, `demo-10in`, `demo-whoop`.
