"""Progress of dynamic workflow runs (Claude Code's Workflow tool, "ultracode"), read from its own files.

Claude Code keeps each run next to the session's transcript, in a folder named after the session:

    workflows/scripts/<name>-<run-id>.js           the script; its `meta` literal declares the phases
    subagents/workflows/<run-id>/journal.jsonl     one line per agent started, finished or failed
    subagents/workflows/<run-id>/agent-<id>.jsonl  created when that agent starts
    workflows/<run-id>.json                        the summary, written only when the run ends

The journal has no timestamps, so times come from file creation. A script decides as it runs how many
agents to start, so there is no true percentage: progress is agents finished out of those started so far.
These files are internal to Claude Code; anything missing or unreadable is left out, never an error.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from echo_os.sessions import Session

RUNNING = "running"
AGENT_FINISHED_TYPES = ("result", "failed")
JS_STRING = r"""(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|`([^`]*)`)"""
PHASES_PATTERN = re.compile(r"\bphases:\s*\[(.*?)\s*\],?\s*\}", re.S)
TITLE_PATTERN = re.compile(r"\btitle:\s*" + JS_STRING)
DESCRIPTION_PATTERN = re.compile(r"\bdescription:\s*" + JS_STRING)


@dataclass(frozen=True)
class RunFiles:
    run_id: str
    run_dir: Path
    journal: Path
    summary: Path
    scripts_dir: Path


class WorkflowTracker:
    def __init__(self, *, finished_visible_seconds: float):
        self._finished_visible_seconds = finished_visible_seconds
        self._lock = threading.Lock()  # the panel and a browser tab can ask at the same time
        # Journals hold every agent's full result, so each is parsed again only after it changes.
        self._cache: dict[Path, tuple[tuple, dict]] = {}

    def runs(self, sessions: list[Session], *, now: float) -> list[dict]:
        """The given sessions' running workflows, oldest first, then the ones that just finished."""
        found, seen = [], set()
        with self._lock:
            for session in sessions:
                for files in _run_files(session):
                    try:
                        run = self._run(files, session, now=now)
                    except OSError:  # removed while we were reading it
                        continue
                    if run is not None:
                        seen.add(files.run_dir)
                        found.append({**run, "session_id": session.session_id, "call_sign": session.call_sign,
                                      "project": session.project, "color": session.color})
            self._cache = {path: entry for path, entry in self._cache.items() if path in seen}
        running = sorted((r for r in found if r["status"] == RUNNING), key=lambda r: r["started_at"])
        finished = sorted((r for r in found if r["status"] != RUNNING), key=lambda r: -r["finished_at"])
        return running + finished

    def _run(self, files: RunFiles, session: Session, *, now: float) -> dict | None:
        journal_stat = files.journal.stat()
        try:
            ended_at = files.summary.stat().st_mtime
        except FileNotFoundError:
            ended_at = None
        if ended_at is not None and ended_at < journal_stat.st_mtime:
            ended_at = None  # a resumed run: the summary is from before it was resumed
        if ended_at is not None and now - ended_at > self._finished_visible_seconds:
            return None
        if ended_at is None and _last_activity(files.run_dir) < session.started_at:
            return None  # its process died with the session's earlier life, so it will never finish

        version = (journal_stat.st_mtime_ns, journal_stat.st_size, ended_at)
        cached = self._cache.get(files.run_dir)
        if cached is None or cached[0] != version:
            cached = (version, _read_run(files, started_at=journal_stat.st_birthtime,
                                         changed_at=journal_stat.st_mtime, ended_at=ended_at))
            self._cache[files.run_dir] = cached
        return cached[1]


def _run_files(session: Session) -> list[RunFiles]:
    if not session.transcript_path:
        return []
    session_dir = Path(session.transcript_path).with_suffix("")
    return [
        RunFiles(run_id=journal.parent.name, run_dir=journal.parent, journal=journal,
                 summary=session_dir / "workflows" / f"{journal.parent.name}.json",
                 scripts_dir=session_dir / "workflows" / "scripts")
        for journal in session_dir.glob("subagents/workflows/*/journal.jsonl")
    ]


def _last_activity(run_dir: Path) -> float:
    return max(path.stat().st_mtime for path in run_dir.iterdir())


def _read_run(files: RunFiles, *, started_at: float, changed_at: float, ended_at: float | None) -> dict:
    name, description, phase_titles = _read_script(files)
    # A retried agent is started again under a new id but keeps its key, so agents are counted by key.
    agents: dict[str, dict] = {}
    finished_keys = set()
    for entry in _json_lines(files.journal):
        if entry.get("type") == "started":
            agents[str(entry.get("key"))] = entry
        elif entry.get("type") in AGENT_FINISHED_TYPES:
            finished_keys.add(str(entry.get("key")))

    phases = {title: {"title": title, "done": 0, "started": 0} for title in phase_titles}
    for key, agent in agents.items():
        title = agent.get("phase")
        if title:
            phase = phases.setdefault(title, {"title": title, "done": 0, "started": 0})
            phase["started"] += 1
            phase["done"] += key in finished_keys
    run = {
        "run_id": files.run_id, "name": name, "description": description, "status": RUNNING,
        "started_at": started_at, "finished_at": None, "duration_seconds": None,
        "agents_done": sum(key in finished_keys for key in agents), "agents_started": len(agents),
        "phases": list(phases.values()),
        "running": [
            _running_agent(agent, transcript=files.run_dir / f"agent-{agent.get('agentId')}.jsonl", fallback=changed_at)
            for key, agent in agents.items() if key not in finished_keys
        ],
    }
    if ended_at is not None:
        summary = _json_object(files.summary)
        duration_ms = summary.get("durationMs")
        run.update(
            status=summary.get("status") or "completed", finished_at=ended_at, running=[],
            duration_seconds=duration_ms / 1000 if duration_ms is not None else ended_at - started_at,
            agents_started=summary.get("agentCount", run["agents_started"]),
        )
    return run


def _running_agent(agent: dict, *, transcript: Path, fallback: float) -> dict:
    return {"label": agent.get("label") or "agent", "phase": agent.get("phase") or "",
            "started_at": _created_at(transcript, fallback=fallback), "transcript_path": str(transcript)}


def _read_script(files: RunFiles) -> tuple[str, str, list[str]]:
    """The run's name, description and declared phase titles."""
    suffix = f"-{files.run_id}.js"
    script = next(files.scripts_dir.glob(f"*{suffix}"), None)
    if script is None:
        return files.run_id, "", []
    source = script.read_text(encoding="utf-8", errors="replace")
    description = DESCRIPTION_PATTERN.search(source)
    phases = PHASES_PATTERN.search(source)
    titles = [_js_string(match) for match in TITLE_PATTERN.finditer(phases.group(1))] if phases else []
    return script.name.removesuffix(suffix), _js_string(description) if description else "", titles


def _js_string(match: re.Match) -> str:
    literal = next((group for group in match.groups() if group is not None), "")
    return re.sub(r"\\(.)", r"\1", literal)


def _created_at(path: Path, *, fallback: float) -> float:
    try:
        return path.stat().st_birthtime
    except FileNotFoundError:
        return fallback


def _json_lines(path: Path) -> list[dict]:
    entries = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue  # the last line may still be being written
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _json_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}
