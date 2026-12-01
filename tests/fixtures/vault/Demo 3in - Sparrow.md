# Demo 3.5" — "Sparrow"

## Hardware
- Frame: 3.5" ducted cinewhoop frame.
- FC: F405 all-in-one board (STM32F405, 35 A ESC on board), Betaflight target `FLYWOOF405S_AIO`.
- Motors: 2004 1700KV, 12 poles, 6S.
- VTX: digital HD unit.
- RX: 2.4 GHz ELRS receiver.
- GPS: M10 module.

## Ports
- UART1: MSP + DisplayPort to the HD VTX
- UART3: Serial RX (ELRS)
- UART5: GPS

## Open issues
- [ ] Replace the cracked rear duct.
- [ ] Tune the D-term filters after the motor swap.

## Changelog
- **2026-01-08** snapshot `2026-01-08_194500.txt` (BF 2025.12.0): 37 line(s) changed — rates and switches
    - `+ beacon RX_SET`
    - `+ aux 2 35 2 1700 2100 0 0`
    - `+ aux 3 13 3 1700 2100 0 0`
    - `+ adjrange 0 0 1 900 1250 12 1 0 0`
    - `+ adjrange 1 0 1 1350 1650 12 1 0 0`
    - `+ adjrange 2 0 1 1750 2100 12 1 0 0`
    - `+ vtx 0 0 0 0 0 900 1200`
    - `+ set crashflip_rate = 12`
    - `+ set gps_set_home_point_once = ON`
    - `+ set rateprofile_name = cruise`
    - `+ set thr_expo = 30`
    - `+ set roll_rc_rate = 12`
    - `+ set pitch_rc_rate = 12`
    - `+ set yaw_rc_rate = 11`
    - `+ set roll_expo = 45`
    - `+ set pitch_expo = 45`
    - `+ set yaw_expo = 40`
    - `+ set throttle_limit_type = SCALE`
    - `+ set throttle_limit_percent = 75`
    - `+ set rateprofile_name = sport`
    - `+ set thr_expo = 30`
    - `+ set roll_rc_rate = 14`
    - `+ set pitch_rc_rate = 14`
    - `+ set yaw_rc_rate = 13`
    - `+ set roll_expo = 40`
    - `+ set pitch_expo = 40`
    - `+ set yaw_expo = 35`
    - `+ set throttle_limit_type = SCALE`
    - `+ set throttle_limit_percent = 90`
    - `+ set rateprofile_name = race`
    - `+ set thr_expo = 20`
    - `+ set roll_rc_rate = 16`
    - `+ set pitch_rc_rate = 16`
    - `+ set yaw_rc_rate = 15`
    - `+ set roll_expo = 35`
    - `+ set pitch_expo = 35`
    - `+ set yaw_expo = 30`
- **2026-01-08** snapshot `2026-01-08_193000.txt` (BF 2025.12.0): first snapshot
