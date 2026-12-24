# Interruption recovery in the Freehand fork

This is a downstream integration guide. Start at `62f76db` (the pre-recovery fork). The references below are
**design references, not dependencies or wholesale cherry-picks**. Compare the linked head with the eventual merge,
then rerun the indicated regressions before dropping a local change. Upstream numbers refer to microsoft/FreeHand.

## When updating FreeHand

The links below pin the PR heads examined, not necessarily the commits that land. For each row compare the
upstream implementation with the local change and run the named tests against the proposed replacement. The
commit IDs identify the rebased series; use the subjects after another rebase.

| Local change | Recheck against | What must still work |
| --- | --- | --- |
| `a010faa` ownership and usage | #685, #587, #623 | `test_state_recovery.py`: stale reader, costs and log allocation |
| `998f56a` batch checkpoint | #685, #456 | `test_recovery.py`: process death before and after journal append |
| `dbc6838` delivery | #607, #687 | `test_recovery.py`: failed POST, cancellation, edits, no replay |
| `021ca32` shutdown | #414, #617 | `test_worker_stop.py`: direct signals, nested sessions and worker accounting |
| `63aebcb` inspection | #751, #687 | `test_goals.py`, `test_web_e2e.py`: local inspection and scoped notices |
| `4a0c890` drain | controller or queue changes | `test_handoff.py`: same-batch cutoff, grace and emergency stop |

For a planned upgrade call `handoff` on the **old** controller if supported, otherwise pause explicitly. Wait for
ownership to be released. Keep the session directory, including `.state/` and `log/`, together. In the new build
open the same session and inspect `/goal` and `/ps` before `/goal resume`. Test with a disposable session first:
a pre-checkpoint runtime cannot retroactively supply missing receipts. Do not open an interrupted session in an
older writer that ignores the checkpoint. An unknown checkpoint version stops submission, conversation rewind
and API conversion rather than overwriting evidence.

## Ownership and accounting

- [#685](https://github.com/microsoft/FreeHand/pull/685) at
  [`70ae0019`](https://github.com/microsoft/FreeHand/blob/70ae0019bbab1e950eb1db1ef5783d20211a8d26/src/freehand/runtime/agent.py#L1768-L1820)
  motivated earlier checkpointing. Unlike its check-then-repair path, merely opening a session must not repair history.
  Reload under exclusive ownership before a repair, and keep ownership until writes finish, including failure cleanup.
- [#587](https://github.com/microsoft/FreeHand/pull/587) [`ff2aa9a`][pr587] and
  [#623](https://github.com/microsoft/FreeHand/pull/623) [`2285506`][pr623] cover missing counters and provisional edits.
  The downstream stale-counter extension comes from local fault injection: death after the journal append, after
  tool observation, or after transcript replacement could all reuse a previous log. Allocate exclusively. An output
  number is not a goal step. Include pending IDs even before a log exists (`test_recovery.py`, high-water gap).
  Journal usage snapshots are absolute; replay the tail after the metadata cursor. Local fault injection with
  a shorter journal and a concurrent fork showed why totals cannot go backwards: neither an older checkpoint
  nor a later good record repairs an accounting gap. Retain the baseline and block capped spending when cost
  is unknown. Terminal and browser forks must hold the source locks through the copy of journal and metadata.
  Retest the cursor and interleaved-copy cases in `test_state_recovery.py` and branching in `test_server.py`.
  A local two-client replay found that a stale rewind reduced two billed calls to one, advanced the journal
  cursor and reopened a spent cap. Rewind (including browser Try again) must reload under ownership, reconcile
  the pending batch before cutting history and keep the locks through the message index save. Recheck terminal
  choices after each unlocked confirmation. A cut must not promote an unaccepted edit or leave an uncut
  rollback copy. Refuse an unresolved edit rather than lose the person's changes. A journal-only exit 19
  must survive as an operation receipt, not reappear as a native exchange in rewound history. Retest both
  interfaces and the forced-restore and checkpoint interleavings in `tests/test_history_mutations.py`.
  The same replay through a Responses → Chat gateway kept the newer text but lost its bill. Switching before
  recovery also stranded an old-format batch. Under one session lock, reconcile with the original provider,
  convert the resulting history and persist the route and model options together. Other clients still using
  the old format must reopen in a new process, not overwrite or fork the converted history. This serializes
  writers; it does not make multiple file replacements one atomic filesystem operation.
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

Local fault injection also found two edit windows (#623, #685): interrupted teardown must adopt edits made by
settling commands *after* closing its unsaved tool tail, and an offline prefix edit can shift an already committed
batch. If its hash matches the last-good copy, that copy already covers rollback. Otherwise preserve the exact
moved native exchange in the provisional tail. Exercise both sides of the last-good copy in `test_recovery.py`
and immediate stop plus foreground/background drains in `test_handoff.py`.

- [#456](https://github.com/microsoft/FreeHand/pull/456) [`5a7e23b`][pr456] suggested early output references. This also
  addresses provider-visible results, not just ACP replay. [#685](https://github.com/microsoft/FreeHand/pull/685)
  inspired per-call boundaries; use a short-lived delta instead of rewriting editable history for every tool.
- [Perdura's interrupted steps](https://github.com/R0k1e/perdura-agent/blob/b3077220f66d1c591f11afe37a3d3dac3a27e76a/packages/perdura/src/perdura/kernel/run/interrupted_step_recovery.py#L151-L237)
  distinguish nondispatch from unsettled execution. [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/153967b395520a79fb9c1839eaa47c0fb73764c0/packages/core/src/utils/sessionUtils.ts#L230-L295)
  motivated the partial-effects warning. Use an explicit unknown outcome even if a crash occurred just before spawn.
- `tests/test_recovery.py` uses real process exits with local scripted responses. These are process-crash
  checkpoints, **not** a multi-file transaction, protection from disk loss, or a guarantee against power failure.

## Queued user input

Sources: [#901](https://github.com/microsoft/FreeHand/pull/901) at
[`0b62380`](https://github.com/microsoft/FreeHand/commit/0b62380e07935b253ab7c6b54db434b0b7a8308a) and
[#966](https://github.com/microsoft/FreeHand/pull/966) at
[`3f6518b`](https://github.com/microsoft/FreeHand/commit/3f6518b5353daf66217d96ab12205ebb1303b4b9).

- The browser takes back only unconsumed steers by queue ID, not matching shared shell output. Walk pending
  entries backwards as in #901 and return attachments with their original names in composer order. Use one
  stop receipt **or** one draft-return event. The in-memory inbox is not a durable offline queue.
- Keep #966's save order for edits and context-only appends. The fork records a validated tail boundary,
  not another copy of attachments. An unresolved edit still blocks destructive history changes. A short-lived
  `.state/edit-save.json` records the prior and prospective transcript hashes and boundary, so interruption
  before metadata replacement can be distinguished from a different offline edit.
- Also checkpoint drained inputs **without** a pending edit. Before transcript replacement a failed save
  returns the batch to the inbox; after replacement do not also return it as unsent. Transcript, journal
  and UI events are not one transaction; a crash may precede a visible receipt. A normal failed request
  keeps the input across reopen. A [declined prompt](usage.md#when-a-provider-declines-a-prompt) instead
  keeps the unaccepted input in local history rather than including it in later requests.
- Retest `test_runtime.py`, `test_queue_withdrawal.py`, `test_server.py`, `test_handoff.py` and Chromium
  `test_web_composer.py`. Live steer acceptance and background completion receipts are separate paths.

## Completion delivery

A launch is already a valid tool exchange ([#607](https://github.com/microsoft/FreeHand/pull/607), [`575c9bf`][pr607]).
The watcher keeps its receipt after the launch batch is committed. Dequeue is **not** acknowledgment. Retire only
IDs represented in a normal request after its response and history commit. A crash in between can duplicate a
notice, never an action. No journal-minus-transcript heuristic: editing out an old result isn't a delivery failure.
A separate request-local summary handles stranded receipts; no new model turn, artificial tool output or raw log
in an instruction. A paused goal's worker scope also scopes delivery. Clearing the goal releases outstanding facts
to the session. A local cancellation-during-POST probe also showed why unaccepted goal notifications must stay
out of the saved transcript: otherwise their raw output reappears on an unrelated question. Stage them only for
the candidate request. Local pagination and override probes extend #607: an empty retry repeats the old page,
and Chat `request_extra.messages` replaces the entire input. Neither delivers any newly pending operation.
Do not accept a terminal goal decision with unseen eligible receipts. Only live jobs can wake a wait; further
pages use existing budgeted requests. See `tests/test_recovery.py`, `tests/test_background.py`,
`tests/test_compaction.py`.

- [OpenCode restart](https://github.com/anomalyco/opencode/blob/46db28b5d5f52f716df07a5317c456473411ad2a/packages/core/src/session/execution/restart.ts#L254-L299)
  and [Ply notifications](https://github.com/theolundqvist/ply/blob/d98c5cc6748cd4f47c8b9680e8c3465aa5d7ad66/src/jobs.rs#L100-L137)
  inspired separating completion from delivery. Here acknowledgment means accepted input plus local commit, **not**
  a durable inbox insert, operator verification, or proof that a model understood the result. Unlike their explicit
  teardown paths, we retain evidence after cancellation; there is no daemon or database.
- [#687](https://github.com/microsoft/FreeHand/pull/687) [`d4e7ae9`][pr687] is the goal lineage, not job restoration.
  Upgrade probes with pre-rebase `d6b7af8` (before `adee946`) found goals without `worker_scope`. On explicit
  resume, give those goals a private `recovery_scope` for **future** lead usage and receipt delivery, without
  relabeling session-wide worker totals. Older unscoped records cannot be assigned retroactively. Retest the
  pre-scope crash and receipt cases in `test_recovery.py` alongside `test_worker_usage.py`.
  [#553](https://github.com/microsoft/FreeHand/pull/553) [`6219d26`][pr553] post-turn hooks aren't a persistence boundary.

## Cancellation is separate from receipt delivery

- [#414](https://github.com/microsoft/FreeHand/pull/414) [`1824bda`][pr414] and
  [#617](https://github.com/microsoft/FreeHand/pull/617) [`eab472b`][pr617] informed CLI shutdown and final JSON. In the
  tested PR heads a separate session or nested `timeout` process could still write after direct SIGTERM. Use one
  cancellation path for both kinds of Bash, including the Bash owned by a linked worker. A signal wakes a helper;
  it must not re-enter agent locks on the main thread. Finish the interrupted turn while the session is still owned.
- [Claude Code's documented scope](https://code.claude.com/docs/en/interactive-mode#background-bash-commands)
  inspired the Linux nested-group and `setsid` gate tests. `runtime/processes.py` is a local implementation:
  snapshot ancestry and session membership of the live `Popen`, verify start times, use pidfds where available,
  request TERM then escalate. Do not scan the environment, signal a recorded PID on restart, or assume a parent's
  exit proves all work stopped. The operation ID associates workers with a launch, not authority to signal a PID.
- Local fault injection for #414 and #617: Python may expose pidfd calls that the kernel cannot implement.
  Recheck the live start identity before falling back to a PID signal on `ENOSYS` or `ENOTSUP`, never on a
  permission error. Without usable process enumeration, TERM can lose the leader while a same-group child
  keeps running. Check the live `Popen` and its group, send one group KILL and report cleanup unverified;
  do not delay and then signal a possibly reused group ID. Retest `test_worker_stop.py` with unavailable
  primitives, denied signals, leader loss during enumeration and a TERM-ignoring child. These Linux tests
  simulate missing facilities; they do not establish native behavior on another OS.
- This is best effort. Processes that escaped before enumeration, fork races, inaccessible descendants, external
  build services and remote work cannot be guaranteed contained. Other platforms have group-only fallback. For
  supervised runs a [systemd unit](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html#KillMode=)
  remains a stronger boundary. Active worker counts describe session locks, **not** a process census.
  Keep `tests/test_worker_stop.py`, `tests/test_worker_usage.py`, `tests/test_stop_under_lock.py`.

## Inspection and notices

- [#751](https://github.com/microsoft/FreeHand/pull/751) [`db839cd`][pr751] inspired recent exits. Use the same local `/ps`
  in terminal and browser, and list goal-associated receipts in `/goal`. A bounded journal tail is a view, not the
  source of truth for pending work. Do not intercept macro expansions as job commands.
- Recheck replay as well as live stops when integrating #414 or #751. A stopped Bash command may now have
  both a stop request and a journaled exit code. Browser history must keep its output and show `stopped` as
  the terminal does, without relabeling timeouts or ordinary failures. Run the replay cases in `test_server.py`
  and `test_web_e2e_a_command_stopped_by_the_person_reads_stopped_not_failed` in Chromium.
- [Codex markers](https://github.com/openai/codex/blob/1009efd55b938f3e7c7e04d2ca19e4e54b2d389d/codex-rs/core/src/tasks/mod.rs#L99-L149)
  suggested distinguishing a stop from a person interrupting the conversation. Our marker and bounded receipt list
  are request-local and survive restart separately from editable context. Test `tests/test_goals.py`, `test_recovery.py`
  and the goal and background Chromium cases. This does not add a permanent prompt or an acknowledgment tool.

## Planned owner transfer (controller API only)

`Controller.handoff(grace_s=30)` closes admission to new work, interrupts any pending provider exchange and gives
already dispatched commands a shared monotonic deadline. It waits for the controller thread, escalating to normal
stop at the deadline. The grace is not a deadline on cleanup itself. A false return means **do not take over**:
a caller must check ownership again, never infer permission to continue. A true return is not a reservation: the
next submission must still acquire the session lock. It is also not a successful-save receipt: check `turn_end`
for errors. Local fault injection found that a failed pause write can leave `active` on disk despite release.
The new owner still needs explicit resume. No automatic resume or live process reattachment. Use
`Controller.interrupt()` for immediate stop, even during a drain. No existing controller script is rewritten.

This distinction is informed by the [Agents SDK turn boundary](https://github.com/openai/openai-agents-python/blob/afd5c58032ff4baa48659ec278f1eeea20e94c4b/src/agents/run_internal/run_loop.py#L1799-L1819),
not an implementation of `after_turn`: even the next tool of the same response must not start. Retest with
`tests/test_handoff.py` before changing admission, goal pause, or controller queue handling. Local `turn_end`
interleavings found two admission gaps: collect unsent steering and deferred input together at idle, including
attachments, and close title admission under the same controller lock. Stop an outstanding title request even
when the main turn has already finished. Check `tests/test_server.py` for ordinary title and queue behavior.

Local positive-grace tests found that an already launched worker CLI could otherwise issue new calls and
commands inside a draining Bash operation. In a managed session with `flock`, the first Bash launch of the turn
publishes a locked `.state/worker-admission` file keyed by that operation's UUID. Linked headless workers in the
same home inherit the root link, including through nested workers. Check it before provider and tool dispatch.
Handoff or owner exit releases the lock; a later owner's different UUID cannot reopen the old turn. The unlocked
file alone grants nothing. This is cooperative admission, not containment of arbitrary shell scripts, stripped
environments, older workers, or remote work. Already admitted exchanges may settle; the lead still enforces its
shared deadline. Retest `test_worker_stop.py` with a delayed worker launch, two calls, and two sibling commands.

[pr414]: https://github.com/microsoft/FreeHand/commit/1824bdab7594e9a98b3fd6c0daab3b0b2f6f85c5
[pr456]: https://github.com/microsoft/FreeHand/commit/5a7e23bbab195eae33db0fe28cea5fb13d8730d8
[pr617]: https://github.com/microsoft/FreeHand/commit/eab472bcd726389475e7779331215441f05e7338
[pr553]: https://github.com/microsoft/FreeHand/commit/6219d262fe83a4a79ffbca2d2043adf4244b7e16
[pr587]: https://github.com/microsoft/FreeHand/commit/ff2aa9ad3466de7d37d1dfd005cc6e4b12614a37
[pr623]: https://github.com/microsoft/FreeHand/commit/2285506154953bfd543626d7bb17deaa88ade1db
[pr751]: https://github.com/microsoft/FreeHand/commit/db839cd59096ce857b25ab17425dbf3649cfa3c2
[pr607]: https://github.com/microsoft/FreeHand/commit/575c9bf73ca1757f6634e12ded6974e50211b1ea
[pr687]: https://github.com/microsoft/FreeHand/commit/d4e7ae9b712148d2b37eb612d421f3a33a5e2d88
