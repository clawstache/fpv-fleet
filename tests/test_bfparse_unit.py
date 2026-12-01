"""Unit tests for app.bfparse edge cases."""
from __future__ import annotations

from pathlib import Path

from app import bfparse as B
from tests.conftest import FIXTURE

M4 = (FIXTURE / "configs/demo-5in/2026-01-10_183000.txt").read_text()
VO = (FIXTURE / "configs/demo-3in/2026-01-08_194500.txt").read_text()


def test_version_and_masks():
    v = B.parse_version_line(M4)
    assert v["version"] == "2025.12.1" and v["mcu"] == "STM32F722" and v["git_hash"] == "a1b2c3d4e" and v["msp_api"] == "1.47"
    assert B.parse_version_line("nothing") is None
    assert B.decode_serial_mask(0) == ["none"]
    assert B.decode_serial_mask(131073) == ["MSP", "VTX_MSP"]
    assert B.decode_serial_mask(256 | 64) == ["RX_SERIAL", "unknown(0x100)"]
    sp = B.SerialPort("UART9", 256)
    assert sp.unknown_bits == 256 and not sp.verified and sp.line() == "serial UART9 256 115200 57600 0 115200"
    assert B.SerialPort("UART1", 64).verified


def test_parse_oddities():
    text = ("# diff all\nboard_name\nfeature -TELEMETRY\nfeature GPS\nfeature -GPS\nfeature -NOTSET\nserial x\nserial UART4 abc\n"
            "aux 0 0\naux 1 x y z w v\nadjrange 0 1\nprofile x\nrateprofile y\nbattery_profile z\nbattery_profile 1\nset foo = 1\n"
            "profile 1\nset p_roll = 1\nmap TAER1234\nresource MOTOR 1 A00\nset craft_name = X\nvtx 0 0 0 0 0 900 2100\n"
            "serial 20 1 115200 57600 0 115200\naux 2 99 7 1000 2000\n")
    d = B.parse_dump(text)
    assert d.board_name is None and d.features == ["-TELEMETRY", "-NOTSET"]  # "-X" = disabled vs default
    assert d.battery_profiles[1]["foo"] == "1" and d.profiles[1]["p_roll"] == "1"
    assert "map TAER1234" in d.other and "resource MOTOR 1 A00" in d.other and "vtx 0 0 0 0 0 900 2100" in d.other
    assert d.serial[0].port == "20" and d.aux[0].mode_name == "mode 99" and d.aux[0].aux == "AUX8" and d.aux[0].rc_channel == "CH12"
    assert len([x for x in d.other if x.startswith(("serial", "aux", "adjrange", "profile", "rateprofile", "battery_profile"))]) >= 7
    assert d.failsafe_procedure == "AUTO-LAND (default)" and not d.has_gps
    assert d.baro_status == "AUTO (default)" and not d.has_mag
    d2 = B.parse_dump("set mag_hardware = NONE\nset baro_hardware = NONE\n")
    assert not d2.has_mag and d2.baro_status == "disabled"
    d3 = B.parse_dump("set align_mag = CUSTOM\nset mag_align_yaw = 490\n")
    assert d3.has_mag
    assert B.parse_dump("").rateprofile_summary() == []
    rp = B.parse_dump(M4).rateprofile_summary()
    assert rp[0]["name"] == "cruise" and rp[0]["throttle_limit"] == "SCALE 75" and len(rp) == 3
    ks = {r["name"]: r for r in B.key_settings(B.parse_dump(M4))}
    assert ks["failsafe_procedure"]["value"] == "GPS-RESCUE" and ks["motor_poles"]["default"]
    assert B.parse_dump(M4).modes_by_aux()["AUX1"][0].mode_name == "ARM"
    a = B.parse_dump(M4).adjranges[0]
    assert a.function_name == "RATE_PROFILE" and a.aux == "AUX2"
    assert B.AdjRange(0, 0, 0, 0, 0, 99, 0).function_name == "adjustment 99"


def test_standard_switch_parsing():
    assert B.parse_standard_switches("no table here") == B.DEFAULT_STANDARD
    md = "## Fleet-wide standard switches (target)\n| Ch | Function | Notes |\n|---|---|---|\n| CH5 / AUX1 | ARM | |\n| CH7 / AUX3 | Something odd | |\n| junk | x |\n| CH10 / AUX6 | Angle + Alt Hold | planned |\n## Next\n| CH12 / AUX8 | GPS Rescue |\n"
    std = B.parse_standard_switches(md)
    assert ("AUX1", "ARM", False) in std and ("AUX3", "Something odd", False) in std
    assert ("AUX6", "ANGLE", True) in std and ("AUX6", "ALT HOLD", True) in std
    assert not any(a == "AUX8" for a, _, _ in std)


def test_lint_branches():
    std = B.DEFAULT_STANDARD
    base = B.parse_dump(M4)
    items = {i.check: i for i in B.lint(base, std)}
    assert items["failsafe_procedure"].level == "green" and items["beacon RX_LOST"].level == "green"
    # GPS-RESCUE without GPS feature → red; DROP with GPS → yellow; AUTO-LAND → yellow
    d = B.parse_dump(M4.replace("feature GPS\n", ""))
    assert {i.check: i.level for i in B.lint(d, std)}["failsafe_procedure"] == "red"
    d = B.parse_dump(M4.replace("= GPS-RESCUE", "= DROP"))
    assert {i.check: i.level for i in B.lint(d, std)}["failsafe_procedure"] == "yellow"
    d = B.parse_dump(M4.replace("= GPS-RESCUE", "= AUTO-LAND"))
    assert {i.check: i.level for i in B.lint(d, std)}["failsafe_procedure"] == "yellow"
    d = B.parse_dump(M4.replace("= GPS-RESCUE", "= DROP").replace("feature GPS\n", ""))
    assert {i.check: i.level for i in B.lint(d, std)}["failsafe_procedure"] == "green"
    # bidir off, rpm harmonics 0, small_angle default, min sats low, no prearm/beeper, galileo off
    txt = (M4.replace("set dshot_bidir = ON\n", "").replace("set small_angle = 180\n", "").replace("set gps_ublox_use_galileo = ON\n", "")
           .replace("aux 1 36 4 1700 2100 0 0\n", "").replace("aux 3 13 3 1700 2100 0 0\n", "").replace("set crashflip_rate = 12\n", "")
           .replace("set craft_name = Kestrel\n", "set craft_name = Kestrel\nset gps_rescue_min_sats = 5\n"))
    lv = {i.check: i.level for i in B.lint(B.parse_dump(txt), std)}
    assert lv["bidir DShot"] == "yellow" and lv["small_angle"] == "yellow" and lv["gps_rescue_min_sats"] == "yellow"
    assert lv["PREARM"] == "yellow" and lv["BEEPER"] == "yellow" and lv["gps_ublox_use_galileo"] == "yellow" and lv["crashflip_rate"] == "info"
    lv = {i.check: i.level for i in B.lint(B.parse_dump(M4.replace("set craft_name = Kestrel\n", "set craft_name = Kestrel\nset rpm_filter_harmonics = 0\n")), std)}
    assert lv["RPM filter"] == "yellow"
    # expect_gps override and an unlisted mode on a reserved AUX
    lv = {i.check: i.level for i in B.lint(B.parse_dump(M4 + "\naux 4 1 3 1700 2100 0 0\naux 5 2 3 1700 2100 0 0\n"), std, expect_gps=True)}
    assert lv["switch drift: ANGLE"] == "red"      # ANGLE is in the standard (AUX6) but sits on AUX4
    assert lv["switch drift: HORIZON"] == "yellow"  # not in the standard, on a reserved AUX
    # GPS RESCUE on the standard AUX8 is green
    lv = {i.check: i.level for i in B.lint(B.parse_dump(M4 + "\naux 4 46 7 1700 2100 0 0\n"), std)}
    assert lv["switch GPS RESCUE"] == "green"


def test_remap_branches():
    # function on a UART the target lacks, unassigned functions kept, dest not in target list
    text = VO + "\nserial UART7 1024 115200 57600 0 115200\nserial UART8 256 115200 57600 0 115200\nset gps_uart = 6\n"
    res = B.remap(text, "FLYWOOF405S_AIO", ["UART1", "UART2"], {"gps": "UART2", "esc": "UART9"})
    assert any("UART7" in d for d in res.dropped) or any("ESC_SENSOR" in w for w in res.warnings)
    assert any("not in the target" in w for w in res.warnings)
    assert any("unknown function bits" in w for w in res.warnings)
    assert any("MSP kept on UART1" in w for w in res.warnings)
    assert any("gps_uart" in w for w in res.warnings)
    assert any("motor_output_reordering" in w for w in res.warnings)
    assert "serial UART2 2 115200 115200 0 115200" in res.serial_lines
    assert "set motor_output_reordering" not in res.text and "set align_board_yaw" not in res.text
    assert not any("Firmware target differs" in w for w in res.warnings)
    # dump without `# diff all` marker still works; serial lines appended at the end
    res = B.remap("set a = 1\nresource MOTOR 1 A00\n", "X", ["UART1"], {})
    assert "set a = 1" in res.text and res.serial_lines == [] and res.kept == 1
    assert B._uart_sort_key("SOFTSERIAL1")[0] == 1 and B._dedup(["a", "a", "b"]) == ["a", "b"]


def test_port_map():
    d = B.parse_dump(M4)
    rows = B.port_map(d, {"UART4": "GPS note", "UART6": "spare pad"})
    by = {r["port"]: r for r in rows}
    assert by["UART4"]["note"] == "GPS note" and by["UART6"]["functions"] == [] and by["UART2"]["functions"] == ["RX_SERIAL"]
    assert [r["port"] for r in rows] == ["UART1", "UART2", "UART4", "UART6"]
    assert B.diff_rows(M4, M4) == [] and B.diff_rows("set a = 1\n", "set a = 2\n") == [{"kind": "-", "line": "set a = 1"}, {"kind": "+", "line": "set a = 2"}]
