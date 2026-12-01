"""Subprocess runner for an optional host snapshot command (FLEET_TOOL) + USB presence.

The app never talks to the flight controller itself. When FLEET_TOOL names an executable, the
Snapshot page can run `<tool> snapshot [--note TEXT] [--port /dev/ttyACM0]` with a timeout
(default 90 s) and stream its stdout to the page via polling. Unset (the default) the button is
hidden; Web Serial and paste import need no host tool.

Expected stdout of the tool, parsed by `Job.parsed()`:
    <drone-key> (<craft name>) saved <path>
    first snapshot | <N> line(s) changed
    - <removed config line>
    + <added config line>
or  <drone-key>: no config change since <file>
"""
from __future__ import annotations

import glob
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


# The only values ever passed after --port: a USB serial device node.
PORT_RE = re.compile(r"/dev/tty(ACM|USB)\d{1,3}")


def usb_ports() -> list[str]:
    """Presence of /dev/ttyACM* (directory listing only; the device is never opened)."""
    return sorted(glob.glob("/dev/ttyACM*"))


@dataclass
class Job:
    id: str
    cmd: list[str]
    started: float = field(default_factory=time.time)
    finished: float | None = None
    lines: list[str] = field(default_factory=list)
    returncode: int | None = None
    timed_out: bool = False
    error: str | None = None

    @property
    def done(self) -> bool:
        return self.finished is not None

    @property
    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started

    @property
    def output(self) -> str:
        return "\n".join(self.lines)

    def parsed(self) -> dict:
        """Extract detected drone, saved file, summary and changed lines from the tool's output
        (format in the module docstring)."""
        info: dict = {"drone": None, "craft": None, "saved": None, "summary": None, "changes": [], "message": None}
        for l in self.lines:
            m = re.match(r"^(\S+) \((.*?)\) saved (.+)$", l)
            if m:
                info["drone"], info["craft"], info["saved"] = m.group(1), m.group(2), m.group(3)
                continue
            m = re.match(r"^(\S+): no config change since (.+)$", l)
            if m:
                info["drone"], info["summary"] = m.group(1), f"no config change since {m.group(2)}"
                continue
            if re.match(r"^[-+] ", l):
                info["changes"].append({"kind": l[0], "line": l[2:]})
                continue
            if re.match(r"^(first snapshot|\d+ line\(s\) changed)$", l):
                info["summary"] = l
                continue
            if l.strip():
                info["message"] = (info["message"] + "\n" + l) if info["message"] else l
        if self.timed_out:
            info["message"] = (info["message"] + "\n" if info["message"] else "") + f"timed out after {int(self.elapsed)} s — FC frozen/busy? replug the quad and retry"
        elif self.error:
            info["message"] = (info["message"] + "\n" if info["message"] else "") + self.error
        return info


class SnapshotRunner:
    def __init__(self, tool: Path | str | None, timeout: int = 90):
        self.tool = Path(tool).expanduser() if tool else None
        self.timeout = timeout
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    @property
    def tool_ok(self) -> bool:
        return self.tool is not None and self.tool.is_file() and os.access(self.tool, os.X_OK)

    def running(self) -> Job | None:
        for j in self.jobs.values():
            if not j.done:
                return j
        return None

    def start(self, note: str = "", port: str | None = None) -> Job:
        if self.tool is None:
            raise ValueError("no snapshot tool configured (FLEET_TOOL)")
        if port and not PORT_RE.fullmatch(port):
            raise ValueError("port must be a USB serial device such as /dev/ttyACM0")
        note = " ".join(note.split())[:300]   # one line, bounded; passed as a single argv element, never a shell
        with self._lock:
            if (j := self.running()) is not None:
                return j
            cmd = [str(self.tool), "snapshot"]
            if note:
                cmd += ["--note", note]
            if port:
                cmd += ["--port", port]
            job = Job(uuid.uuid4().hex[:12], cmd)
            self.jobs[job.id] = job
            # keep memory bounded
            for old in sorted(self.jobs.values(), key=lambda x: x.started)[:-10]:
                if old.done:
                    self.jobs.pop(old.id, None)
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def _run(self, job: Job) -> None:
        try:
            proc = subprocess.Popen(job.cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    bufsize=1, start_new_session=True)
        except OSError as e:
            job.error = f"cannot run {job.cmd[0]}: {e}"
            job.returncode = -1
            job.finished = time.time()
            return
        deadline = job.started + self.timeout

        def reader():
            assert proc.stdout is not None
            for line in proc.stdout:
                job.lines.append(line.rstrip("\n"))

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if time.time() > deadline:
                job.timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    time.sleep(0.5)
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
                break
            time.sleep(0.1)
        t.join(timeout=2)
        job.returncode = proc.returncode
        job.finished = time.time()

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def wait(self, job: Job, timeout: float = 120) -> Job:
        end = time.time() + timeout
        while not job.done and time.time() < end:
            time.sleep(0.05)
        return job
