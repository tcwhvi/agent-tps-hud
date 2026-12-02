# Agent TPS HUD

[![Release](https://img.shields.io/github/v/release/tcwhvi/agent-tps-hud)](https://github.com/tcwhvi/agent-tps-hud/releases)

> A tiny always-on-top Windows HUD that shows output tokens/sec for ZCode, Qoder, WorkBuddy, MiMo Desktop, Codex and Antigravity — locally, without proxies or API keys.

[中文](README.md)

![Agent TPS HUD](docs/hero.png)

## Download and run

Grab `agent-tps-hud.exe` from [Releases](https://github.com/tcwhvi/agent-tps-hud/releases/latest) and double-click it. No Python, no configuration.

It only reads local session data and makes no network requests; closing the window quits. If SmartScreen says "Windows protected your PC" on first launch, that is because the binary has no code-signing certificate (individual projects can't get one) — choose "More info → Run anyway". The source is right here, so `pythonw tps_overlay.py` works too.

## What it does

It reads local session data (SQLite / JSONL), shows the latest completed turn's TPS for each agent, and keeps a small sparkline of recent turns. It does not modify model settings, intercept traffic, or require API keys.

The HUD is 190 wide and its height follows the number of visible rows (182 with all six):

![Native size](docs/screenshot.png)

## Metric

**One turn** = one user prompt + all model requests and local tool calls until the agent stops.

**One row = one task**: the top-level session merged with every subagent it spawned (tokens, model time and sparkline points are all merged). Subagents run concurrently, but the denominator is the sum of per-request durations rather than wall-clock time, so the merged figure is a duration-weighted average speed and is not inflated by parallelism.

```text
TPS = sum(output + thinking tokens) / sum(model request duration)
```

- Model request duration includes TTFT.
- Codex session logs have no first-token timestamp, so their TPS includes TTFT. CC Switch's proxy stats use latency minus first-token time, which is higher for the same requests (~29 vs ~47 here); this is a metric difference, not missing subagents.
- Local tool execution time is excluded.
- All model requests inside a turn are included (not just the last one).
- A new user prompt immediately closes the previous turn and adds it to the sparkline; while the new turn is generating, the HUD keeps showing the interrupted turn's TPS instead of staying on “generating”.
- Big number = latest completed turn; while a Codex turn is still open, the HUD shows that turn's live TPS (accumulated over completed model requests, excluding tool time).
- Sparkline = last 24 turns, kept across sessions, with a thin vertical divider where a new session starts.

## Supported agents

| Tag | Agent | Local source | Token source |
|---|---|---|---|
| Z | ZCode | `~/.zcode/cli/db/db.sqlite` (`turn_usage` / `model_usage` / `message.tokens`) | provider output (includes reasoning) |
| Q | Qoder | `~/.qoder-cn/projects/**/*.jsonl` + `%APPDATA%/QoderCN/SharedClientCache/cache/db/local.db` | CLI text estimate (`≈`); IDE sessions use exact `chat_message.token_info` |
| W | WorkBuddy | `~/.workbuddy/projects/**/*.jsonl` | provider output (includes reasoning) |
| M | MiMo Desktop / MiMo Code | `~/.local/share/mimocode/mimocode.db` (`message` / `part`) | exact output + reasoning |
| C | Codex | `~/.codex/sessions/**/rollout-*.jsonl` (compressed `.jsonl.zst` archives need optional `zstandard`; titles and parent threads from `~/.codex/state_*.sqlite`) | `token_usage_record` output (includes reasoning) |
| A | Antigravity | `~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript_full.jsonl` (millisecond timing from the `gen_metadata` table in `conversations/<id>.db`) | `PLANNER_RESPONSE` output |

Colors: Z blue, Q purple, W yellow, M green, C pink, A cyan.

## Run from source

Windows 10/11, Python 3.10+ (Tkinter included), no third-party dependencies by default. Use this if you would rather not run the release binary:

```bat
start_tps_overlay.bat
```

or:

```bat
pythonw tps_overlay.py
```

To include compressed Codex archives (`rollout-*.jsonl.zst`), optionally install `zstandard`:

```bat
pip install zstandard
```

One-shot debug output:

```bat
python tps_overlay.py --once
```

## Controls

- Drag anywhere to move.
- Short left-click or right-click opens the stats popup; press and drag still moves the HUD.
- Click `⚙` in the top-right corner to choose which agents are shown. Hiding a row shrinks the HUD, stops polling that client, and removes it from the stats popup; the choice is stored in `~/.agent-tps-hud.json`.
- While generating, the number keeps the previous turn's TPS and blinks slowly; the words "generating" never appear. When there is no usable number yet (e.g. the very first request of a session) the row shows a blinking `—`.
- The generating state means "this session, including the subagents it spawned, wrote something within the last 120 seconds and has not closed the current turn". ZCode and MiMo only write their turn table when a turn ends, so trusting it would read idle forever; WorkBuddy uses the `sessions` table's `status = working` plus the in-progress state of its transcript **and** of `workspace/sessions/<id>/` — during a long tool call the transcript can stay silent for minutes while only the workspace directory keeps moving. Codex looks for `task_complete` on the current turn; Antigravity looks at the last transcript step's `RUNNING` status or a non-idle summary. A client that exits mid-turn stops blinking after 120 seconds.
- Drop within 14px of a screen edge to hide, leaving a 5px accent strip.
- Hover the strip to expand; move away for 0.6s to hide again.
- Every expand and hide is checked against the real window position, so a geometry request that the OS silently drops is re-issued instead of leaving the HUD stuck.
- Drag away from the edge to disable auto-hide.
- Click `×` to quit.

## Stats popup

Short left-click or right-click the HUD to inspect historical sessions:

- Switch between today / 7 days / 30 days.
- Only the currently visible agents are counted; clients hidden via `⚙` are excluded from the list, overall TPS and IN / CACHE totals.
- The big number is output tokens (the TPS basis); IN / CACHE show input and cached tokens separately, only for clients that expose provider usage.
- See overall TPS and session count for the period.
- List each task's output tokens and TPS by time; a `+N` marker (e.g. `+117`) means the task spawned N subagents whose tokens are already included.
- Scroll with the wheel or the thin bar on the right; scrolling stops at the top and bottom.
- Today's data is preloaded at startup, so the first open is usually instant.
- While open, today's data refreshes silently about every 60 seconds; 7-day / 30-day data refreshes on switching, reopening or clicking `↻`.
- Data is cached after reading, so reopening is instant.
- Session files are cached in memory by mtime/size, so unchanged files are not parsed again; the first scan after a restart still rebuilds the cache.

![stats](docs/stats.png)

## Accuracy and privacy

- MiMo is the most accurate (exact step tokens).
- ZCode / WorkBuddy / Codex use the provider's output token count directly; it already includes thinking tokens, so reasoning is not added twice.
- Codex durations come from each `token_usage_record` timestamp minus the previous tool result (or turn start), so tool execution is excluded; requests are deduplicated by `response_id`, so history copied into forks is not counted twice; spawned threads are folded in via `thread_spawn_edges` / `forked_from_id`.
- Antigravity counts only `PLANNER_RESPONSE` rows with `status=DONE`, keeping the latest record per `step_index` so streaming rewrites and older trajectories never double-count. Request durations come from the millisecond first-token + streaming values in `gen_metadata` inside `conversations/<id>.db`, falling back to step or next-step timestamps. Its `input_tokens` excludes cached input.
- Qoder CLI / Desktop transcripts have no usage tokens, so their value is an estimate prefixed with `≈`. Qoder IDE sessions can use exact `chat_message.token_info` completion / prompt / cached tokens and `chat_session` titles — both databases can exist at once, and only the IDE-backed sessions are exact. CLI session names use the first 40 characters of the first user message and stay local.
- Tokenizers and billing rules differ across vendors. Use this for trends and same-model comparisons, not as an official benchmark.
- Read-only local metadata only. No prompts/responses are stored or uploaded. No network requests. The visibility setting stores only hidden client names in `~/.agent-tps-hud.json`. Qoder reads text lengths for its estimate, truncates the first user message into a local-only session name, or reads the IDE's own title; none is written to disk. SQLite reads fall back to a temporary snapshot when the source database is write-locked.

## Limitations

- Windows only; edge hiding uses the primary monitor work area.
- Local formats may change between client versions.
- Each HUD row tracks one session: ZCode uses the newest **top-level** session (writes by its subagents count as it still working), Qoder uses the newest transcript, Codex uses the newest rollout's thread family, and Antigravity uses the newest top-level conversation (its agent conversations are folded in). When several sessions coexist, the one with the latest activity owns the row, while the sparkline still keeps the earlier session's points.
- Codex may clear its rollout files and leave only thread rows in `state_*.sqlite`; compressed `.jsonl.zst` archives are only counted when the optional `zstandard` package is installed.
- Antigravity's exact durations rely on an undocumented protobuf layout in `conversations/<id>.db` (`gen_metadata`); if it changes, the monitor falls back to step or next-step timestamps. Agent conversations are folded via `conversation_summaries.parent_conversation_id`.
- History copied into a Codex fork is deduplicated by `response_id` in the stats popup; the HUD follows the newest rollout's thread family, so a fork file that itself contains copied history can still show those copied turns in its sparkline.
- Not affiliated with ZCode, Qoder, WorkBuddy, MiMo, Codex, Antigravity or their vendors.

## License

MIT. If this is useful, a star is appreciated.
