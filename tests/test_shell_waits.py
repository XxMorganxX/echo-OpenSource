from conftest import T0, human, tool_result

from echo_os.shell_waits import ShellWaits, parse_shell_starts

START = T0.timestamp()


def bash(seconds, tool_id="t", name="Bash", **tool_input):
    entry = human("", seconds)
    return {**entry, "type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tool_id, "name": name, "input": {"command": "npm test", **tool_input}}]}}


def wait(path, now, shells=(START,), pid=42, min_seconds=15):
    waits = ShellWaits(min_seconds=min_seconds, shell_starts=lambda pid, now: list(shells))
    return waits.current(path, pid=pid, now=now)


def test_a_command_running_past_the_threshold_is_reported_with_its_start(write_transcript):
    path = write_transcript([human("go", -5), bash(0, description="Run the tests")])
    assert wait(path, START + 40) == {"since": START, "command": "Run the tests"}


def test_a_command_without_a_description_shows_its_first_line(write_transcript):
    path = write_transcript([bash(0, command="npm test\nnpm run lint")])
    assert wait(path, START + 40)["command"] == "npm test"


def test_a_command_under_the_threshold_is_not_reported(write_transcript):
    assert wait(write_transcript([bash(0)]), START + 14) is None


def test_a_finished_command_is_not_reported(write_transcript):
    assert wait(write_transcript([bash(0), tool_result(5)]), START + 40) is None


def test_another_slow_tool_is_not_a_shell_wait(write_transcript):
    assert wait(write_transcript([bash(0, name="WebFetch")]), START + 40) is None


def test_a_command_waiting_for_your_approval_is_not_reported(write_transcript):
    path = write_transcript([bash(0)])
    assert wait(path, START + 40, shells=[]) is None
    assert wait(path, START + 40, shells=[START - 3600]) is None  # an MCP server's shell, there all along


def test_time_spent_waiting_for_approval_does_not_count(write_transcript):
    path = write_transcript([bash(0)])
    assert wait(path, START + 100, shells=[START + 60])["since"] == START + 60
    assert wait(path, START + 70, shells=[START + 60]) is None


def test_the_longest_of_several_commands_is_reported(write_transcript):
    path = write_transcript([bash(0, "a", description="slow"), bash(1, "b", description="other")])
    assert wait(path, START + 40, shells=[START, START + 1])["command"] == "slow"


def test_without_a_process_id_the_transcript_is_trusted(write_transcript):
    assert wait(write_transcript([bash(0)]), START + 40, shells=[], pid=None)["since"] == START


def test_a_missing_transcript_reports_nothing(tmp_path):
    assert wait(tmp_path / "gone.jsonl", START + 40) is None
    assert wait("", START + 40) is None


def test_the_end_of_a_command_is_noticed(write_transcript):
    waits = ShellWaits(min_seconds=15, shell_starts=lambda pid, now: [START])
    path = write_transcript([bash(0)])
    assert waits.current(path, pid=42, now=START + 40)
    write_transcript([bash(0), tool_result(41)])
    assert waits.current(path, pid=42, now=START + 42) is None


def test_only_shells_running_a_command_directly_under_the_session_count():
    listing = ("  42    01:15 /bin/zsh -c source ~/snapshot.sh && eval 'npm test'\n"
               "  42 01-02:00:00 /bin/bash -c exec server\n"
               "  42    00:10 caffeinate -i -t 300\n"
               "  42    00:20 /usr/bin/ssh -T host\n"
               "  42    00:30 -zsh\n"
               "   7    00:40 /bin/zsh -c other session\n")
    assert parse_shell_starts(listing, pid=42, now=1_000_000) == [1_000_000 - 75, 1_000_000 - 93_600]
