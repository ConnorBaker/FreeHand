# Interruption recovery on the experimental goals branch

This is a downstream integration guide. Start at `85fb57e` (the pre-recovery fork). The references below are
**design references, not dependencies or wholesale cherry-picks**. Compare the linked head with the eventual merge,
then rerun the indicated regressions before dropping a local change. Upstream numbers refer to microsoft/FreeHand.

## Ownership and accounting

- [#685](https://github.com/microsoft/FreeHand/pull/685) at
  [`70ae0019`](https://github.com/microsoft/FreeHand/blob/70ae0019bbab1e950eb1db1ef5783d20211a8d26/src/freehand/runtime/agent.py#L1768-L1820)
  motivated earlier checkpointing. Unlike its check-then-repair path, merely opening a session must not repair history.
  Reload under exclusive ownership before a repair, and keep ownership until writes finish, including failure cleanup.
- [#587](https://github.com/microsoft/FreeHand/pull/587) `ff2aa9a` and
  [#623](https://github.com/microsoft/FreeHand/pull/623) `2285506` cover missing counters and provisional edits.
  The downstream stale-counter extension comes from local fault injection: death after the journal append, after
  tool observation, or after transcript replacement could all reuse a previous log. Allocate exclusively. An output
  number is not a goal step. Journal usage snapshots are absolute; replay only the tail after the metadata cursor.
  Don't infer a bill from a missing response. Old sessions without a trusted baseline retain unknown-cost semantics.
- Keep `tests/test_state_recovery.py`, `tests/test_stop_under_lock.py` and `tests/test_transcript.py` passing.
  The lock is the existing advisory session lock on platforms with `flock`, not a guarantee against out-of-band edits.

## One accepted batch, never automatic replay

`runtime/recovery.py` owns `.state/recovery.json`. A batch contains the provider-native delta since the last
transcript save, provider call IDs and session-owned operation UUIDs. Record intent before `Popen`, confirm launch,
append the exit receipt *before* checking cancellation, and retire after transcript and metadata replacement.
If the process dies in between, match terminal evidence by UUID, not by a filename, mutable call ID or PID.
The prospective transcript hash distinguishes a completed replacement even when a tool moved the editable prefix.
A journal-only receipt can restore the real exit and output. Commands are never executed by recovery.

- [#456](https://github.com/microsoft/FreeHand/pull/456) `5a7e23b` suggested early output references. This also
  addresses provider-visible results, not just ACP replay. [#685](https://github.com/microsoft/FreeHand/pull/685)
  inspired per-call boundaries; use a short-lived delta instead of rewriting editable history for every tool.
- [Perdura's interrupted steps](https://github.com/R0k1e/perdura-agent/blob/b3077220f66d1c591f11afe37a3d3dac3a27e76a/packages/perdura/src/perdura/kernel/run/interrupted_step_recovery.py#L151-L237)
  distinguish nondispatch from unsettled execution. [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/153967b395520a79fb9c1839eaa47c0fb73764c0/packages/core/src/utils/sessionUtils.ts#L230-L295)
  motivated the partial-effects warning. Use an explicit unknown outcome even if a crash occurred just before spawn.
- `tests/test_recovery.py` uses real process exits with local scripted responses. These are process-crash
  checkpoints, **not** a multi-file transaction, protection from disk loss, or a guarantee against power failure.

## Completion delivery

A launch is already a valid tool exchange ([#607](https://github.com/microsoft/FreeHand/pull/607), `575c9bf`).
The watcher keeps its receipt after the launch batch is committed. Dequeue is **not** acknowledgment. Retire only
IDs represented in a normal request after its response and history commit. A crash in between can duplicate a
notice, never an action. No journal-minus-transcript heuristic: editing out an old result isn't a delivery failure.
A separate request-local summary handles stranded receipts; no new model turn, artificial tool output or raw log
in an instruction. A paused goal's worker scope also scopes delivery. Clearing the goal releases outstanding facts
to the session. See `tests/test_recovery.py`, `tests/test_background.py`, `tests/test_compaction.py`.

- [OpenCode restart](https://github.com/anomalyco/opencode/blob/46db28b5d5f52f716df07a5317c456473411ad2a/packages/core/src/session/execution/restart.ts#L254-L299)
  and [Ply notifications](https://github.com/theolundqvist/ply/blob/d98c5cc6748cd4f47c8b9680e8c3465aa5d7ad66/src/jobs.rs#L100-L137)
  inspired separating completion from delivery. Here acknowledgment means accepted input plus local commit, **not**
  a durable inbox insert, operator verification, or proof that a model understood the result. Unlike their explicit
  teardown paths, we retain evidence after cancellation; there is no daemon or database.
- [#687](https://github.com/microsoft/FreeHand/pull/687) `d4e7ae9` is the goal lineage, not job restoration.
  [#553](https://github.com/microsoft/FreeHand/pull/553) `6219d26` post-turn hooks aren't a persistence boundary.

## Cancellation is separate from receipt delivery

- [#414](https://github.com/microsoft/FreeHand/pull/414) `1824bda` and
  [#617](https://github.com/microsoft/FreeHand/pull/617) `eab472b` informed CLI shutdown and final JSON. In the
  tested PR heads a separate session or nested `timeout` process could still write after direct SIGTERM. Use one
  cancellation path for both kinds of Bash, including the Bash owned by a linked worker. A signal wakes a helper;
  it must not re-enter agent locks on the main thread. Finish the interrupted turn while the session is still owned.
- [Claude Code's documented scope](https://code.claude.com/docs/en/interactive-mode#background-bash-commands)
  inspired the Linux nested-group and `setsid` gate tests. `runtime/processes.py` is a local implementation:
  snapshot ancestry and session membership of the live `Popen`, verify start times, use pidfds where available,
  request TERM then escalate. Do not scan the environment, signal a recorded PID on restart, or assume a parent's
  exit proves all work stopped. The operation ID associates workers with a launch, not authority to signal a PID.
- This is best effort. Processes that escaped before enumeration, fork races, inaccessible descendants, external
  build services and remote work cannot be guaranteed contained. Other platforms have group-only fallback. For
  supervised runs a [systemd unit](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html#KillMode=)
  remains a stronger boundary. Active worker counts describe session locks, **not** a process census.
  Keep `tests/test_worker_stop.py`, `tests/test_worker_usage.py`, `tests/test_stop_under_lock.py`.

## Inspection and notices

- [#751](https://github.com/microsoft/FreeHand/pull/751) `db839cd` inspired recent exits. Use the same local `/ps`
  in terminal and browser, and list goal-associated receipts in `/goal`. A bounded journal tail is a view, not the
  source of truth for pending work. Do not intercept macro expansions as job commands.
- [Codex markers](https://github.com/openai/codex/blob/1009efd55b938f3e7c7e04d2ca19e4e54b2d389d/codex-rs/core/src/tasks/mod.rs#L99-L149)
  suggested distinguishing a stop from a person interrupting the conversation. Our marker and bounded receipt list
  are request-local and survive restart separately from editable context. Test `tests/test_goals.py`, `test_recovery.py`
  and the goal and background Chromium cases. This does not add a permanent prompt or an acknowledgment tool.

## Planned owner transfer (controller API only)

`Controller.handoff(grace_s=30)` closes admission to new work, interrupts any pending provider exchange and gives
already dispatched commands a shared monotonic deadline. It waits for the controller thread, escalating to normal
stop at the deadline. The grace is not a deadline on cleanup itself. A false return means **do not take over**:
a caller must check ownership again, never infer permission to continue. A true return is not a reservation: the
next submission must still acquire the session lock. No automatic resume or live process reattachment. Use
`Controller.interrupt()` for immediate stop, even during a drain. No existing controller script is rewritten.

This distinction is informed by the [Agents SDK turn boundary](https://github.com/openai/openai-agents-python/blob/afd5c58032ff4baa48659ec278f1eeea20e94c4b/src/agents/run_internal/run_loop.py#L1799-L1819),
not an implementation of `after_turn`: even the next tool of the same response must not start. Retest with
`tests/test_handoff.py` before changing admission, goal pause, or controller queue handling.
