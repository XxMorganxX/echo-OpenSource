import json
import os

import pytest

from echo_os.sessions import Session
from echo_os.workflows import WorkflowTracker

NOW = 10_000.0
SCRIPT = """export const meta = {
  name: 'review-changes',
  description: 'Review the diff, then verify [each] finding',
  phases: [
    { title: 'Review', detail: 'one per file [src]' },
    { title: "Verify" },
    { title: 'Fix' },
  ],
}
phase('Review')
"""


def started(key, label, phase, agent=None):
    return {"type": "started", "key": key, "agentId": agent or f"a{key}", "label": label, "phase": phase}


def finished(key, kind="result"):
    return {"type": kind, "key": key, "agentId": f"a{key}", "result": "ok"}


class ClaudeFiles:
    """Writes the files Claude Code keeps next to a session's transcript."""

    def __init__(self, root):
        self.root = root

    def session(self, session_id="s1", started_at=0.0, **extra):
        return Session(session_id=session_id, call_sign="Alpha", project="app", cwd="/x/app", pid=1, status="idle",
                       started_at=started_at, last_event_at=0, color=2,
                       transcript_path=str(self.root / f"{session_id}.jsonl"), **extra)

    def journal(self, entries, run="wf_1", session_id="s1", script=SCRIPT, modified_at=NOW - 5):
        scripts = self.root / session_id / "workflows" / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / f"review-changes-{run}.js").write_text(script)
        run_dir = self.root / session_id / "subagents" / "workflows" / run
        run_dir.mkdir(parents=True, exist_ok=True)
        for entry in entries:
            if isinstance(entry, dict) and entry["type"] == "started":
                (run_dir / f"agent-{entry['agentId']}.jsonl").write_text("{}")
        path = run_dir / "journal.jsonl"
        path.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in [{"type": "launched"}, *entries]))
        for file in run_dir.iterdir():
            os.utime(file, (modified_at, modified_at))

    def summary(self, run="wf_1", session_id="s1", status="completed", ended_at=NOW - 5, agents=4):
        path = self.root / session_id / "workflows" / f"{run}.json"
        path.write_text(json.dumps({"runId": run, "status": status, "durationMs": 90_000, "agentCount": agents}))
        os.utime(path, (ended_at, ended_at))


@pytest.fixture
def files(tmp_path):
    return ClaudeFiles(tmp_path)


def runs(sessions, now=NOW):
    return WorkflowTracker(finished_visible_seconds=900).runs(sessions, now=now)


def test_a_running_workflow_reports_agents_and_phases(files):
    files.journal([started("1", "find:a", "Review"), started("2", "find:b", "Review"), finished("1"),
                   started("3", "check:a", "Verify")])
    (run,) = runs([files.session()])
    assert (run["name"], run["status"]) == ("review-changes", "running")
    assert run["description"] == "Review the diff, then verify [each] finding"
    assert (run["agents_done"], run["agents_started"]) == (1, 3)
    assert run["phases"] == [{"title": "Review", "done": 1, "started": 2}, {"title": "Verify", "done": 0, "started": 1},
                             {"title": "Fix", "done": 0, "started": 0}]
    assert [agent["label"] for agent in run["running"]] == ["find:b", "check:a"]
    assert all(agent["started_at"] > 0 for agent in run["running"])


def test_a_run_carries_its_session_identity(files):
    files.journal([])
    (run,) = runs([files.session()])
    assert (run["session_id"], run["call_sign"], run["project"], run["color"]) == ("s1", "Alpha", "app", 2)


def test_a_retried_agent_counts_once(files):
    files.journal([started("1", "gate", "Review", agent="first"), started("1", "gate", "Review", agent="second")])
    (run,) = runs([files.session()])
    assert run["agents_started"] == 1
    assert len(run["running"]) == 1


def test_an_agent_whose_file_is_not_there_yet_is_timed_from_its_journal_entry(files):
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 5)
    (files.root / "s1" / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl").unlink()
    assert runs([files.session()])[0]["running"][0]["started_at"] == NOW - 5


def test_a_failed_agent_is_no_longer_running(files):
    files.journal([started("1", "gate", "Review"), finished("1", kind="failed")])
    (run,) = runs([files.session()])
    assert (run["agents_done"], run["running"]) == (1, [])


def test_a_half_written_journal_line_is_ignored(files):
    files.journal([started("1", "gate", "Review"), '{"type":"resu'])
    (run,) = runs([files.session()])
    assert run["agents_started"] == 1


def test_phases_come_from_the_journal_when_the_script_declares_none(files):
    files.journal([started("1", "gate", "Surprise")], script="export const meta = { name: 'x' }")
    (run,) = runs([files.session()])
    assert run["phases"] == [{"title": "Surprise", "done": 0, "started": 1}]


def test_a_finished_run_uses_its_summary(files):
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 60)
    files.summary(ended_at=NOW - 60)
    (run,) = runs([files.session()])
    assert (run["status"], run["duration_seconds"], run["agents_started"]) == ("completed", 90, 4)
    assert (run["finished_at"], run["running"]) == (NOW - 60, [])


def test_a_killed_run_says_so(files):
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 60)
    files.summary(status="killed")
    assert runs([files.session()])[0]["status"] == "killed"


def test_a_finished_run_leaves_the_list_after_a_while(files):
    files.journal([], modified_at=NOW - 901)
    files.summary(ended_at=NOW - 901)
    assert runs([files.session()]) == []


def test_a_resumed_run_is_running_despite_its_old_summary(files):
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 5)
    files.summary(status="killed", ended_at=NOW - 500)
    assert runs([files.session()])[0]["status"] == "running"


def test_a_run_left_over_from_before_the_session_was_resumed_is_hidden(files):
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 500)
    assert runs([files.session(started_at=NOW - 100)]) == []


def test_progress_is_picked_up_between_calls(files):
    tracker = WorkflowTracker(finished_visible_seconds=900)
    files.journal([started("1", "gate", "Review")], modified_at=NOW - 9)
    assert tracker.runs([files.session()], now=NOW)[0]["agents_done"] == 0
    files.journal([started("1", "gate", "Review"), finished("1")], modified_at=NOW - 3)
    assert tracker.runs([files.session()], now=NOW)[0]["agents_done"] == 1


def test_running_workflows_are_listed_before_finished_ones(files):
    files.journal([], run="wf_done", modified_at=NOW - 60)
    files.summary(run="wf_done")
    files.journal([], run="wf_live")
    assert [run["run_id"] for run in runs([files.session()])] == ["wf_live", "wf_done"]


def test_sessions_without_workflows_or_a_known_transcript_report_none(files):
    unknown = files.session("s2")
    unknown.transcript_path = ""
    assert runs([files.session(), unknown]) == []
