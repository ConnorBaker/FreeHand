# Maintaining the Freehand fork

Keep `main` and `origin/main` for fast-forwards to **Microsoft `upstream/main` only**. Never advance
`main` to the fork tip. Integrate, test and document fork changes on `experiment/freehand-goals`.
If a mirror update is not a fast-forward, stop and review the divergence rather than forcing a push.

The [README](../README.md#what-this-fork-changes) lists the features and their sources. For an upstream update,
compare against the common ancestor to measure what the fork adds. With a current `upstream/main`, run:

```bash
git diff --stat upstream/main...HEAD
git rev-list --left-right --count upstream/main...HEAD  # upstream-only, then fork-only
```

Check [interruption recovery](interruption-recovery.md#when-updating-freehand) before replacing local changes.

## December 2026 integration review

The fork was rebased onto [Microsoft `c735295`][dec-main]. The 36 non-merge commits through the former
`51b0487` were replayed in order, ending at `f3739d1`. The one merge brought in an older upstream revision
and had no separate resolution to preserve. The [README](../README.md#what-this-fork-changes) pins the
contributor revisions for the original series and the subsequent adaptations. The older comparison below is
historical, not the current distance from Microsoft.

### Follow-up integrations

- **HTTP 429** ([#977](https://github.com/microsoft/FreeHand/pull/977), dancvv): use the contributor’s
  numeric-code normalization, nested gateway error checks and longer 429 backoff. Clamp the generated delay
  *after* jitter; otherwise a nominal 60-second ceiling can become 66. Keep `Retry-After` separate and charge
  waits against the existing retry budget. Check `test_retry.py` and `test_providers.py`.

- **Declined prompts** (fork-only): classify both HTTP and stream errors before retry, edit rollback or
  compaction recovery. Track submissions by occurrence until the next accepted call. Keep the journal and
  prevent auto-titles and suggestions from resending refused input. Check `test_retry.py`, `test_compaction.py`
  and the loopback controller in `test_server.py`. This is separate from #977 and from output refusals.
  The `db9cf40` writer saved a flagged request as an ordinary error. On upgrade, require an unchanged
  transcript and matching journal tail before excluding consecutive declines; do not mutate on inspection.
  Keep the visible history and compute the same boundary for rewind. Check `test_state_recovery.py` (including
  headless continuation), `test_interactive.py` and Chromium `test_web_e2e_more.py` against the exact no-code
  diagnostic.

- **Selective revert** ([#970](https://github.com/microsoft/FreeHand/pull/970), orhansonmeztr): reuse
  the turn's inverse merge and treat unattributed changes as conflicts. The fork replaces blind `force` with
  a review of the session, checkpoint range, selection, modes and blob IDs. Recompute under the snapshot lock;
  bind put-back to the overwrite receipt and check every target, including files that should be absent.
  This lock coordinates Freehand clients, not arbitrary editors during writes. Check `test_snapshots.py`,
  `test_rewind_preview.py`, `test_gitflow.py` and Chromium `test_web_dialogs.py`.

- **User input** ([#901](https://github.com/microsoft/FreeHand/pull/901), v1nzzfeat-bit; [#966][rollback],
  kaluli123123): adapt withdrawal and save ordering, not the upstream replacement of rewind or the duplicate
  message list in metadata. See [queued input](interruption-recovery.md#queued-user-input) for crash windows,
  duplicate messages, differences from the source revisions and tests.

- **Trace deltas** ([#494](https://github.com/microsoft/FreeHand/pull/494), feiiiiii5): count unmatched
  occurrences in order and retain this fork's `before` **and** `after` lists. `abaca` → `a` removes `baca`,
  not `bc`. Test both directions and reorder-only edits in `test_calltrace.py` and `test_contextlog.py`.
- **Cache identity** ([#950](https://github.com/microsoft/FreeHand/pull/950), daierenao): normalize compact
  and hyphenated UUIDs only at the Responses wire boundary. Preserve safe custom keys and stored IDs. Omit
  both fields for disabled caching or invalid header values, including on WebSockets. See `test_transport.py`.
- **Check effort** ([#269](https://github.com/microsoft/FreeHand/pull/269), gezerui888): adapt the shared
  argument destination, validation and model settings. Also pass the resolved effort to the direct round trip
  and inspect successful traced input, not saved history, for developer meters. `test_providers.py` checks
  both flag positions and deliberately removes the meter to verify the failure case.

- **WebSocket reuse** ([#951](https://github.com/microsoft/FreeHand/pull/951), mdsvr): keep the contributor's
  per-provider idle socket, expiry checks and handshake diagnostics. Do **not** use a transparent redial:
  a loopback server received `response.create` before disconnecting, and both the old HTTP fallback and
  the proposed reconnect could send it again with retries off. Stop on an unconfirmed send, keep the failed
  trace attempt separate from completed usage, and recover unknown spending from the journal. Explicit
  connection-limit errors use counted retries; switching transports never resets the stream or wait budget.
  Dispose on handoff, deletion, shutdown, session or API change. Check `test_websocket_reuse.py`,
  `test_retry.py`, `test_stream_stall.py`, `test_steering.py`, `test_handoff.py` and `test_server.py`.

- **Mistral 5 Flash and Nano** (fork-only): supplement the offline snapshot for the four direct model IDs;
  don't refresh unrelated catalog entries. Check the [API rates and examples](usage.md#mistral-5-api-prices)
  against Mistral's [pricing](https://docs.mistral.ai/inference/pricing) and the supported efforts against
  the [Flash](https://huggingface.co/mistralai/NemoChonk-Flash-422B-A24B-Preview#reasoning-effort) and
  [Nano](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview#reasoning-effort) model cards.
  Recheck Mistral's [mixed stream and replay format](https://docs.mistral.ai/inference/conversations/reasoning)
  through a tool round trip and restart (`test_mistral.py`), and the picker in `test_web_model_metadata.py`.
  For the [profile thresholds](astra.md#why-400k-for-mistral-5), check `parameters.auto_compact_threshold`
  in Mistral's `GET /v1/model-catalog?surface=vibe-code` for both IDs and their aliases. Keep that check
  separate from installation and the offline tests; the generic fallback is not a model-specific value.

### What to verify at the boundaries

- **One execution, one outcome.** Upstream #570 deduplicates replayed stream items before tool dispatch.
  The fork's batch journal handles a *different* failure: a stopped process after dispatch. Neither replaces
  the other. Check HTTP and WebSocket replay, then stop before and after a tool result (`test_recovery.py`).
- **Native history.** Keep #400 message phases and #237's ordering of newly appended images after the current
  tool exchange. On rejection, discard the new image, not the command, result or later user input. Keep the
  rollback boundary across a restart. Only prune reasoning the provider removed from the accepted input;
  a later manual edit or a new response with the same ID must survive (`test_runtime.py`, `test_recovery.py`).
- **Ownership.** #930's platform locks must cover readers that check ownership, worker admission, rewind,
  provider conversion and the trace writer. A second owner must pick up the latest trace prefix, even after
  a torn write, without dropping the edit history (`test_worker_stop.py`, `test_calltrace.py`,
  `test_history_mutations.py`). Windows remains a preview; stopping a process tree there is best effort.
- **Questions and goals.** #971 adds a tool only to interfaces that accept answers. A blocking question must
  release on stop or handoff. An asynchronous answer arriving at idle must not disappear into an already
  drained queue. Reporting a finished goal exposes no tools. Test with `test_user_input.py`, `test_handoff.py`,
  `test_goals.py` and the browser tests for questions, goals and rewind.
- **Model settings.** #938 applies options when switching models. Repeating the saved model preserves session
  effort; a temporary switch must not persist its window on refresh. Discovery must respect explicit limits.
  Check `test_resume_model_window.py`, `test_context_window.py` and the [profile](astra.md) setup tests.
  `test_astra_profile.py` covers migration of the old global budget, one-off Chat routes, aliases, backups
  and isolation of the active connection. Keep the saved-list switch test in `test_web_model_picker_groups.py`
  offline and verify that installing twice does not change the profile or create a second backup.
- **Accounting.** Use the accepted request for context estimates. A fallback can need real input usage even
  when threshold summaries are off. Check both the cost cap and the goal token budget between parts of a split
  summary. On rejection, repair a stale retained attachment or reasoning item without modifying the rollback
  copy or paying for the summary again (`test_compaction.py`). API estimates do not reprice old sessions.

### Reviewed separately, not enabled

- [#554][device] uses a Codex client registration and backend, not simply a different UI for Freehand login.
  The [issuer metadata][issuer] reviewed for this update did not advertise a device authorization endpoint.
  Keep the existing Freehand sign-in and [SSH port forwarding](astra.md#remote-machines) instead of changing
  the service used for authentication, model discovery and plan usage.
- [#933][persistent] is not a higher fixed effort or a goal. Its API-key route needs a hosted clock, a 24-hour
  deadline and [stateless replay][deadline] through tool continuations. Looking up a deadline only in editable
  history cannot establish the original cutoff after an offline edit. A future opt-in implementation needs
  durable task identity, explicit renewal policy, and tests for resume, expiry, compaction and interruption.
- [#611][media] and [#628][audio] change what files can be sent and how media is represented in the prompt and
  transcript. The text preset does not opt into file uploads, new Responses fields or audio handling.
- [#746][reminders] and [#973][cost] overlap existing protections. Keep reminders request-local across
  providers and recover journaled spending even before a metadata save. Recheck the progress, history
  mutation and state recovery tests if replacing these paths.

[dec-main]: https://github.com/microsoft/FreeHand/commit/c7352958f512fe7b792576c13c24e6e7e1fc2909
[device]: https://github.com/microsoft/FreeHand/pull/554
[issuer]: https://auth.openai.com/.well-known/openid-configuration
[persistent]: https://github.com/microsoft/FreeHand/pull/933
[deadline]: https://developers.openai.com/api/docs/guides/persistent-reasoning
[media]: https://github.com/microsoft/FreeHand/pull/611
[audio]: https://github.com/microsoft/FreeHand/pull/628
[reminders]: https://github.com/microsoft/FreeHand/pull/746
[rollback]: https://github.com/microsoft/FreeHand/pull/966
[cost]: https://github.com/microsoft/FreeHand/pull/973

## Historical comparison: fork `621c175` and Microsoft `e8dfbed`

From the [common ancestor `d9feaa6`][base] to `621c175`, the fork changed **53 files (+7,250 / −476)**.
Of the 6,774 net new lines, 3,243 were tests, 2,996 were under `src/`, 311 were documentation and 224 were
Nix packaging and ignore rules. These figures predate the README update and global instructions snapshot.

| Feature group at each stage | Net source lines | Net test lines |
| --- | ---: | ---: |
| Transcript validation, estimation and rollback | 173 | 269 |
| Named agents and per-run usage | 101 | 95 |
| Goals and goal derivation | 513 | 494 |
| Managed Bash | 161 | 415 |
| Context inspector | 834 | 338 |
| Meters, worker totals, older traces and retries | 299 | 280 |
| Recovery, handoff and follow-up fixes | 915 | 1,352 |

The context inspector needs both terminal and browser views plus trace reconstruction. Recovery has to preserve
what ran, what the provider saw and what was billed across crashes, edits and multiple clients. The last two fixes
alone added 298 test lines for 90 net source lines.

At [Microsoft's `e8dfbed`][comparison], the fork had 33 commits not on upstream main (including one merge),
and upstream had six not in the fork: Windows preview ([#930][pr930]), deduplication of streamed Responses
items ([#570][pr570]), sidebar search ([#931][pr931]), Anthropic model listing ([#913][pr913]), Git discard
on symlinks ([#932][pr932]) and Electron packaging ([#937][pr937]). The Windows preview alone produced the
same seven conflicting files as a trial merge of all six commits.

Comparing those tips directly counts **both** sides (158 files, +7,902 / −4,319). To reproduce the fork's
changes alone at that point, use `git diff --stat d9feaa6 621c175`.

[base]: https://github.com/microsoft/FreeHand/commit/d9feaa6ac6102d75e39293385e6c9cf4fed4ab20
[comparison]: https://github.com/microsoft/FreeHand/commit/e8dfbed8698628f766c4ee719cbe7df94e4cf20e
[pr930]: https://github.com/microsoft/FreeHand/pull/930
[pr570]: https://github.com/microsoft/FreeHand/pull/570
[pr931]: https://github.com/microsoft/FreeHand/pull/931
[pr913]: https://github.com/microsoft/FreeHand/pull/913
[pr932]: https://github.com/microsoft/FreeHand/pull/932
[pr937]: https://github.com/microsoft/FreeHand/pull/937
