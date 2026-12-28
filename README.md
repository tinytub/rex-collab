# rex-collab

English · [简体中文](README.zh-CN.md)

Coordinate Antigravity CLI (AGY), Claude Code, OMP and Codex CLI in [Rex](https://www.superlogical.com/rex/docs/automate/agent-skill) from your current conversation, including Codex Desktop. **The caller stays in charge.** Reuse agents already working on the project and start only the ones you need.

![AGY adds Claude Code and Codex CLI in two panes, then verifies their independent findings.](assets/review-en.gif)

*A real Rex session in a demo repository, edited to 30 seconds for clarity and privacy. Claude Code and Codex CLI independently found the same two regressions. AGY reproduced both by running the tests.*

Suppose AGY is the only terminal open in Rex. Try this in that conversation.

> Use rex-collab to add Claude Code and Codex CLI on the right. Dispatch before inspecting the code. Ask each to review this branch against main independently, read-only, and report in their own pane. Verify in parallel, use wait-team.py to collect both reports, then resolve disagreements and list issues by severity with file and line references.

This unofficial skill uses the official `rex` skill for terminal operations. It adds team selection, task handoffs and result verification. No separate MCP server or message relay is required.

## Install

1. Start Rex. The coordinator needs `rex` and Python 3. The helper uses the standard library and connects to a local Rex Server over a Unix socket.
2. Install and sign in to the CLIs you want to launch. Their executables (`agy`, `claude`, `codex`, `omp`) must be on the coordinator’s PATH.
3. Check `rex skill status`. If needed, follow the [official setup guide](https://www.superlogical.com/rex/docs/automate/agent-skill) and run `rex skill setup` to configure the official skill and hooks. If your client cannot see that skill, `rex __internal skill` prints the local guide.

With Node.js and npx installed, run the following for your user account. Keep only the clients you use after `-a`. Skip this step if another tool already manages rex-collab.

```sh
npx skills add tinytub/rex-collab -g -a codex claude-code antigravity-cli -y
```

Open a fresh conversation and ask “Use rex-collab to list my Rex teams. Check status only, without sending anything.” If Rex is unavailable, check `command -v rex` and `rex --autostart=false ls` in the coordinator’s environment.

## Task board

In the sidebar or full board, select an open ticket with ↑↓ and press M to review its original reply and identity. Scroll with ↑↓ or PgUp/PgDn. N, Esc or 30 seconds of inactivity cancels. Y rechecks the ticket, process, generation, conversation and reply, then marks only this ticket `resolved`. It disappears from the default list. Use H and Space for evidence. This does not accept work, change the run, archive a thread or release a pane.

Requires a bound local Codex or Claude Code pane in done or idle state, a matching latest dispatch digest and a native final response with the ticket's DONE, BLOCKED or FAILED header and matching standalone footer. A standalone `[result] conclusion [/]` immediately before the DONE footer also qualifies. Missing evidence or concurrent work prevents settlement. The registry retains a reply hash and turn identifier without copying the reply.

Run `python3 -B scripts/board.py` for open Rex tickets across local projects. Add `--history` to include closed tickets, `--json` for a machine-readable snapshot, or `--watch` for the interactive board. Native subagents and unregistered handoffs are outside this view.

To enable the floating board, add this to Rex's `init.lua` with your installed skill directory, then run `rex config check` and `rex config reload`.

**Upgrading?** Passing only `root` now registers all actions without binding any keys. Replace the old call with the example below to keep the previous shortcuts. Change or omit any entry independently.

```lua
local root = os.getenv("HOME") .. "/.agents/skills/rex-collab"
dofile(root .. "/integrations/board.lua")(root, {
  board = "ctrl+a>b",
  sidebar = "ctrl+a>t",
  sidebar_focus = "ctrl+a>f",
})
```

Press Ctrl+A then B to toggle. Use Up/Down to select a branch across groups, Left/Right to fold or open it, Space for details (PgUp/PgDn to page), Tab for the current launch directory, H for history, R to refresh and Q to quit. Enter verifies an open ticket's original process and focuses its pane. Switching sessions needs a connected client that permits Remote Control.

Press Ctrl+A then F to focus the sidebar, opening it if needed. Repeat to return to the originating pane in that window. Reloading the config clears the return target.

New Rex-created Codex sessions get a best-effort `[Rex] run or project · task` title on first dispatch. Keep run titles and scopes short and non-sensitive. Reused panes and prior threads are skipped. The first ticket saves a verified thread ID before attempting a title update. If the index lags, resume, report and acceptance retry the lookup without resending the task. Existing titles are preserved. Conflicting thread IDs require inspection.

Press Ctrl+A then T to toggle the current window's right sidebar. It reads the registry every second without probing each agent. Enter jumps and keeps the sidebar open. Esc closes details or returns to the original pane. Q closes the sidebar. The target is 40 columns, with at least 80 left for work. Measured windows under 118 columns are skipped. Unmeasured tabs start at 20%.

The sidebar marks the current work pane with ◉. The highlight is your jump target. Moving, folding or opening details keeps that ticket selected across refreshes. Press R after splitting a pane to refresh the layout. Multi-pane windows follow focus events and poll every five seconds when disconnected.

In history, press O on a settled ticket with a closed pane and a verified conversation ID to reopen that conversation. R still refreshes. This does not resend the prompt or change the original ticket. Missing identity evidence disables recovery. Use `python3 -B scripts/binding_preview.py` for a read-only Markdown preview.

For an archived Codex thread, verify the ticket and UUID, then press Y to unarchive and reopen it. N or a 30-second timeout cancels. Threads with children require manual handling in Codex. If opening fails after unarchiving, inspect the restore result before retrying. The thread stays active.

Rex recognizes the exact trailing `--no-daemon` flag in Codex resume records. On macOS, automatic archiving waits up to 75 seconds per batch for the shared Codex daemon to release its writer. Other writers block archiving immediately. A restored pane remains open even if the board cannot switch focus.

When Codex Desktop holds the writer lock, release the conversation there and press O again. A verified retry prompt reuses the same pane. Rex never removes the lock. Restores of the same conversation in the same Codex home serialize across Rex endpoints. Resolve pending restores on the original endpoint before trying another one.

Sidebars on the same local Rex endpoint share one event subscription and one pane lookup. The lock holder publishes a private snapshot. Another open sidebar takes over when it exits. The last sidebar stops the listener. Stale snapshots trigger direct checks. Static frames skip redraw. The floating board keeps its own listener. Both reconcile every 30 seconds and poll every five seconds while disconnected. Space shows the original thread ID for verified new Codex assignments. A missing or different current binding blocks navigation and automatic release. Closing a pane or retiring a session hides its missing targets without changing ticket state. H toggles history. Space still shows the report, but Enter cannot jump to a closed pane. If the lookup fails, visible tickets stay on screen with an unknown target. An interrupted assignment briefly shows a notice.

Each group counts its own tickets. Reported tickets await review even if the coordinator still lists the run as working. Missing summaries show a review notice. Older review groups and closed groups collapse to one line unless they contain the selection or current pane. Use Up/Down to enter and expand them.

Run `rex do -s "$sid" rex_collab_sidebar_enable --json` for all existing windows in one session. Repeat to cover manually added windows. Use `rex_collab_sidebar_disable` to close verified sidebars before team cleanup. Each window keeps its own selection. Add `--sidebar` to `create-team.py` for member windows. New team windows inherit an existing verified sidebar in the same session.

In the tree, each run shows the goal, agent branches, recent progress and final summary. Accepted branches fold after two seconds. Manually expanded branches stay open. Finished runs with open panes stay visible for five minutes, then remain in history. Older tickets group by project and team. The text and JSON snapshots retain their original ticket filters.

The tree shows only the first line of verification evidence. Press Space for details. If this installation’s board is the last block in a dedicated session, cleanup stays pending. Quit the board with Q, then follow the [recovery steps](references/lifecycle.md) to close the empty session.

The board checks local files for changes every 0.5 seconds and samples active programs on events, every 30 seconds while connected or every 10 seconds while disconnected with up to four concurrent probes. A pane marked `done` may still need a report check. Only `accepted` means verified. `resolved` closes a ticket without acceptance. Routine refreshes do not capture terminal text or send input. For newly dispatched Codex and Claude Code tickets the board can record a verified native final reply from the latest matching turn. It never accepts the work. With no board open, resume, project listing or Run review/completion retries the check. Scopes, paths and display captions may contain private project data. Only explicitly marked progress captions are stored by the coordinator. See the [run protocol](references/roster.md#run-lifecycle).

## Try it

Use `$rex-collab` in Codex, `/rex-collab` in clients that expose slash commands, or just ask for rex-collab by name.

| Goal | Prompt |
| --- | --- |
| Assemble and wait | Use rex-collab to add Claude Code and Codex CLI to this session. Reuse existing members. Wait for instructions. |
| Add a teammate | Use rex-collab to keep the current team and add a Codex CLI named tester in a new verify tab. Don't send a task yet. |
| Ask across sessions | Use rex-collab to ask reviewer in the api-review session what happens when an older client omits this field. Ask for a read-only check and code references. |
| Fix and review | Use rex-collab to have Claude Code fix the failing test we reproduced. Once finished, have Codex independently review the patch. Rerun the test yourself. Don't commit. |
| Coordinate repositories | Use rex-collab to have AGY compare the API and SDK contracts. Report incompatibilities and wait for my approval before assigning changes. |

**From Codex Desktop**, specify the real repository path, especially in a projectless chat. Replace the example path below.

> $rex-collab Find a review team for ~/src/demo. Fill missing roles or create demo-review if needed. Ask AGY and Claude Code to independently review database migration risks on this branch against main. Read-only. Collect both results and distinguish what you verified.

Outside Rex, Desktop has no terminal address for replies. Workers leave task IDs and results in their own panes. Desktop reads those panes during the current turn. There is no background listener after the turn ends. Inside Rex, an idle coordinator with a verified Block ID can receive replies directly.

## Team modes

The caller coordinates one roster across host-native subagents and Rex panes. **auto** keeps requested CLIs and existing sessions in Rex. Independent tasks may use native delegation where available and authorized. **rex-only** keeps every worker in Rex. **hybrid** requires both kinds of worker.

> Use a hybrid team. Ask AGY in Rex to check limit validation and a native subagent to check response shape. Verify both against the contract.

The coordinator checks write ownership before dispatch and matches each receipt to its worker and ticket before independent verification. The [roster helper](scripts/roster.py) checks those records offline. Only the host can start a native worker. AGY failover covers eligible Rex tasks only. The [roster protocol](references/roster.md) requires a new verified receipt after takeover. Repeat the status tag on the last line of a long report so the coordinator can locate it after the header scrolls away.

## Review feedback and drift

Ask for **independent reviews** to give everyone the same full scope. A broad check can instead split coverage by risk. For a fix, ask for an incremental check of the original finding and affected callers. Assign each deliverable and test to one owner.

For follow-up work in an open run, send a new ticket with `continues` set to the previous accepted ticket ID. Keep the same verified worker and conversation. Each ticket can have one continuation. An open ticket reserves its CLI conversation across panes. See the [dispatch protocol](references/roster.md#run-lifecycle).

Long reviews can return `[ID PROGRESS] 1 evidence and remaining work` before a final verdict. Increment the number for each update. Add `--follow --timeout 900` to the report command below to stream JSON events with adaptive polling. After 180 seconds without a new checkpoint, `stalled` prompts inspection while observation continues. Silence never authorizes takeover. Only a verified final report counts.

For a single Git repository, run `roster.py plan --native --snapshot` at its root. The final check flags changes to HEAD, staged, unstaged and non-ignored untracked files. Recheck affected code with fresh tickets. This detects drift between observations and cannot freeze a workspace. See the [review protocol](references/roster.md).

## OMP and handoff checks

Ask for OMP by name or use `--member dev worker omp "$repo"`. The helper launches the installed CLI with its defaults. OMP can be selected in role preferences. AGY standby selection is unchanged. For automatic observation, OMP must report its foreground state to Rex. Use a short verdict with a standalone final receipt. Verify the pane manually if the turn timer or the receipt is missing.

For changes with a known compatibility contract, assign [delivery criteria](references/roster.md) before dispatch. Check the member's answers against independent evidence for each item, including rollout and rollback order. Missing or conflicting answers block acceptance.

In follow mode, `repeated_work` flags three matching visible reads, test runs or compactions without an intervening visible edit or checkpoint. It never interrupts a worker. Folded output, different themes or a scrolled terminal can hide repetitions. Verify progress before intervening.

## Planning and role preferences

The caller stays in charge. Ask for a plan, or let the coordinator identify unresolved design choices and dependencies. A planner can work alongside read-only investigators. Once the coordinator verifies the plan, implementation runs in separate waves followed by independent review. Simple fixes, reviews, diagnostics and tasks with a valid plan skip planning unless requested.

For example, add this optional table to `~/.config/rex-collab/config.toml` with Python 3.11+. It favors AGY for design and execution planning, Claude Code for implementation and Codex for review.

```toml
[preferences]
planner = ["agy", "codex", "claude-code"]
implementer = ["claude-code", "codex"]
reviewer = ["codex", "claude-code"]
```

Your instructions and suitable existing assignments take priority. The [roster helper](references/roster.md) picks the first permitted installed CLI for each configured Rex duty. Explicit choices never silently fall back. Native delegation and passive failover have separate rules. Direct `--member` commands keep the CLI you specify.

## Layout

| Object | When to use it |
| --- | --- |
| Pane | Compare work side by side. A terminal pane corresponds to a Block, addressed by its ID. |
| Window | Put a separate stage or a long log in its own tab within the same team. |
| Session | Group related windows. Inside Rex, extend the current session by default. Ask for a new session for a separate team. |

The coordinator aims for up to three panes per window and leaves existing panes in place. Ask for a split or a named tab to choose the layout yourself.

## Optional helper

[SKILL.md](SKILL.md) guides the coordinator through delegation and verification. With `--member`, [create-team.py](scripts/create-team.py) only creates or reuses members. **No task is dispatched in setup mode.**

From the repository root or installed skill directory, preview a new team offline. This checks the local executables and directories. The JSON should describe two panes in one dev window. No Rex connection or agent launch is required.

```sh
python3 scripts/create-team.py demo-team --preview \
  --member dev implement claude "$PWD" \
  --member dev review codex "$PWD"
```

To actually start members, run this from your project directory **inside a Rex terminal**. Each member takes a window, a session-wide unique role, a CLI and a working directory.

```sh
python3 "$HOME/.agents/skills/rex-collab/scripts/create-team.py" --session current \
  --member @here implement claude "$PWD" \
  --member verify tester codex "$PWD"
```

- `current` checks the caller’s identity. `@here` selects its window. A missing `verify` tab is created.
- Outside Rex, substitute a verified full Block ID for `current`. With a full Session ID alone, name every window explicitly. `@here` needs a Block.
- Check `added` and `reused`. If the role’s directory or CLI differs, inspect the existing member. Changes apply one window at a time. After partial failure, inspect the layout before retrying.

## Faster independent reviews

When AGY is alone in its Rex session, ask it to “start Claude Code and Codex on the right for independent read-only reviews of the full diff against main, report in English in their own panes, and run the tests yourself.” For this specific request the coordinator can run the following from the project directory.

```sh
python3 "$skill_dir/scripts/create-team.py" --session current --review-base main --review-language en
```

**This starts work immediately.** One split launches both interactive CLIs with separate task IDs and the same resolved base commit. Rex may retain command arguments, so the prompts are fixed and exclude user text. Match `review.tasks` to `blocks` by role, verify the project and reports, and skip `--ready` and `send`. Check the panes before retrying a failed launch. Use `--member` for existing teammates or custom assignments.

Give both reviewers the same baseline, contract and exact verification command. Each can start as soon as its pane is ready. The coordinator checks the evidence in parallel for read-only reviews. When a task edits files, wait for the changes before reviewing them.

With `--member`, add `--wait-ready 15` to the setup command. This checks for existing agents in the same directory before adding reviewers and waits up to 15 seconds after setup. If another pane could already serve a requested role, inspect it before continuing. Check `session_label` and look up each Block ID in `ready.blocks`. Even if the wait times out, keep the returned IDs. The fields `setup_ms` and `ready.wait_ms` measure setup and waiting separately.

Use [wait-team.py](scripts/wait-team.py) for pending members or reports. Skip the first command for members that already have a task ID.

```sh
python3 scripts/wait-team.py --session "$sid" --ready "$a" "$b" --timeout 15
python3 scripts/wait-team.py --session "$sid" --report "$a" "$task_a" --report "$b" "$task_b" --timeout 90
```

- On `check_input`, verify the foreground process, directory and empty prompt. Use each new `task` as its review ID. Ask for a reply starting with `[ID DONE] verdict` or `[ID BLOCKED] reason`.
- The helper only reads Rex. It never sends input or prints terminal content. Each `observed_ms` measures time since this wait started. Read each candidate `report` in its pane. Missing hooks or different terminal formatting can require a manual check.
- Exit code 0 indicates a prompt to check or all candidate reports found. Code 1 calls for inspection and 124 means timeout. Keep partial results and follow up only with pending members.

## Durable tasks

Use [task.py](scripts/task.py) for normal Rex assignments. It stores the ticket, scope, checks, allowed writes, baseline and last coordinator note in a private local registry. It submits each ticket at most once. A lost response leaves an uncertain ticket for inspection. An ACK or valid progress confirms receipt. The coordinator still verifies the final report and records acceptance before cleanup.

From the original launch directory, run `python3 -B scripts/task.py list` and `python3 -B scripts/task.py resume TICKET` to inspect work without resending it. See the [task protocol](references/roster.md#任务持久化与恢复) for dispatch, checkpoints, acceptance and recovery. Native assignments and failover use their original transports.

## Release temporary agents

The default is `manual`. To let the coordinator retire newly created workers after final verification, add this to `~/.config/rex-collab/config.toml` (Python 3.11+).

```toml
[lifecycle]
cleanup = "on-completion"
```

Use `on-stage` to also release workers with no remaining duties after a verified stage. Use `create-team.py --keep` for standing teams. Reused panes are never enrolled. The coordinator calls `release-team.py complete TEAM --task BLOCK TICKET` after preserving the evidence. Setup and polling alone never trigger exit. Unknown prompts, background activity and changed identities prevent release.

Codex thread archiving is off by default. Set `archive_codex_threads = true` under `[lifecycle]` before setup and keep it enabled through release. After confirmed exit, only verified new threads without writers, pins or children qualify. Check `codex_archive` events in `releases.jsonl` separately from the exit result.

After an interruption, the next setup reports outstanding registrations from the same server and launch directory. Run `python3 -B scripts/release-team.py list` and then `recover TEAM --block BLOCK` with the same script. Recovery sends no input and drops records for confirmed absent targets. Verify ownership and work before explicitly requesting a manual release. There is no idle timer. Local metadata lives in `~/.local/state/rex-collab/` without transcripts. See the [coordinator protocol](references/lifecycle.md).

Look up releases by block, team or ticket in `~/.local/state/rex-collab/releases.jsonl` after registration ends. Only `closed` confirms exit. If the last entry is `exiting`, inspect the original target before taking any further action.

## Boundaries

- Submitted input does not prove completion. Check the task ID, actual reply and test evidence. Leave login, trust and permission prompts to the user.
- Panes can share a working tree. Separate overlapping edits with Git worktrees or serialize them. Read-only prompts do not enforce filesystem isolation.
- Send only necessary context to verified recipients. Keep credentials out of prompts. Each CLI may consume its own quota.
- Tested on macOS with Rex 1.0.2-preview.3. For other versions, check local help and the [Rex CLI reference](https://www.superlogical.com/rex/docs/automate/cli).

## Tests and license

Run the tests from the repository root with Python 3.11+. They mock Rex and require no live agents.

```sh
python3 -m unittest discover -s tests
```

[MIT](LICENSE). Rex and agent clients are installed separately.

## Passive failover for an AGY turn

To opt in once for future local, read-only AGY team tasks, add this to `~/.config/rex-collab/config.toml` (Python 3.11+). Missing configuration leaves automatic handoff off.

```toml
[failover]
enabled = true
mode = "passive"
roles = ["lead", "worker"]
standby_priority = ["codex", "claude-code"]
scope = "read-only"
```

An AGY-led `--review-base` review binds the current request automatically. For other single-project team assignments the skill passes `--read-only lead` or `--read-only worker` and a short safe handoff on stdin. Use `--no-failover` to skip one run. Setup alone never starts a watcher.

A separate [watcher](scripts/failover.py) runs for up to 600 seconds and reserves an idle Codex CLI or Claude Code pane. It checks local Rex status and explicit quota errors without querying usage or installing a global hook. Inspect `failover.events` and verify the replacement's ticket in its pane. A failure before binding, missing status or an unrecognized error can prevent handoff. Only one read-only takeover is allowed. Writes remain paused. See the [full procedure](references/failover.md).
