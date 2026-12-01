# Demo 5" — "Kestrel"

## Hardware
- Frame: 5" freestyle frame, 225 mm wheelbase.
- FC: F722 stack board (STM32F722, barometer, 16 MB flash), Betaflight target `MATEKF722SE`. **No compass.**
- ESC: 50 A 4-in-1, AM32.
- Motors: 2306 1900KV, 14 poles, 6S.
- VTX: digital HD unit on its own regulator. Never power it without an antenna.
- RX: 2.4 GHz ELRS diversity receiver.
- GPS: M10 module without compass.

## Ports
- UART1: MSP + DisplayPort to the HD VTX
- UART2: Serial RX (ELRS)
- UART4: GPS

## Betaflight
- DShot600 with bidirectional DShot. Beacon RX_LOST + RX_SET. small_angle 180.
- Switches: AUX1 ARM, AUX2 rate profiles, AUX3 turtle, AUX4 beeper, AUX5 prearm.
- Failsafe: GPS-RESCUE.

## Open issues
- [ ] FC resets under hard throttle; see repair R-0001.
- [ ] Add an Angle switch on AUX6 once the radio mix exists.
- [ ] Re-check the camera tilt setting after fitting the new mount.
- [ ] Props-off motor order and direction check.
- [ ] First hover, then a GPS Rescue test.
- [x] Print a replacement antenna holder.

## Changelog
- **2026-01-10** snapshot `2026-01-10_183000.txt` (BF 2025.12.1): 41 line(s) changed — after switch setup
    - `- set failsafe_procedure = DROP`
    - `+ beacon RX_SET`
    - `+ aux 2 35 2 1700 2100 0 0`
    - `+ aux 3 13 3 1700 2100 0 0`
    - `+ adjrange 0 0 1 900 1250 12 1 0 0`
    - `+ adjrange 1 0 1 1350 1650 12 1 0 0`
    - `+ adjrange 2 0 1 1750 2100 12 1 0 0`
    - `+ set failsafe_procedure = GPS-RESCUE`
    - `+ set crashflip_rate = 12`
    - `+ set gps_set_home_point_once = ON`
    - `+ set osd_displayport_device = MSP`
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
    - `+ set thr_mid = 30`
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
    - `+ set thr_mid = 30`
    - `+ set thr_expo = 20`
    - `+ set roll_rc_rate = 16`
    - `+ set pitch_rc_rate = 16`
    - `+ set yaw_rc_rate = 15`
    - `+ set roll_expo = 35`
    - `+ set pitch_expo = 35`
    - …1 more (full diff: `/drone/demo-5in?tab=config&a=2026-01-10_180500.txt&b=2026-01-10_183000.txt`)
- **2026-01-10** ESC firmware updated to AM32 2.18 on all four outputs.
- **2026-01-10** snapshot `2026-01-10_180500.txt` (BF 2025.12.1): first snapshot
