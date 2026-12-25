# Optional Astra and Mistral setup for this fork

This profile keeps OpenAI Responses with `gpt-6.3-astra` as the default and adds a separate Mistral Chat
Completions connection for Flash and Nano. It does not change how you sign in to OpenAI. The installer name
`install-astra-profile` is unchanged.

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
Select the standard OpenAI Responses connection first. Its named profile is updated too, or created from
existing flat settings so you can switch back. Reconcile conflicting service or `model_options` settings in
the active connection and top-level config before installing. Unrelated models, connections, project trust
and compaction overrides are retained.

A new **Mistral** connection uses `https://api.mistral.ai/v1`, `MISTRAL_API_KEY` and Flash by default.
Its saved picker list contains Flash and Nano, so no model discovery is needed. A single existing match
on provider, endpoint, authentication, key variable and gateway keeps its name, default model and other
options. The installer extends an existing saved list but leaves automatic discovery alone. It stops on
ambiguous matches or a conflicting connection ID rather than changing where credentials are sent.

The installer copies the global instructions to `AGENTS.md` and four roles to `agents/` in that home. These
files are replaced, not concatenated. Roles are instructions for headless sessions, not permission boundaries.
No automatic sync. It never copies credentials, discovery caches, project paths, transcripts or history.

Run without concurrent settings edits. Before replacing anything, it saves the original changed files under
`astra-backup-…/` inside that home. Writes are atomic **per file**, not across the whole set. Restore individual
files from the printed backup to undo replacements; remove newly created files listed in the preview separately.
Rerunning with the same settings does not create another backup. Existing sessions keep their own settings.

## Run Mistral without changing the default

With an existing OpenAI sign-in, use `freehand login mistral` **without** `--default` once if you need to
save a Mistral key. Alternatively, set `MISTRAL_API_KEY` in your environment. Never put the key in the profile.
For a one-off session, use:

```sh
freehand --provider openai-chat --api-base https://api.mistral.ai/v1 \
  --api-key-env MISTRAL_API_KEY --model mistral-5-flash
```

Substitute `mistral-5-nano` for Nano. With this profile the command uses `max`; add `--effort low` or
`--effort high` to override it. The explicit route and key variable must uniquely match a saved connection
with options for the model. This selection is in memory only. In the browser, browsing the Mistral group
does not change your default, but **picking a model from another connection** on the new-conversation page
does. Pick Astra under OpenAI again to switch back. Existing sessions stay on their original connections.

## Per-model budgets

| Model | Effort | Local window | Summarize above | Reserve | Keep recent |
| --- | --- | ---: | ---: | ---: | ---: |
| `gpt-6.3-astra` | `max` | 272,000 | 220,000 | 32,768 | 50,000 |
| `mistral-5-flash` | `max` | 1,048,576 | 400,000 | 65,536 | 150,000 |
| `mistral-5-nano` | `max` | 1,048,576 | 400,000 | 65,536 | 150,000 |

The versioned IDs `mistral-5-0-flash` and `mistral-5-0-nano` have the same settings. The windows and efforts
are connection-specific `model_options`. [Compaction](config.md#optional-context-compaction) is enabled for
the profile, but its token budgets are keyed by exact `provider/model` under `compaction.model_overrides`.
These keys name a protocol, not a hostname. A gateway using the same protocol and exact model ID also gets
that budget. The trigger is the smaller of the threshold and the session's window minus the reserve.
Summaries are lossy, cost a model call and retain recent tokens at safe message boundaries.

The old Astra-only preset applied 220k to every model, including ones with much larger windows. The
installer removes the previous preset's matching global budgets when upgrading. It preserves customized
fallbacks. Without a custom fallback, other models use their own known window minus Freehand's default
16,384-token reserve, not Astra's 220k. The installer also sets the dark theme.

## Why 272k?

`model_options.gpt-6.3-astra` selects `max` fixed reasoning effort and a **local** window of 272,000 tokens,
including on a fresh device with no cached model list. This does not grant access, change a service's limit or
cap the size of every request. The [public model page](https://developers.openai.com/api/docs/models/gpt-6.3-astra)
lists 1,050,000 tokens total and separate long-context prices above 272,000 input tokens. A plan or deployment
may offer less. Check your connection before raising a budget. No global context-window override is installed.

Use `/context view` to inspect the current context. Reassess Astra around 160–180k or before a large input;
retain necessary evidence.

## Why 400k for Mistral 5?

On 2026-12-25, Mistral's Vibe Code catalog returned `parameters.auto_compact_threshold = 400000` for both
Flash and Nano. The profile uses that model-specific value, not Vibe's generic fallback. See the
[Vibe configuration reference](https://docs.mistral.ai/vibe/code/cli/configuration-reference) and the
[Vibe source revision][vibe-catalog]. This is a summarization policy, not an API context limit or a
[pricing threshold](usage.md#mistral-5-api-prices). The reserve and recent-history budgets are Freehand
profile choices. The installer uses the checked-in values without contacting Mistral.

[vibe-catalog]: https://github.com/mistralai/mistral-vibe/commit/41cad90b80efbb33d2f6f6d23acca4cdef74d737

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
