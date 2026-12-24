# Optional Astra setup for this fork

Installing FreeHand alone does **not** install this profile. From a checkout of
[ConnorBaker/FreeHand](https://github.com/ConnorBaker/FreeHand), review the
[settings](../profiles/astra/config.json), [global instructions](AGENTS.global.md) and
[role files](../profiles/astra/agents) first. The instructions include NixOS and Bash 5.3 examples.

```sh
nix profile install .  # once; omit if this fork is already installed
nix run .#install-astra-profile -- --dry-run
nix run .#install-astra-profile
freehand login         # sign in locally on each device, if not already signed in
freehand agent list
freehand
```

Without Nix, install this checkout, then use `python3 -IB scripts/install-astra-profile.py --dry-run`
(Python 3.10 or later). Omit `--dry-run` to apply. For an isolated trial, set `FREEHAND_HOME` to a new
private directory before running these commands. Do not use the upstream install script to install this fork.

## What changes

The installer merges only the profile keys into `$FREEHAND_HOME/config.json` (default `~/.freehand/config.json`).
Select the standard OpenAI Responses connection first. If a named connection is active its model settings
are updated too. If the saved connection and top-level settings disagree about the service or contain
conflicting `model_options`, reconcile them before installing. The installer stops rather than discarding
connection-specific options. Project trust, other connections, other models and compaction overrides are retained.
The installer copies the global instructions to `AGENTS.md` and four roles to `agents/` in that home. These
files are replaced, not concatenated. Roles are instructions for headless sessions, not permission boundaries.
No automatic sync. It never copies credentials, discovery caches, project paths, transcripts or history.

Run without concurrent settings edits. Before replacing anything, it saves the original changed files under
`astra-backup-…/` inside that home. Writes are atomic **per file**, not across the whole set. Restore individual
files from the printed backup to undo replacements; remove newly created files listed in the preview separately.
Rerunning with the same settings does not create another backup. Existing sessions keep their own settings.

## Why 272k?

`model_options.gpt-6.3-astra` selects `max` fixed reasoning effort and a **local** window of 272,000 tokens,
including on a fresh device with no cached model list. This does not grant access, change a service's limit or
cap the size of every request. The [public model page](https://developers.openai.com/api/docs/models/gpt-6.3-astra)
lists 1,050,000 tokens total and separate long-context prices above 272,000 input tokens. A plan or deployment
may offer less. Check your connection before raising a budget. No global context-window override is installed.

Use `/context view` to inspect the current context. Reassess around 160–180k or before a large input; retain
necessary evidence. The preset opts into [lossy automatic summaries](config.md#optional-context-compaction)
for **all** models. With this window, the trigger is above `min(220000, 272000 - 32768) = 220000` estimated
tokens. It retains about 50,000 recent tokens at safe boundaries. Summarization uses the model and can cost
extra. Use `compaction.model_overrides` to vary budgets by provider/model. The preset also selects the dark theme.

## Remote machines

For browser sign-in over SSH, forward the callback on your own computer:

```sh
ssh -L 1455:127.0.0.1:1455 user@host
# Inside that SSH session:
freehand login --no-browser
```

Open the printed link on the computer running SSH. Do not share the URL or copy `auth.json`. For API billing
instead, use `freehand login openai` and verify the active connection with `freehand status`. Check that your
connection offers Astra with `freehand models` before starting work. The installer makes no network requests.

## Cost display

For new calls the built-in estimate uses the published standard API rates (USD per million tokens,
30-minute cache writes): input/cached read/write/output **8 / 0.40 / 10 / 40**, or **16 / 0.80 / 20 / 60**
for the full request above 272,000 input tokens. The window preference doesn't set that pricing boundary.
Plan usage is an API equivalent, not a subscription invoice. Other tiers, discounts and retention periods can
differ. No past calls are repriced and unknown past spending stays unknown.

## Checking the connection

`freehand check --model gpt-6.3-astra --effort max` explicitly tests Astra. This **sends live requests**
using the configured connection and can incur charges. On the ChatGPT sign-in route plain `freehand check`
still prefers the diagnostic model `gpt-6.1-sol` when offered. Omitting `--effort` uses the selected model's
resolved effort. Both `--effort max check` and `check --effort max` are parsed; the model must support it.

The previous check could send `low` for the tool test, `high` for the reasoning round trip and report that
no developer meter was present in the saved transcript. That was a diagnostic issue, not evidence that a
regular Astra session ignored `max`. The fork keeps meters on requests, not in editable conversation history.
