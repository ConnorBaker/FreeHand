# Maintaining the execution fork

Keep `main` a fast-forward-only mirror of [Microsoft FreeHand](https://github.com/microsoft/FreeHand).
`experiment/freehand-next` is rebased onto `80ebbba`. `experiment/freehand-goals` at `38ef64e` is the reference
for the prior implementation, not a branch to merge. Compare future changes from the common ancestor with
`git diff upstream/main...HEAD`. Keep local instructions and profiles opt-in.

- Keep upstream's context UI, bounded snapshots, export and attachment numbering, session picker, language
  catalogs, Persistent reasoning and browser drafts. Integrate goal and job commands into those paths.
- Keep progress updates, structured questions and next-question suggestions global. For unconfirmed WebSocket
  sends, inherit only a missing session preference; never override an explicit opt-out or a spending cap.
- Browser conversation-only rewind can proceed during a pending text checkpoint without adding a model note.
  Serialize message records with late callbacks. Keep file restoration exclusive, and preserve overlap evidence
  when a peer's file history rotates. Child workers must not open independent undo boundaries in the same folder.
- An accepted context-exhausted response counts toward usage but must not dispatch partial calls. Preserve
  steered input, concurrent edits, Persistent deadlines and operation receipts through compaction or restart.
- Preserve structured headless errors and `--fork -p`. Keep attribution, verified process exits, and invocation
  usage separate from session totals. A fork must not duplicate a goal or inherit the source's parent. A new
  headless fork belongs to its caller; subtract copied usage from worker totals, not from the session cost cap.
- Validate edits before adoption. Keep upstream's post-edit tail and attachment snapshots through interrupted
  saves, recovery and rollback. Never repair an edit or roll back a summary in place of a terminal stop.
- Recheck the saved route under session ownership, even for a same-format switch. Reconcile native batches
  before provider conversion and publish the checkpoint only after the matching configuration is in place.
  Preserve stable busy forks. See `test_history_mutations` and `test_session_connection_move`.
- Never infer command success from a saved PID or a missing exit. Keep the admission cutoff and bounded
  request hold independent of UI presentation.
- Keep provider decisions in `runtime/failures.py`, retry scheduling and durable stop checkpoints in the agent,
  and receipt inspection in `stops.py`. `test_retry`, `test_provider_stops`, `test_hold_jobs` and
  `test_conversation_stop` exercise different boundaries. Use offline providers only.
- Distinguish a failed model call from a new `--resume ID -p` message and from `/goal resume`. Never turn a
  refusal into a retryable error, even if the stream breaks after the decision or writing the receipt fails.
  A retry that ends in a prompt rejection must remove only the unaccepted inputs, not earlier identical text
  or completed tool results. For headless runs check the CLI exit, final status and supervision decision.
- Do not migrate older experimental profiles, goals, traces or diagnostics on startup. Keep older sessions
  separate when comparing versions; use a fresh `FREEHAND_HOME` for trials. No automatic data migration.

## Reconstruction boundaries

The fork keeps upstream's context viewer, transcript editor and whole-file revert. The old custom context
inspector, edit replay UI, selective revert, Support drafts and planned controller handoff are not part of
this branch. Stop diagnostics are local and on demand. If the final receipt is missing, report the saved
checkpoint or surviving refusal event as incomplete without inferring job or worker links. Pre-scope goals
are not resumable here.

## Contributions

These contributor patches were adapted in the original fork. The last column identifies the original local
integration, not commits to apply again. Keep the source revisions pinned even when a contributor rebases.

### Upstream status at `80ebbba` (2026-12-30)

Of the 24 PRs below, 16 were open (including drafts [#687][pr687] and [#748][pr748]). The 90 upstream commits
since `5052c5e` include the Astra instruction prefix, question guidance and HTTP 413 distinction. Use upstream's
implementations with the fork's ChatGPT reasoning and provider-specific overflow handling, not the old backports.

- **Merged:** [#901][pr901] (`8692b99`), [#957][pr957] (`c692cea`), [#966][pr966] (`5bd17b2`) and
  [#975][pr975] (`217ec77`).
- **Closed without merging:** [#604][pr604], [#906][pr906], [#773][pr773] and [#894][pr894]. We retain named
  headless agents and per-invocation usage. See [#700](https://github.com/microsoft/FreeHand/issues/700) and
  [#893](https://github.com/microsoft/FreeHand/issues/893).

### Original sources

| Change | Upstream PR and author | Source revision | Local commit |
| --- | --- | --- | --- |
| Native transcript validation | [#639][pr639] · vbp1 | [`942911a65b1d`][src639] | `c1191cb` |
| Responses context estimate | [#748][pr748] · McHersheys | [`fe6b19507a4e`][src748] | `c1191cb` |
| Rollback after a rejected edit | [#604][pr604] · RealThanhNguyxn | [`0dbe247af1d0`][src604] | `307215d` |
| Named headless agents | [#773][pr773] · barnuri | [`69afcaf20382`][src773] | `bc29d1b` |
| Per-invocation counters only | [#894][pr894] · barnuri | [`9c2eb5e2fadc`][src894] | `5275e5f` |
| Terminal and browser goals | [#687][pr687] · alzahrani-khalid | [`d4e7ae9b7121`][src687] | `31fd1f7` |
| Managed background Bash | [#607][pr607] · vbp1 | [`575c9bf73ca1`][src607] | `3dc565c` |
| Validate per-model options | [#214][pr214] · Lumea-art | [`e49ed3812f80`][src214] | `128c60b` |
| Keep explicit windows on refresh | [#573][pr573] · Vadim Ponomarev | [`81afb7b8da1e`][src573] | `08e00fc` |
| Keep effort on same-model resume | [#975][pr975] · dancvv | [`227d57ecff42`][src975] | `08e00fc` |
| Alternating trace writers | [#569][pr569] · vam | [`8505f99ed246`][src569] | `9d8ea24` |
| Truncated trace records | [#347][pr347] · RickyYii | [`b6d429e59f9f`][src347] | `9d8ea24` |
| Explain skipped summaries | [#948][pr948] · mdsvr | [`ca450db3c106`][src948] | `c760a35` |
| Detect context overflows | [#817][pr817] · Eric (Mingdong) Tan | [`8719982c50f1`][src817] | `c760a35` |
| Usage-based window fallback | [#633][pr633] · Thomas F Steeples | [`8587a7d16724`][src633] | `c760a35` |
| Repair rejected continuations | [#906][pr906] · yophon | [`d8662a88286a`][src906] | `c760a35` |
| Omit rejected reasoning | [#957][pr957] · v1nzzfeat-bit | [`9617eafdd508`][src957] | `c760a35` |
| Transient HTTP 429 backoff | [#977][pr977] · dancvv | [`95587ea23941`][src977] | `af774f7` |
| Unsent browser drafts | [#901][pr901] · v1nzzfeat-bit | [`0b62380e0793`][src901] | `9a1bd0f` |
| Post-edit input checkpoints | [#966][pr966] · kaluli123123 | [`3f6518b5353d`][src966] | `9a1bd0f` |
| Repeated trace entries | [#494][pr494] · feiiiiii5 | [`945a60e3b054`][src494] | `9b81b6e` |
| Responses cache identity | [#950][pr950] · daierenao | [`f2f10e27cb0e`][src950] | `9b81b6e` |
| Diagnostic effort | [#269][pr269] · gezerui888 | [`b6785413335a`][src269] | `9b81b6e` |
| Responses WebSocket reuse | [#951][pr951] · mdsvr | [`7ad2adcc7c50`][src951] | `3b17c76` |


[pr977]: https://github.com/microsoft/FreeHand/pull/977
[src977]: https://github.com/microsoft/FreeHand/commit/95587ea239410619eef1593952f6cab0aebeb152
[pr901]: https://github.com/microsoft/FreeHand/pull/901
[src901]: https://github.com/microsoft/FreeHand/commit/0b62380e07935b253ab7c6b54db434b0b7a8308a
[pr966]: https://github.com/microsoft/FreeHand/pull/966
[src966]: https://github.com/microsoft/FreeHand/commit/3f6518b5353daf66217d96ab12205ebb1303b4b9
[pr494]: https://github.com/microsoft/FreeHand/pull/494
[src494]: https://github.com/microsoft/FreeHand/commit/945a60e3b0546036c1cf1f4b60250cf7b47b977d
[pr950]: https://github.com/microsoft/FreeHand/pull/950
[src950]: https://github.com/microsoft/FreeHand/commit/f2f10e27cb0e1c7313422bf559e81f88d1e1efb1
[pr269]: https://github.com/microsoft/FreeHand/pull/269
[src269]: https://github.com/microsoft/FreeHand/commit/b6785413335af0d5d3cf1c7acb8eec3c5361a5ae
[pr951]: https://github.com/microsoft/FreeHand/pull/951
[src951]: https://github.com/microsoft/FreeHand/commit/7ad2adcc7c50fc7d4d3246b7224b3ffe8eb8fc00
[pr639]: https://github.com/microsoft/FreeHand/pull/639
[src639]: https://github.com/microsoft/FreeHand/commit/942911a65b1d07e41904aef389e15155d584f5eb
[pr748]: https://github.com/microsoft/FreeHand/pull/748
[src748]: https://github.com/microsoft/FreeHand/commit/fe6b19507a4eeded05461e8221d0b2e184619df1
[pr604]: https://github.com/microsoft/FreeHand/pull/604
[src604]: https://github.com/microsoft/FreeHand/commit/0dbe247af1d027402958e81c2bd31d5cd2ba803f
[pr773]: https://github.com/microsoft/FreeHand/pull/773
[src773]: https://github.com/microsoft/FreeHand/commit/69afcaf203826be1a8550764d1bbe72d9b4233b1
[pr894]: https://github.com/microsoft/FreeHand/pull/894
[src894]: https://github.com/microsoft/FreeHand/commit/9c2eb5e2fadcb1b60ea62303b06d33f3f07170c0
[pr687]: https://github.com/microsoft/FreeHand/pull/687
[src687]: https://github.com/microsoft/FreeHand/commit/d4e7ae9b712148d2b37eb612d421f3a33a5e2d88
[pr607]: https://github.com/microsoft/FreeHand/pull/607
[src607]: https://github.com/microsoft/FreeHand/commit/575c9bf73ca1757f6634e12ded6974e50211b1ea
[pr214]: https://github.com/microsoft/FreeHand/pull/214
[src214]: https://github.com/microsoft/FreeHand/commit/e49ed3812f80d3940a24ee97298a797d13b097a8
[pr573]: https://github.com/microsoft/FreeHand/pull/573
[src573]: https://github.com/microsoft/FreeHand/commit/81afb7b8da1e572e2b991a6a45975b7bfef9bb61
[pr975]: https://github.com/microsoft/FreeHand/pull/975
[src975]: https://github.com/microsoft/FreeHand/commit/227d57ecff4259f6d0013f32b1a75120b90125a0
[pr569]: https://github.com/microsoft/FreeHand/pull/569
[src569]: https://github.com/microsoft/FreeHand/commit/8505f99ed246409bad0f1eb99cdb297fe020bd89
[pr347]: https://github.com/microsoft/FreeHand/pull/347
[src347]: https://github.com/microsoft/FreeHand/commit/b6d429e59f9f585ba641146f69181c6a57407836
[pr948]: https://github.com/microsoft/FreeHand/pull/948
[src948]: https://github.com/microsoft/FreeHand/commit/ca450db3c106ef5eb529905900cef0392cc6f4e6
[pr817]: https://github.com/microsoft/FreeHand/pull/817
[src817]: https://github.com/microsoft/FreeHand/commit/8719982c50f1bd527d1fc766c54a83cd6abe55ea
[pr633]: https://github.com/microsoft/FreeHand/pull/633
[src633]: https://github.com/microsoft/FreeHand/commit/8587a7d1672452647a1a08979c858a47e4337ae5
[pr906]: https://github.com/microsoft/FreeHand/pull/906
[src906]: https://github.com/microsoft/FreeHand/commit/d8662a88286a16e3133005fc1931d446321c78ab
[pr957]: https://github.com/microsoft/FreeHand/pull/957
[src957]: https://github.com/microsoft/FreeHand/commit/9617eafdd50877412275415a4b45c0f60a862daf
