"""Betaflight `version` + `diff all` dump parser, diff, lint, switch-map drift, remap helper.

Pure functions over text; no I/O.  Raw values are always kept next to decoded names so the UI
can show both.

Caveat: the lookup tables are UNVERIFIED
----------------------------------------
The constant tables below were written without the Betaflight sources at hand and have only been
spot-checked against a handful of real dumps.  Treat decoded names as hints and trust the raw
numbers, which the UI always shows next to them:

* `SERIAL_FUNCTIONS` (`serialPortFunction_e` in `src/main/io/serial.h`): bits 1, 2, 64 and 131072
  (`SERIAL_VERIFIED_BITS`) were confirmed against real dumps.  The other bits are unverified.
* `BOX_NAMES` (permanent ids from `boxes[]` in `src/main/msp/msp_box.c`, which is what the `aux`
  CLI command stores, not the `boxId_e` enum index): ids 0, 13, 35 and 36 (`BOX_VERIFIED_IDS`) were
  confirmed.  Everything else is unverified; unknown ids render as `mode <n>`.
* `ADJUSTMENT_FUNCTIONS` (`adjustmentFunction_e` in `src/main/fc/rc_adjustments.h`): 12 =
  RATE_PROFILE was confirmed.  The rest is unverified.
* `KEY_SETTINGS` defaults are best-effort and shown as "default (…)".

Corrections checked against the Betaflight sources are welcome.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- constants -------------------------------------------------------------------------------

# serialPortFunction_e (io/serial.h). value -> name.  Bit 8 (256) is unused in Betaflight.
SERIAL_FUNCTIONS: dict[int, str] = {
    1: "MSP",
    2: "GPS",
    4: "TELEMETRY_FRSKY_HUB",
    8: "TELEMETRY_HOTT",
    16: "TELEMETRY_LTM",
    32: "TELEMETRY_SMARTPORT",
    64: "RX_SERIAL",
    128: "BLACKBOX",
    512: "TELEMETRY_MAVLINK",
    1024: "ESC_SENSOR",
    2048: "VTX_SMARTAUDIO",
    4096: "TELEMETRY_IBUS",
    8192: "VTX_TRAMP",
    16384: "RCDEVICE",
    32768: "LIDAR_TF",
    65536: "FRSKY_OSD",
    131072: "VTX_MSP",
    262144: "GIMBAL",          # UNVERIFIED (added ~4.5)
}
SERIAL_VERIFIED_BITS = {1, 2, 64, 131072}

# msp_box.c permanentId -> boxName
BOX_NAMES: dict[int, str] = {
    0: "ARM",
    1: "ANGLE",
    2: "HORIZON",
    4: "ANTI GRAVITY",
    5: "MAG",
    6: "HEADFREE",
    7: "HEADADJ",
    8: "CAMSTAB",
    12: "PASSTHRU",
    13: "BEEPER",
    15: "LEDLOW",
    17: "CALIB",
    19: "OSD DISABLE",
    20: "TELEMETRY",
    23: "SERVO1",
    24: "SERVO2",
    25: "SERVO3",
    26: "BLACKBOX",
    27: "FAILSAFE",
    28: "AIR MODE",
    29: "3D DISABLE / SWITCH",
    30: "FPV ANGLE MIX",
    31: "BLACKBOX ERASE",
    32: "CAMERA CONTROL 1",
    33: "CAMERA CONTROL 2",
    34: "CAMERA CONTROL 3",
    35: "FLIP OVER AFTER CRASH",
    36: "PREARM",
    37: "GPS BEEP SATELLITE COUNT",
    39: "VTX PIT MODE",
    40: "USER1",
    41: "USER2",
    42: "USER3",
    43: "USER4",
    44: "PID AUDIO",
    45: "PARALYZE",
    46: "GPS RESCUE",
    47: "ACRO TRAINER",
    48: "VTX CONTROL DISABLE",
    49: "LAUNCH CONTROL",
    50: "MSP OVERRIDE",
    51: "STICK COMMANDS DISABLE",
    52: "BEEPER MUTE",
    53: "READY",
    54: "LAP TIMER RESET",
    55: "ALT HOLD",            # UNVERIFIED (2025.12)
    56: "POS HOLD",           # UNVERIFIED (2025.12)
    57: "CHIRP",              # UNVERIFIED
}
BOX_VERIFIED_IDS = {0, 13, 35, 36}

# rc_adjustments.h adjustmentFunction_e
ADJUSTMENT_FUNCTIONS: dict[int, str] = {
    0: "NONE", 1: "RC_RATE", 2: "RC_EXPO", 3: "THROTTLE_EXPO", 4: "PITCH_ROLL_RATE",
    5: "YAW_RATE", 6: "PITCH_ROLL_P", 7: "PITCH_ROLL_I", 8: "PITCH_ROLL_D", 9: "YAW_P",
    10: "YAW_I", 11: "YAW_D", 12: "RATE_PROFILE", 13: "PITCH_RATE", 14: "ROLL_RATE",
    15: "PITCH_P", 16: "PITCH_I", 17: "PITCH_D", 18: "ROLL_P", 19: "ROLL_I", 20: "ROLL_D",
    21: "RC_RATE_YAW", 22: "PITCH_ROLL_F", 23: "FF_TRANSITION", 24: "HORIZON_STRENGTH",
    25: "ROLL_RC_RATE", 26: "PITCH_RC_RATE", 27: "ROLL_RC_EXPO", 28: "PITCH_RC_EXPO",
    29: "PID_AUDIO", 30: "PITCH_F", 31: "ROLL_F", 32: "YAW_F", 33: "OSD_PROFILE", 34: "LED_PROFILE",
}

# Lines that count as configuration for snapshot diffs (pinned by tests/fixtures/golden).
CFG_RE = re.compile(
    r"^(set |aux |adjrange |feature |serial |beacon |map |rateprofile |profile |battery_profile "
    r"|vtx |led |mixer |smix |resource |board_name |# Betaflight)"
)
VERSION_RE = re.compile(r"^# Betaflight / (\S+) \((\S+)\) (\S+) (.*?)(?: / (\d\d:\d\d:\d\d))? \((\w+)\)(?: MSP API: (\S+))?", re.M)

# Settings that are board/hardware specific; the remap helper drops or warns about them.
BOARD_SPECIFIC_SET = {
    "acc_calibration", "mag_calibration", "gyro_1_align_yaw", "gyro_1_align_pitch", "gyro_1_align_roll",
    "gyro_2_align_yaw", "gyro_2_align_pitch", "gyro_2_align_roll", "gyro_1_sensor_align", "gyro_2_sensor_align",
    "align_board_yaw", "align_board_roll", "align_board_pitch", "align_mag", "mag_align_yaw", "mag_align_pitch",
    "mag_align_roll", "gyro_to_use", "baro_hardware", "mag_hardware", "acc_hardware", "gyro_hardware_lpf",
    "vbat_scale", "ibata_scale", "ibata_offset", "current_meter", "battery_meter", "beeper_inversion",
    "beeper_od", "beeper_frequency", "motor_pwm_inversion", "dshot_burst", "dshot_bitbang", "dshot_bitbang_timer",
    "max7456_spi_bus", "max7456_clock", "flash_spi_bus", "sdcard_mode", "sdcard_spi_bus", "sdcard_detect_inverted",
    "blackbox_device", "gyro_1_spibus", "gyro_2_spibus", "i2c1_pullup", "i2c2_pullup", "i2c3_pullup",
    "motor_output_reordering", "adc_device", "adc_vrefint_calibration", "adc_tempsensor_calibration30",
    "adc_tempsensor_calibration110", "system_hse_mhz", "led_inversion", "pinio_config", "pinio_box",
    "camera_control_mode", "camera_control_key_delay", "camera_control_internal_resistance",
    "camera_control_inverted", "gyro_1_align", "gyro_2_align", "serialrx_inverted", "serialrx_halfduplex",
}
RESOURCE_LIKE = ("resource ", "board_name", "manufacturer_id", "mcu_id", "signature", "timer ", "dma ")


# --- data -----------------------------------------------------------------------------------

@dataclass
class AuxRange:
    index: int
    mode_id: int
    channel_index: int   # 0 = AUX1
    low: int
    high: int
    logic: int = 0
    linked_to: int = 0
    raw: str = ""

    @property
    def mode_name(self) -> str:
        return BOX_NAMES.get(self.mode_id, f"mode {self.mode_id}")

    @property
    def aux(self) -> str:
        return f"AUX{self.channel_index + 1}"

    @property
    def rc_channel(self) -> str:
        return f"CH{self.channel_index + 5}"

    @property
    def verified(self) -> bool:
        return self.mode_id in BOX_VERIFIED_IDS


@dataclass
class AdjRange:
    index: int
    slot: int
    channel_index: int
    low: int
    high: int
    function: int
    switch_channel_index: int
    center: int = 0
    scale: int = 0
    raw: str = ""

    @property
    def function_name(self) -> str:
        return ADJUSTMENT_FUNCTIONS.get(self.function, f"adjustment {self.function}")

    @property
    def aux(self) -> str:
        return f"AUX{self.channel_index + 1}"


@dataclass
class SerialPort:
    port: str            # e.g. "UART1" (or numeric identifier in older dumps)
    mask: int
    msp_baud: str = "115200"
    gps_baud: str = "57600"
    telemetry_baud: str = "0"
    blackbox_baud: str = "115200"
    raw: str = ""

    @property
    def functions(self) -> list[str]:
        return decode_serial_mask(self.mask)

    @property
    def unknown_bits(self) -> int:
        known = 0
        for bit in SERIAL_FUNCTIONS:
            known |= bit
        return self.mask & ~known

    @property
    def verified(self) -> bool:
        m = self.mask
        for bit in SERIAL_VERIFIED_BITS:
            m &= ~bit
        return m == 0

    def line(self) -> str:
        return f"serial {self.port} {self.mask} {self.msp_baud} {self.gps_baud} {self.telemetry_baud} {self.blackbox_baud}"


@dataclass
class Dump:
    text: str
    mcu: str | None = None
    version: str | None = None
    build_date: str | None = None
    git_hash: str | None = None
    msp_api: str | None = None
    board_name: str | None = None
    manufacturer_id: str | None = None
    craft_name: str | None = None
    pilot_name: str | None = None
    features: list[str] = field(default_factory=list)
    beacons: list[str] = field(default_factory=list)
    serial: list[SerialPort] = field(default_factory=list)
    aux: list[AuxRange] = field(default_factory=list)
    adjranges: list[AdjRange] = field(default_factory=list)
    master: dict[str, str] = field(default_factory=dict)
    profiles: dict[int, dict[str, str]] = field(default_factory=dict)
    rateprofiles: dict[int, dict[str, str]] = field(default_factory=dict)
    battery_profiles: dict[int, dict[str, str]] = field(default_factory=dict)
    other: list[str] = field(default_factory=list)   # map, vtx, led, mixer, smix, resource...
    active_profile: int = 0
    active_rateprofile: int = 0

    # --- convenience -------------------------------------------------------------------------
    def get(self, name: str, default: str | None = None) -> str | None:
        return self.master.get(name, default)

    @property
    def failsafe_procedure(self) -> str:
        return self.master.get("failsafe_procedure", "AUTO-LAND (default)")

    @property
    def has_gps(self) -> bool:
        return "GPS" in self.features

    @property
    def has_mag(self) -> bool:
        hw = self.master.get("mag_hardware")
        if hw == "NONE":
            return False
        return any(k.startswith(("mag_", "align_mag")) for k in self.master) and hw != "NONE"

    @property
    def baro_status(self) -> str:
        hw = self.master.get("baro_hardware")
        if hw == "NONE":
            return "disabled"
        return hw or "AUTO (default)"

    def modes_by_aux(self) -> dict[str, list[AuxRange]]:
        out: dict[str, list[AuxRange]] = {}
        for a in self.aux:
            out.setdefault(a.aux, []).append(a)
        return out

    def find_mode(self, name: str) -> list[AuxRange]:
        return [a for a in self.aux if a.mode_name == name]

    def rateprofile_summary(self) -> list[dict]:
        rows = []
        for i, rp in sorted(self.rateprofiles.items()):
            if not rp:
                continue
            rows.append({
                "index": i,
                "name": rp.get("rateprofile_name", f"rateprofile {i}"),
                "rc_rate": "/".join(rp.get(k, "-") for k in ("roll_rc_rate", "pitch_rc_rate", "yaw_rc_rate")),
                "expo": "/".join(rp.get(k, "-") for k in ("roll_expo", "pitch_expo", "yaw_expo")),
                "srate": "/".join(rp.get(k, "-") for k in ("roll_srate", "pitch_srate", "yaw_srate")),
                "throttle_limit": (rp.get("throttle_limit_type", "OFF") + " " + rp.get("throttle_limit_percent", "")).strip(),
                "thr_expo": rp.get("thr_expo", "-"),
                "thr_mid": rp.get("thr_mid", "-"),
                "settings": rp,
            })
        return rows


# --- parsing --------------------------------------------------------------------------------

def decode_serial_mask(mask: int) -> list[str]:
    names = []
    rest = mask
    for bit in sorted(SERIAL_FUNCTIONS):
        if mask & bit:
            names.append(SERIAL_FUNCTIONS[bit])
            rest &= ~bit
    if rest:
        names.append(f"unknown(0x{rest:x})")
    if not names:
        names.append("none")
    return names


def parse_version_line(text: str) -> dict | None:
    m = VERSION_RE.search(text)
    if not m:
        return None
    mcu, mcu_short, version, build_date, build_time, git_hash, msp_api = m.groups()
    return {
        "mcu": mcu, "mcu_short": mcu_short, "version": version,
        "build_date": (build_date + (" " + build_time if build_time else "")).strip(),
        "git_hash": git_hash, "msp_api": msp_api,
    }


def _parse_aux(line: str, idx: int) -> AuxRange | None:
    parts = line.split()
    if len(parts) < 6:
        return None
    try:
        nums = [int(p) for p in parts[1:]]
    except ValueError:
        return None
    while len(nums) < 7:
        nums.append(0)
    return AuxRange(nums[0], nums[1], nums[2], nums[3], nums[4], nums[5], nums[6], raw=line)


def _parse_adjrange(line: str) -> AdjRange | None:
    parts = line.split()
    try:
        nums = [int(p) for p in parts[1:]]
    except ValueError:
        return None
    if len(nums) < 7:
        return None
    while len(nums) < 9:
        nums.append(0)
    return AdjRange(nums[0], nums[1], nums[2], nums[3], nums[4], nums[5], nums[6], nums[7], nums[8], raw=line)


def _parse_serial(line: str) -> SerialPort | None:
    parts = line.split()
    if len(parts) < 3:
        return None
    try:
        mask = int(parts[2])
    except ValueError:
        return None
    bauds = parts[3:7] + ["115200", "57600", "0", "115200"][len(parts) - 3:]
    return SerialPort(parts[1], mask, bauds[0], bauds[1], bauds[2], bauds[3], raw=line)


def parse_dump(text: str) -> Dump:
    """Parse a `version` + `diff all` dump.  Never raises on odd lines; collects what it can."""
    d = Dump(text=text)
    v = parse_version_line(text)
    if v:
        d.mcu, d.version, d.build_date, d.git_hash, d.msp_api = v["mcu"], v["version"], v["build_date"], v["git_hash"], v["msp_api"]
    # Only parse the `diff all` body if present (the prefix may contain `get` output).
    body = text
    if "# diff all" in text:
        body = text.split("# diff all", 1)[1]
    scope = "master"
    scope_idx = 0
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line or line.startswith("#"):
            continue
        head, _, rest = line.partition(" ")
        if head == "board_name":
            d.board_name = rest.strip() or None
        elif head == "manufacturer_id":
            d.manufacturer_id = rest.strip() or None
        elif head == "feature":
            if rest.startswith("-"):
                try:
                    d.features.remove(rest[1:].strip())
                except ValueError:
                    d.features.append(rest.strip())
            else:
                d.features.append(rest.strip())
        elif head == "beacon":
            d.beacons.append(rest.strip())
        elif head == "serial":
            sp = _parse_serial(line)
            if sp:
                d.serial.append(sp)
            else:
                d.other.append(line)
        elif head == "aux":
            a = _parse_aux(line, len(d.aux))
            if a:
                d.aux.append(a)
            else:
                d.other.append(line)
        elif head == "adjrange":
            a = _parse_adjrange(line)
            if a:
                d.adjranges.append(a)
            else:
                d.other.append(line)
        elif head == "profile":
            try:
                scope, scope_idx = "profile", int(rest)
                d.profiles.setdefault(scope_idx, {})
            except ValueError:
                d.other.append(line)
        elif head == "rateprofile":
            try:
                scope, scope_idx = "rateprofile", int(rest)
                d.rateprofiles.setdefault(scope_idx, {})
            except ValueError:
                d.other.append(line)
        elif head == "battery_profile":
            try:
                scope, scope_idx = "battery_profile", int(rest)
                d.battery_profiles.setdefault(scope_idx, {})
            except ValueError:
                d.other.append(line)
        elif head == "set":
            k, _, val = rest.partition("=")
            k, val = k.strip(), val.strip()
            if scope == "master":
                d.master[k] = val
            elif scope == "profile":
                d.profiles[scope_idx][k] = val
            elif scope == "rateprofile":
                d.rateprofiles[scope_idx][k] = val
            else:
                d.battery_profiles[scope_idx][k] = val
            if k == "craft_name":
                d.craft_name = val
            elif k == "pilot_name":
                d.pilot_name = val
        elif head in ("batch", "defaults", "save", "exit"):
            continue
        else:
            d.other.append(line)
    # The dump ends by restoring the selected profile / rateprofile.
    sel = re.findall(r"^# restore original profile selection\nprofile (\d{1,3})$", body, re.M)
    if sel:
        d.active_profile = int(sel[-1])
    sel = re.findall(r"^# restore original rateprofile selection\nrateprofile (\d{1,3})$", body, re.M)
    if sel:
        d.active_rateprofile = int(sel[-1])
    return d


# --- diff ------------------------------------------------------------------------------------

def cfg_lines(text: str) -> list[str]:
    return [l for l in text.splitlines() if CFG_RE.match(l) and not l.startswith(("resource ", "# Betaflight"))]


def changes(old: str, new: str) -> list[str]:
    o, n = cfg_lines(old), cfg_lines(new)
    so, sn = set(o), set(n)
    return [f"- {l}" for l in o if l not in sn] + [f"+ {l}" for l in n if l not in so]


def diff_rows(old: str, new: str) -> list[dict]:
    """Line-level diff for the viewer: [{kind: '-'|'+', line}], removed first then added."""
    return [{"kind": c[0], "line": c[2:]} for c in changes(old, new)]


# --- key settings table -----------------------------------------------------------------------

KEY_SETTINGS = [
    ("failsafe_procedure", "AUTO-LAND"), ("failsafe_delay", "15"), ("failsafe_off_delay", "10"),
    ("gps_rescue_min_sats", "8"), ("gps_rescue_return_alt", "30"), ("gps_rescue_initial_climb", "10"),
    ("motor_pwm_protocol", "DSHOT600"), ("dshot_bidir", "OFF"), ("motor_poles", "14"),
    ("rpm_filter_harmonics", "3"), ("motor_idle", "550"), ("small_angle", "25"),
    ("crashflip_rate", "0"), ("serialrx_provider", "CRSF?"), ("osd_displayport_device", "AUTO"),
    ("vcd_video_system", "AUTO"), ("gps_ublox_use_galileo", "OFF"), ("gps_set_home_point_once", "OFF"),
    ("mag_hardware", "AUTO"), ("baro_hardware", "AUTO"), ("vbat_min_cell_voltage", "330"),
    ("vbat_warning_cell_voltage", "350"), ("motor_output_limit", "100"), ("blackbox_device", "SPIFLASH?"),
]


def key_settings(d: Dump) -> list[dict]:
    """Rows of (name, value, is_default) for the Config tab.  Defaults are best-effort
    (UNVERIFIED) and are shown as 'default (…)' so the raw truth — absence in `diff all` — stays
    visible."""
    rows = []
    for name, default in KEY_SETTINGS:
        if name in d.master:
            rows.append({"name": name, "value": d.master[name], "default": False})
        else:
            rows.append({"name": name, "value": f"default ({default})", "default": True})
    return rows


# --- fleet standard switch map ----------------------------------------------------------------

# Fallback if Index.md can't be parsed.  (aux, function keyword, planned?)
DEFAULT_STANDARD = [
    ("AUX1", "ARM", False),
    ("AUX2", "RATE_PROFILE", False),
    ("AUX3", "FLIP OVER AFTER CRASH", False),
    ("AUX4", "BEEPER", False),
    ("AUX5", "PREARM", False),
    ("AUX6", "ANGLE", True),
    ("AUX6", "ALT HOLD", True),
    ("AUX8", "GPS RESCUE", True),
]

_FUNC_KEYWORDS = [
    (re.compile(r"\barm\b", re.I), "ARM"),
    (re.compile(r"rate ?profile|rates", re.I), "RATE_PROFILE"),
    (re.compile(r"turtle|crash ?flip|flip over", re.I), "FLIP OVER AFTER CRASH"),
    (re.compile(r"beeper", re.I), "BEEPER"),
    (re.compile(r"pre-?arm", re.I), "PREARM"),
    (re.compile(r"gps ?rescue|rescue", re.I), "GPS RESCUE"),
    (re.compile(r"alt ?hold", re.I), "ALT HOLD"),
    (re.compile(r"pos ?hold", re.I), "POS HOLD"),
    (re.compile(r"\bangle\b", re.I), "ANGLE"),
    (re.compile(r"horizon", re.I), "HORIZON"),
    (re.compile(r"air ?mode", re.I), "AIR MODE"),
]


def parse_standard_switches(index_md: str) -> list[tuple[str, str, bool]]:
    """Parse the 'Fleet-wide standard switches' table in Index.md -> [(AUX, function, planned)]."""
    out: list[tuple[str, str, bool]] = []
    in_table = False
    for line in index_md.splitlines():
        if line.lower().startswith("## fleet-wide standard switches"):
            in_table = True
            continue
        if in_table:
            if line.startswith("## "):
                break
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 2 or cells[0].lower() in ("ch", "---") or set(cells[0]) <= {"-", " "}:
                continue
            m = re.search(r"AUX(\d+)", cells[0])
            if not m:
                continue
            aux = f"AUX{m.group(1)}"
            func_text = cells[1]
            notes = cells[2] if len(cells) > 2 else ""
            planned = "planned" in (func_text + " " + notes).lower()
            found = False
            for rx, fn in _FUNC_KEYWORDS:
                if rx.search(func_text):
                    # "mid Angle, down Angle + Alt Hold" yields both ANGLE and ALT HOLD
                    out.append((aux, fn, planned))
                    found = True
            if not found:
                out.append((aux, func_text, planned))
    # de-dup preserving order
    seen = set()
    dedup = []
    for row in out:
        if row[:2] not in seen:
            seen.add(row[:2])
            dedup.append(row)
    return dedup or list(DEFAULT_STANDARD)


# --- lint ------------------------------------------------------------------------------------

@dataclass
class LintItem:
    level: str      # "red" | "yellow" | "green" | "info"
    check: str
    detail: str
    raw: str = ""


def lint(d: Dump, standard: list[tuple[str, str, bool]] | None = None, expect_gps: bool | None = None) -> list[LintItem]:
    """Config lint + fleet-standard check."""
    items: list[LintItem] = []
    standard = standard or DEFAULT_STANDARD
    has_gps = d.has_gps if expect_gps is None else expect_gps

    fs = d.master.get("failsafe_procedure")
    if fs is None:
        items.append(LintItem("yellow", "failsafe_procedure", "not set in dump → firmware default (AUTO-LAND)", "set failsafe_procedure (absent)"))
    elif fs == "GPS-RESCUE":
        if has_gps:
            items.append(LintItem("green", "failsafe_procedure", "GPS-RESCUE with GPS feature on", f"set failsafe_procedure = {fs}"))
        else:
            items.append(LintItem("red", "failsafe_procedure", "GPS-RESCUE but `feature GPS` is not enabled", f"set failsafe_procedure = {fs}"))
    elif fs == "DROP":
        items.append(LintItem("yellow" if has_gps else "green", "failsafe_procedure", "DROP" + (" — GPS quad: consider GPS-RESCUE" if has_gps else ""), f"set failsafe_procedure = {fs}"))
    else:
        items.append(LintItem("yellow", "failsafe_procedure", fs, f"set failsafe_procedure = {fs}"))

    if has_gps:
        sats = d.master.get("gps_rescue_min_sats")
        enough = sats is None or (sats.isascii() and sats.isdigit() and int(sats[:6]) >= 6)   # dumps are untrusted text
        items.append(LintItem("green" if enough else "yellow", "gps_rescue_min_sats",
                              f"{sats or 'default (8)'}", f"set gps_rescue_min_sats = {sats}" if sats else "(default)"))
        if d.master.get("gps_ublox_use_galileo") == "ON":
            items.append(LintItem("green", "gps_ublox_use_galileo", "Galileo ON (fleet common)", "set gps_ublox_use_galileo = ON"))
        else:
            items.append(LintItem("yellow", "gps_ublox_use_galileo", "Galileo not enabled (fleet common: ON)", "(default OFF)"))
        if not d.find_mode("GPS RESCUE"):
            items.append(LintItem("info", "GPS RESCUE switch", "no GPS RESCUE mode on a switch (planned AUX8)", ""))

    if "RX_LOST" in d.beacons:
        items.append(LintItem("green", "beacon RX_LOST", "DShot beacon on RX loss", "beacon RX_LOST"))
    else:
        items.append(LintItem("yellow", "beacon RX_LOST", "no RX_LOST beacon (fleet common)", "(absent)"))

    bidir = d.master.get("dshot_bidir", "OFF")
    if bidir == "ON":
        poles = d.master.get("motor_poles")
        harm = d.master.get("rpm_filter_harmonics")
        if harm == "0":
            items.append(LintItem("yellow", "RPM filter", "bidir DShot ON but rpm_filter_harmonics = 0", "set rpm_filter_harmonics = 0"))
        else:
            items.append(LintItem("green", "bidir DShot + RPM filter", f"ON, harmonics {harm or 'default (3)'}, motor_poles {poles or 'default (14)'}", "set dshot_bidir = ON"))
        items.append(LintItem("info", "motor_poles", f"{poles or 'default (14)'} — verify against the motors' magnet count", f"set motor_poles = {poles}" if poles else "(default 14)"))
    else:
        items.append(LintItem("yellow", "bidir DShot", "OFF — RPM filter unavailable", "set dshot_bidir = OFF"))

    sa = d.master.get("small_angle")
    if sa == "180":
        items.append(LintItem("green", "small_angle", "180 (arm at any angle / turtle)", "set small_angle = 180"))
    else:
        items.append(LintItem("yellow", "small_angle", f"{sa or 'default (25)'} — arming blocked when tilted", f"set small_angle = {sa}" if sa else "(default)"))

    if d.find_mode("ARM"):
        a = d.find_mode("ARM")[0]
        items.append(LintItem("green", "ARM", f"on {a.aux} {a.low}-{a.high}", a.raw))
    else:
        items.append(LintItem("red", "ARM", "no ARM mode on any switch", "(absent)"))
    if d.find_mode("PREARM"):
        a = d.find_mode("PREARM")[0]
        items.append(LintItem("green", "PREARM", f"on {a.aux} {a.low}-{a.high}", a.raw))
    else:
        items.append(LintItem("yellow", "PREARM", "no PREARM switch", "(absent)"))
    if not d.find_mode("BEEPER"):
        items.append(LintItem("yellow", "BEEPER", "no beeper switch", "(absent)"))
    if d.master.get("crashflip_rate", "0") == "0":
        items.append(LintItem("info", "crashflip_rate", "0 (fleet common: 15)", "(default 0)"))

    items.extend(switch_drift(d, standard))
    return items


def switch_drift(d: Dump, standard: list[tuple[str, str, bool]]) -> list[LintItem]:
    """Compare decoded aux/adjrange lines with the fleet standard.  Flag any function on a
    different AUX than the standard says; missing *planned* functions are info only."""
    items: list[LintItem] = []
    actual: dict[str, set[str]] = {}
    for a in d.aux:
        actual.setdefault(a.mode_name, set()).add(a.aux)
    for r in d.adjranges:
        if r.function_name == "RATE_PROFILE":
            actual.setdefault("RATE_PROFILE", set()).add(r.aux)
    expected: dict[str, tuple[str, bool]] = {fn: (aux, planned) for aux, fn, planned in standard}
    for fn, (aux, planned) in expected.items():
        where = actual.get(fn)
        if not where:
            if planned:
                items.append(LintItem("info", f"switch {fn}", f"not configured (planned on {aux})", ""))
            else:
                items.append(LintItem("yellow", f"switch {fn}", f"missing — fleet standard puts it on {aux}", ""))
        elif aux not in where:
            items.append(LintItem("red", f"switch drift: {fn}", f"on {', '.join(sorted(where))} but fleet standard is {aux}", ""))
        else:
            items.append(LintItem("green", f"switch {fn}", f"on {aux} as standard", ""))
    # anything on a standard AUX that the standard does not list there
    std_by_aux: dict[str, set[str]] = {}
    for aux, fn, _ in standard:
        std_by_aux.setdefault(aux, set()).add(fn)
    for fn, auxes in actual.items():
        for aux in auxes:
            if aux in std_by_aux and fn not in std_by_aux[aux] and fn not in expected:
                items.append(LintItem("yellow", f"switch drift: {fn}", f"on {aux}, which the fleet standard reserves for {', '.join(sorted(std_by_aux[aux]))}", ""))
    return items


def drift_flags(items: list[LintItem]) -> list[LintItem]:
    return [i for i in items if i.check.startswith("switch drift")]


# --- remap / restore helper -----------------------------------------------------------------

FUNCTION_GROUPS = {
    # UI key -> set of serial function names moved together
    "rx": {"RX_SERIAL"},
    "msp": {"MSP", "VTX_MSP"},
    "gps": {"GPS"},
    "esc": {"ESC_SENSOR"},
    "blackbox": {"BLACKBOX"},
    "vtx": {"VTX_SMARTAUDIO", "VTX_TRAMP"},
    "telemetry": {"TELEMETRY_SMARTPORT", "TELEMETRY_FRSKY_HUB", "TELEMETRY_HOTT", "TELEMETRY_LTM",
                  "TELEMETRY_MAVLINK", "TELEMETRY_IBUS"},
}
_NAME_TO_BIT = {v: k for k, v in SERIAL_FUNCTIONS.items()}


@dataclass
class RemapResult:
    text: str
    serial_lines: list[str]
    warnings: list[str]
    dropped: list[str]
    kept: int


def remap(dump_text: str, target_board: str, target_uarts: list[str], assign: dict[str, str],
          source_board: str | None = None) -> RemapResult:
    """Produce a CLI paste file for a new board.  Read-only generator.

    `target_uarts`: e.g. ["UART1", ..., "UART6"].  `assign`: group -> "UART2" (groups from
    FUNCTION_GROUPS).  Functions in groups that are not assigned stay on their original UART when
    the target has it, else they are dropped with a warning.
    """
    d = parse_dump(dump_text)
    warnings: list[str] = []
    dropped: list[str] = []
    target_uarts = [u.upper().strip() for u in target_uarts if u.strip()]

    # 1. serial remap
    new_ports: dict[str, SerialPort] = {}
    group_of = {fn: g for g, fns in FUNCTION_GROUPS.items() for fn in fns}

    def port_for(uart: str, src: SerialPort) -> SerialPort:
        if uart not in new_ports:
            new_ports[uart] = SerialPort(uart, 0, src.msp_baud, src.gps_baud, src.telemetry_baud, src.blackbox_baud)
        return new_ports[uart]

    for sp in d.serial:
        for fn in sp.functions:
            if fn == "none" or fn.startswith("unknown"):
                if fn != "none":
                    warnings.append(f"{sp.port}: unknown function bits {fn} dropped")
                continue
            g = group_of.get(fn)
            dest = assign.get(g) if g else None
            if dest:
                dest = dest.upper()
                if dest not in target_uarts:
                    warnings.append(f"{fn}: chosen {dest} is not in the target's UART list ({', '.join(target_uarts)})")
                p = port_for(dest, sp)
                p.mask |= _NAME_TO_BIT[fn]
            elif sp.port in target_uarts:
                p = port_for(sp.port, sp)
                p.mask |= _NAME_TO_BIT[fn]
                warnings.append(f"{fn} kept on {sp.port} (not remapped) — check the new board's pads")
            else:
                dropped.append(f"{fn} was on {sp.port}, which the target lacks; assign it or wire it manually")
    # baud columns: take the dump's values for the function's original port (done via port_for)
    serial_lines = [new_ports[u].line() for u in sorted(new_ports, key=_uart_sort_key)]

    # 2. walk the dump body and rebuild
    out: list[str] = []
    src_board = source_board or d.board_name or "?"
    out.append(f"# fleet-app restore/remap: {src_board} -> {target_board}")
    out.append(f"# source firmware: {d.version or '?'} ({d.mcu or '?'}); review every WARNING before pasting.")
    out.append("# Paste into the Betaflight CLI of the NEW board, review the diff, then type `save` yourself.")
    out.append("batch start")
    out.append("")
    kept = 0
    body = dump_text.split("# diff all", 1)[1] if "# diff all" in dump_text else dump_text
    serial_emitted = False
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        if line.startswith(RESOURCE_LIKE):
            dropped.append(line)
            continue
        if line in ("batch start", "batch end", "save", "defaults nosave") or line.startswith("defaults"):
            continue
        if line.startswith("serial "):
            if not serial_emitted:
                out.extend(serial_lines)
                serial_emitted = True
            continue
        if line.startswith("set "):
            k = line[4:].split("=")[0].strip()
            if k in BOARD_SPECIFIC_SET:
                dropped.append(line)
                warnings.append(f"board-specific `{k}` dropped — redo on the new board")
                continue
            if k.endswith("_uart") or k.endswith("_port"):
                warnings.append(f"`{line}` references a port by name; re-check for {target_board}")
        out.append(line)
        kept += 1
    if not serial_emitted and serial_lines:
        out.extend(serial_lines)
    if d.master.get("motor_output_reordering"):
        warnings.append("motor_output_reordering dropped — redo motor order props-off")
    warnings.append("acc_calibration dropped — recalibrate the accelerometer on the new board")
    if d.mcu and target_board and d.board_name and d.board_name.upper() != target_board.upper():
        warnings.append(f"Firmware target differs ({d.board_name} → {target_board}); settings the new target lacks will be rejected by the CLI and listed as `###ERROR`.")
    out.append("")
    out.append("batch end")
    out.append("# save   <- type it yourself after reviewing")
    return RemapResult("\n".join(out) + "\n", serial_lines, _dedup(warnings), dropped, kept)


def _uart_sort_key(u: str):
    m = re.search(r"(\d{1,6})", u)   # bounded: port names come from untrusted dump text
    return (0 if u.startswith("UART") else 1, int(m.group(1)) if m else 0, u)


def _dedup(xs: list[str]) -> list[str]:
    seen = set()
    out = []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


# --- ports / wiring map -----------------------------------------------------------------------

def port_map(d: Dump, note_ports: dict[str, str] | None = None) -> list[dict]:
    """UART -> functions (from dump) + note text (from the note's ## Ports bullets)."""
    note_ports = note_ports or {}
    rows = []
    seen = set()
    for sp in d.serial:
        seen.add(sp.port.upper())
        rows.append({"port": sp.port, "functions": sp.functions, "mask": sp.mask,
                     "note": note_ports.get(sp.port.upper(), ""), "verified": sp.verified,
                     "bauds": f"MSP {sp.msp_baud} · GPS {sp.gps_baud} · TEL {sp.telemetry_baud} · BB {sp.blackbox_baud}"})
    for port, note in note_ports.items():
        if port.upper() not in seen:
            rows.append({"port": port, "functions": [], "mask": None, "note": note, "verified": True, "bauds": ""})
    rows.sort(key=lambda r: _uart_sort_key(r["port"].upper()))
    return rows
