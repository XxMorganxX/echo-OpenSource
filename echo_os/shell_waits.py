"""Finds sessions and workflow agents that are held up by a shell command.

A transcript shows a Bash call the moment it is made and its result when it ends, so a call without a
result is either running or still waiting for your approval. Only a running one has a shell process
under the Claude process, so the two are told apart by looking for that shell; its start time also
keeps the wait for your approval out of the count.

Commands started with `run_in_background` get a result at once, so they never count: the session isn't
held up by them, and a dev server left running would otherwise read as an endless wait.
"""

from __future__ import annotations

import subprocess
import threading
from functools import lru_cache
from pathlib import Path
from typing import Callable

from echo_os.transcript import PendingCall, pending_calls

SHELL_TOOL = "Bash"
SHELL_NAMES = {"sh", "bash", "zsh", "fish", "dash"}
PS_TIMEOUT_SECONDS = 3
MAX_CACHED_TRANSCRIPTS = 500
# `ps` counts whole seconds, and the call is written to the transcript around when its shell starts.
START_TOLERANCE_SECONDS = 2


class ShellWaits:
    def __init__(self, *, min_seconds: float,
                 shell_starts: Callable[[int, float], list[float]] | None = None):
        self._min_seconds = min_seconds
        self._shell_starts = shell_starts or running_shell_starts
        self._lock = threading.Lock()
        # Idle sessions' transcripts don't change, so each is parsed again only when it does.
        self._cache: dict[str, tuple[tuple, list[PendingCall]]] = {}

    def current(self, transcript_path: Path | str, *, pid: int | None, now: float) -> dict | None:
        """The command this session or agent is waiting on, when it has run for at least `min_seconds`:
        {"since": epoch seconds, "command": what it is}. `pid` is the Claude process it runs under."""
        calls = [call for call in self._pending(str(transcript_path))
                 if call.tool == SHELL_TOOL and now - call.started_at >= self._min_seconds]
        if not calls:
            return None
        call = min(calls, key=lambda c: c.started_at)
        since = call.started_at
        if pid is not None:
            starts = [start for start in self._shell_starts(pid, now) if start >= since - START_TOLERANCE_SECONDS]
            if not starts:
                return None
            since = max(since, min(starts))
        return {"since": since, "command": call.summary} if now - since >= self._min_seconds else None

    def _pending(self, path: str) -> list[PendingCall]:
        if not path:
            return []
        try:
            stat = Path(path).stat()
        except OSError:
            return []
        version = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._cache.get(path)
            if cached is None or cached[0] != version:
                if len(self._cache) >= MAX_CACHED_TRANSCRIPTS:
                    self._cache.clear()
                cached = self._cache[path] = (version, pending_calls(path))
            return cached[1]


def running_shell_starts(pid: int, now: float) -> list[float]:
    """Start times of the shells running a command directly under this process."""
    return parse_shell_starts(_process_listing(now), pid=pid, now=now)


@lru_cache(maxsize=1)
def _process_listing(now: float) -> str:
    """Kept for one `now`, so a panel refresh runs `ps` once however many agents are waiting."""
    try:
        return subprocess.run(["ps", "-axo", "ppid=,etime=,command="], capture_output=True, text=True,
                              errors="replace", timeout=PS_TIMEOUT_SECONDS).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def parse_shell_starts(listing: str, *, pid: int, now: float) -> list[float]:
    starts = []
    for line in listing.splitlines():
        fields = line.split(None, 4)
        if len(fields) < 4 or fields[0] != str(pid):
            continue
        if Path(fields[2]).name in SHELL_NAMES and fields[3] == "-c":
            starts.append(now - _elapsed_seconds(fields[1]))
    return starts


def _elapsed_seconds(etime: str) -> int:
    """`ps` elapsed time, [[days-]hours:]minutes:seconds."""
    days, _, clock = etime.rpartition("-")
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return int(days or 0) * 86400 + seconds
