# echo-OS — spec

**Status:** v1, 2026-10-16.

## What it is

When a Claude Code session on this Mac finishes a **long** turn, echo-OS reads the turn, writes a
one- to two-line headline with a small fast model, and speaks it aloud, prefixed by the project
folder and the session's phonetic call sign within that project: *"billing svc, Alpha. The billing
refactor is done and all 42 tests pass."*

One background process watches every Claude Code session on the machine. A tiny menu bar app shows
the sessions, the recent echoes, and lets you edit the headline system prompt and mute speech.

## Architecture

```
Claude Code session (any)                     echo-OS daemon (one launchd agent)
  hooks: SessionStart ─┐                     ┌─ HTTP server 127.0.0.1:8431
         UserPromptSubmit                    │    /api/hook  ← hook events
         Stop          ├─ hooks/echo-hook.sh ─┤    /api/*     ← menu bar panel / browser
         SessionEnd   ─┘   (curl, ≤1 s, never blocks)
                                             ├─ SessionRegistry   call signs, status, liveness
                                             ├─ EchoWorker (one queue, one job at a time)
                                             │    transcript → TurnDigest → long-horizon gate
                                             │    → KB relevance agent (your MCP KB, optional)
                                             │    → headline agent → history
                                             ├─ Announcer (one queue: popup + speech, one at a time)
                                             └─ menu bar status item + WKWebView panel + popups
```

Python 3.13, a PyObjC menu bar app with a borderless floating `WKWebView` panel, the panel's HTML/JS
served by an embedded stdlib `ThreadingHTTPServer` that also exposes a JSON API, one per-user launchd
agent, and a bash control script. If `~/.config/background-systems/registry/` exists, install also
writes Daemon Deck registry manifests (a menu bar index of background jobs); otherwise that step is skipped.

### "One background session"

Interpreted as one monitoring process for the whole machine (not one per Claude session). Each
headline is a short-lived headless `claude -p` call made by that process, serialized through a single
queue. A persistent stream-json Claude session was rejected: its context grows with every echo,
summaries could bleed between sessions, and it needs reset logic, all to save ~1 s of CLI startup.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Hooks forward raw JSON to the daemon over HTTP with `curl -m 1`; failures are swallowed. | A hook must never slow or break a user's session. If the daemon is down, echoes are simply missed. |
| D2 | Long-horizon gate: turn wall-clock ≥ `MIN_TURN_SECONDS` (180) **and** tool calls ≥ `MIN_TOOL_CALLS` (5). | Duration is what "I walked away" means; the tool floor screens out long thinking-only answers. Both in `settings.py`. |
| D3 | Turn boundaries come from the transcript: the turn starts at the first human prompt after the previous `turn_duration`/`stop_hook_summary` record. Markers after the turn's last message are ignored, and messages typed mid-turn (`queued_command` attachments) join the ask. | Survives daemon restarts. Claude Code writes the current turn's own markers moments after the Stop hook, so they are usually present by the time the transcript is read and must not be taken as a turn boundary. |
| D4 | Headless calls run `claude -p` with `--system-prompt`, `--tools ""`, `--strict-mcp-config`, `disableAllHooks`, `--no-session-persistence`, and `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`. | Measured: the default context is 163k tokens ($0.16/call); stripped it is ~640 tokens ($0.001, ~3 s). Disabling hooks stops recursion and stops the user's own Stop hooks (notification sound) firing for background calls. |
| D5 | Call signs: NATO alphabet (Alpha, Bravo, Charlie…), counted per working directory: the first session in each directory is its Alpha, the next its Bravo. Lowest free name in that directory; freed when the session ends or its `CLAUDE_PID` dies; a resumed session gets its old name back if free there. Overflow → "Alpha 2". The spoken prefix is `SPOKEN_TEMPLATE` = project folder (hyphens and underscores read as spaces), then call sign, then the headline, filled in by code; the headline prompt tells the model not to repeat them. | Short, unambiguous when spoken, and stable per project ("web app, Alpha"). No model is trusted with naming. List lives in `settings.py`. "Alpha"/"Juliet" spellings because TTS reads them better than "Alfa"/"Juliett". |
| D6 | Only interactive sessions are tracked: `CLAUDE_CODE_ENTRYPOINT` (passed by the hook) in `cli`/`claude-desktop`. `sdk-cli` (headless `claude -p`, including echo-OS's own) is ignored. | Automation runs would otherwise claim call signs and chatter. |
| D7 | The headline system prompt is a Markdown file, `echo_os/agents/headline/system_prompt.md`, re-read on every echo. The panel edits it in place. | Editable without restart, and git-tracked so prompt edits are versioned. |
| D8 | The KB relevance agent is a separate headless call that sees only the tools named in your knowledge-base connection, with structured JSON output, a budget cap, and a timeout. It fails open: any error → no KB context. | Keeps the headline path alive when the KB is down or logged out. The agent decides relevance itself and is told to skip tools for generic turns. |
| D19 | Bring your own knowledge base. The connection lives in a local, gitignored `kb.json` (path override `ECHO_OS_KB_CONFIG`; template `kb.example.json`): an MCP server name, its Claude Code MCP config (http, sse or stdio), the tools the agent may call, a sentence on what the KB holds, and optional extra instructions that are appended to the system prompt. No `kb.json` → the KB agent is off. A non-MCP source can replace the agent by implementing `KnowledgeLookup.lookup(digest, project) -> KbLookup`. | The repo is public; whoever runs it supplies their own KB, and nothing about one person's KB (URL, tool names, how to read its results) ships in code. MCP covers most KBs with zero code; the protocol covers the rest. |
| D9 | Voice behind a `VoiceOutput` contract. Default `macos-say` (no setup); `openai` (gpt-4o-mini-tts → `afplay`) when selected and `OPENAI_API_KEY` is set. | TTS is the most likely provider to change. `say` works on day one. |
| D10 | Model behind a `HeadlessModel` contract; v1 implementation is Claude Code headless with `claude-haiku-5-5`. | The user asked for a background Claude Code session; the contract leaves room for a direct API call later. |
| D12 | Every voice message goes through one `Announcer` queue in the app: echoes, replays, `POST /api/speak` and `./echoctl say`. Mute is checked at play time. | Nothing ever talks over anything else, and other bots can join the same queue instead of calling a voice directly. |
| D13 | Each announcement shows a top-right popup card (native `NSPanel`, panel colors) at the moment its speech starts; cards stack, stay up for reading time (6–20 s). Clicking a card takes you to its session's terminal tab (see D19). Popups still show when muted. The footer shows KB usage for that echo: "KB · N notes" (used), "nothing relevant", "needs login", "unavailable" or "KB off", each with its own icon and color; `/api/speak` messages have none. | Lets you read what was said; muting turns echoes into read-only. A native window avoids Notification Center grouping and Focus modes. |
| D14 | The panel header has a KB light (green connected; amber needs login; red unreachable or tools failed; gray unknown/off). Sources: `claude mcp get <server>` at startup, every 5 min and on click (no model call, a few seconds), plus what every KB lookup sees. A server can connect yet fail to list its tools ("Connected · tools fetch failed"); that is a failure, not green, and a lookup whose KB tools never loaded reports "unavailable", never "not relevant". While the light shows needs-login, unreachable or tools-failed, echoes skip the lookup entirely. | An expired login or a broken KB server otherwise shows up only as quietly worse headlines. Seen live: a server whose tool listing timed out made every lookup wait 30 s and answer "not relevant". Skipping keeps echoes fast during an outage; the next healthy check resumes lookups. |
| D15 | The headline agent returns structured output: `headline` (spoken) plus `questions` and `suggestions` (shown as bullets on the popup and panel, never spoken). The headline answers a direct question first ("Yes, …") and points to the screen when there are items ("…two questions for you on screen"). Items come only from the agent's final response. | You hear the gist and read the details; questions don't get lost in speech. |
| D16 | Cards with questions or suggestions are sticky: no timer; they close on their ✕, when you send that session your next prompt (`UserPromptSubmit`), when it ends (`SessionEnd`), or 3 days after the echo (`NOTIFICATION_MAX_AGE_SECONDS`). Clicking a sticky card leaves it up. Plain cards still fade. | A question should stay in view until you've dealt with it; replying to the session is the natural "answered" signal. |
| D17 | Each working directory gets a color slot from the session registry: sessions in one directory share it, live directories never share one while any of the 8 is free, and the preferred slot is a hash of the path so a project usually keeps its color. Cards are tinted in it (fill, border, left stripe, call-sign pill); the panel colors call signs to match. The palette is `DIRECTORY_COLORS` in `settings.py`. Cards also show a speaking indicator (animated waveform while the voice plays, speaker-slash when muted; the announcer tells the popup when speech ends), a footer with turn length, tool count, finish time and KB status, and, on plain cards, a draining countdown bar. | Several projects echo into one corner; color tells them apart before reading. Hash-only colors would collide among 8 slots; allocation alone would reshuffle colors daily. |
| D18 | Popups are draggable: dragging any card moves the whole stack, and the drop is saved in `state/preferences.json` (`popup_anchor`) for every card after. A drop in a screen's upper half grows the stack down from its top edge; in the lower half, up from its bottom edge. Positions are clamped onto the screen; an anchor on a screen that's gone falls back to the default corner; dropping near the default corner restores it. A press that moves under 3 pt is still a click. | You choose where cards appear. Growing away from the nearer edge keeps a stack parked by the Dock on screen. |
| D19 | Clicking a popup takes you to its session: the announcement carries the session's Claude pid (from the hook's `CLAUDE_PID`); at click time `terminal_focus.py` walks up the process tree for the tty and the outermost `.app` ancestor. Terminal and iTerm2 select the exact tab by tty over AppleScript; other apps (VS Code, Ghostty, Warp, …) are only brought to the front. With no live session (`/api/speak`, a replay after it ended) or no app ancestor (tmux, screen), the click opens the panel. Plain cards still dismiss on click. | The card is about a session that wants you back; the panel is one more hop. Looking the tty up at click time keeps it current and adds nothing to the hook or saved state. The first use asks for macOS Automation permission. |
| D20 | A turn that a finished background task started (a top-level `<task-notification>` user entry, origin `task-notification`, written when a `run_in_background` command or background agent finishes while the session is idle) is never a human prompt. If it passes the long-horizon gate it is a normal echo whose ask names the task. If not, it gets a minimal silent card instead: call-sign pill and project, one ✓/✗ row per task (label from the notification's `<summary>`; failed, killed, stopped or a non-zero exit code is ✗), and the start of Claude's reply (`BACKGROUND_DONE_DETAIL_CHARS`). No model call, no speech, not in history; it fades like a plain card, and a click goes to the terminal. Tasks that finish mid-turn arrive as attachments and get no card. | A session that says "I'll report back" should be heard from when it does, and those turns are almost always too short for an echo. Reading the task and reply straight from the transcript makes the card instant and free. Before this, task notifications were taken for human prompts, so a long turn they started was echoed with raw XML as its ask. |
| D21 | Notifications expire after 3 days (`NOTIFICATION_MAX_AGE_SECONDS`): older echoes leave the panel and can't be replayed, are dropped from `echoes.jsonl` on the next append, and a sticky popup closes 3 days after its echo. Records without `created_at` are kept. | A long-lived session would otherwise keep week-old questions on screen and in the list. Filtering on read expires items even when nothing new is written; rewriting on append keeps the file small. |
| D22 | Every other turn below the long-horizon gate gets a "done" chip: one line in a neutral capsule (no directory tint, no stripe): green ✓, "Done", the call sign in its directory color, the project, and the turn's length on the right. No reply text, no model call, no speech, not in history; up for `TURN_DONE_POPUP_SECONDS` (4) with no countdown bar, and a click goes to the terminal. `ECHO_OS_TURN_DONE_POPUP=false` turns it off. A short turn that a background task started keeps its D20 card. | A quick answer should still say it's done, without the cost or noise of an echo. The different shape and plain color make it unmistakable for an echo at a glance. The gate needs both length and tools, so this also covers long turns with few tool calls. |
| D23 | Each session row in the panel shows two running times: how long ago the session started, and, while it is working, how long since your last prompt. Pressing Esc fires no Stop hook, so the session sweep (every 60 s) also reads the transcript's last message: if it is an interruption newer than your last prompt, the session goes idle. | The first says how long a session has been open, the second whether the current turn is taking unusually long. Without the Esc check an interrupted session would count up as working until its next prompt. A message sent mid-turn may restart the second timer; "since your last prompt" stays true. |
| D24 | The panel tracks dynamic workflow runs (the Workflow tool, "ultracode") of live sessions: elapsed time, agents finished out of those started so far, one bar per phase, and the agents running now with their own times. The card sits above the sessions and is hidden when there are none. It is read when the panel asks for state, from the files Claude Code keeps next to the transcript (`workflows.py`): the script's `meta` for phases, `journal.jsonl` for agents, and the summary JSON for how it ended. Ended runs stay for `WORKFLOW_FINISHED_VISIBLE_SECONDS` (15 min); a run whose session process died is hidden. | The files already hold everything, so there is no new hook or background thread. No percentage: a workflow decides as it runs how many agents to start, so any total would be invented. The files are internal to Claude Code and can change format; what can't be read is left out rather than failing the panel. |
| D25 | A session or workflow agent held up by one shell command for `SHELL_WAIT_MIN_SECONDS` (15) gets an amber "Waiting on shell" line with the command's description and how long it has run (`shell_waits.py`). It is a Bash call with no result in the transcript, confirmed by a shell process under that Claude process and timed from that shell's start. | "Still working" and "stuck on a slow command" otherwise look the same. A call waiting for your approval also has no result, but no shell either, so the process check keeps it from being called a shell wait. Background commands don't count: nothing is held up by them, and a dev server would look like an endless wait. `ps` runs only while some call is past the threshold. |
| D11 | History is an append-only JSONL (`state/echoes.jsonl`) holding every echo with its inputs, KB decision, cost and latency. Skipped turns are logged, not stored. | Doubles as the agents' logging layer and the panel's feed. |

## Hook contract

`hooks/echo-hook.sh` is registered in `~/.claude/settings.json` for `SessionStart`,
`UserPromptSubmit`, `Stop` and `SessionEnd`. It exits immediately when `ECHO_OS_CHILD` is set, and
otherwise POSTs stdin to `/api/hook?entrypoint=$CLAUDE_CODE_ENTRYPOINT&pid=$CLAUDE_PID`. The payload
fields used: `hook_event_name`, `session_id`, `transcript_path`, `cwd`, `source` (SessionStart),
`reason` (SessionEnd), `last_assistant_message` (Stop, when present).

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness |
| POST | `/api/hook` | hook ingress |
| GET | `/api/state` | sessions, workflow runs, recent echoes, mute flag, KB status, thresholds |
| GET/PUT | `/api/prompt` | read / replace the headline system prompt |
| POST | `/api/mute` | `{"muted": bool}` |
| POST | `/api/kb/check` | re-check the KB server's login now; returns the light's state |
| POST | `/api/speak` | `{"text": str, "title"?: str}`: queue a voice message (202) |
| POST | `/api/echoes/<id>/replay` | speak an echo again |

## Agents

Two target agents, each documented by the six-component spec in its own directory:

- [`echo_os/agents/headline/`](../echo_os/agents/headline/README.md) — writes the spoken headline.
- [`echo_os/agents/kb_relevance/`](../echo_os/agents/kb_relevance/README.md) — decides whether the KB
  has context worth adding, and fetches it.

Shared model plumbing lives in `echo_os/agents/shared/`.

## What stays private

Everything personal is local and gitignored: `kb.json` (your KB connection), `.env` (overrides such
as a launchd label), and `state/` (call signs, echo history with transcript excerpts, preferences).
Echo content never leaves the machine except to the model (through your Claude Code login) and, for
KB lookups, as search queries to your own KB server.

## Out of scope (v1)

- Echoing subagent completions (`SubagentStop`) or headless sessions.
- Remote machines; everything is localhost.
- Interrupting speech when you return to the terminal.
- A fallback to grepping a local notes folder when the KB server is unavailable.
