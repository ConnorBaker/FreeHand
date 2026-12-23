# Maintaining the Freehand fork

The [README](../README.md#what-this-fork-changes) lists the features and their sources. For an upstream update,
compare against the common ancestor to measure what the fork adds. With a current `upstream/main`, run:

```bash
git diff --stat upstream/main...HEAD
git rev-list --left-right --count upstream/main...HEAD  # upstream-only, then fork-only
```

Check [interruption recovery](interruption-recovery.md#when-updating-freehand) before replacing local changes.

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
