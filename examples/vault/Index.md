# Demo fleet

An invented fleet that shows the files the app reads. Replace it with your own.
One note per drone: hardware, ports, open issues and a **Changelog** (newest first).
Config snapshots (`diff all`) live in `configs/<drone>/`.

| Drone | Note | Flight controller |
|---|---|---|
| Demo 5" "Kestrel" | [[Demo 5in - Kestrel]] | F722 stack, BF 2025.12.1 |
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
