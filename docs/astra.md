# Optional Astra and Mistral setup for this fork

This profile keeps OpenAI Responses with `gpt-6.3-astra` as the default and adds a separate Mistral Chat
Completions connection for Flash and Nano. It does not change how you sign in to OpenAI.
Use `install-config` for both the initial installation and later updates. **The profile requests Fast and
extends the context window for Astra.** Both can increase usage. Pass `--no-fast` for Standard processing.

Installing FreeHand alone does **not** install this profile. Use a checkout of `experiment/freehand-next`
in [ConnorBaker/FreeHand](https://github.com/ConnorBaker/FreeHand), not the upstream mirror `main`.
Review the [settings](../profiles/astra/config.json), [global instructions](AGENTS.global.md) and
[role files](../profiles/astra/agents) first. The instructions include NixOS and Bash 5.3 examples.

```sh
nix profile install .  # once; omit if this fork is already installed
nix run .#install-config -- --dry-run
nix run .#install-config
freehand login         # sign in locally on each device, if not already signed in
freehand agent list
freehand
```

Without Nix, use `uv tool install --python 3.12 .` from this checkout. Preview the profile with
`uv run --no-project --python 3.12 python -IB scripts/install-config.py --dry-run`.
Omit `--dry-run` to apply. For an isolated trial, set `FREEHAND_HOME` to a new private directory first.
See [Run this fork](../README.md#run-this-fork) for the distinction from upstream installs.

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

The installer sets `retry_unconfirmed_websocket` to `true` on install and upgrade. If a WebSocket drops
before the service confirms a request, Freehand uses the [normal stream retries](config.md#retries-and-recovery)
without stopping background jobs. **The service may charge for both attempts.** Sessions with a spending cap
still stop. Sessions predating this setting inherit it when reopened with the updated executable. You do not
need to edit them or run `/refresh`. An explicit value in the session's `config.json` still takes precedence.

The installer sets `theme` to `dark`, replacing a previous theme. It copies the global instructions to
`AGENTS.md` and four roles to `agents/` in that home. These files are replaced, not concatenated.
Roles are instructions for headless sessions, not permission boundaries.
There is no automatic sync. The installer does not import credentials, discovery caches or session history.

Run without concurrent settings edits. Before replacing anything, it saves the original changed files under
`astra-backup-…/` inside that home. Writes are atomic **per file**, not across the whole set. Restore individual
files from the printed backup to undo replacements; remove newly created files listed in the preview separately.
Rerunning with the same settings does not create another backup. Existing sessions keep their own settings.
To adopt the 872,000-token window, 784,800-token threshold and configured tier in **one** existing Astra
session, use `freehand --resume ID --refresh-config` or type `/refresh` in that session. This
[refreshes the model settings](config.md#refresh-a-session), not the instructions already in its history.

## Fast mode

The preset sets `model_options.gpt-6.3-astra.service_tier` to `priority` for **new** sessions, including
named agents. This does not lower `max` effort or change the connection-wide tier, other models or Mistral.
To preview the **whole profile** with Standard speed instead, run:

```sh
nix run .#install-config -- --no-fast --dry-run
```

Omit `--dry-run` to apply. Repeat `--no-fast` on subsequent installs to keep Standard. The default install
(or `--fast`) restores the Fast request. For one session use `freehand --model gpt-6.3-astra --fast` or
`--no-fast`. In the terminal, `/fast` toggles the request for this run; `/fast status` shows the request
and the last reported tier.

[OpenAI Fast mode](https://developers.openai.com/api/docs/guides/fast-mode) accepts `priority` (the
[Codex catalog][catalog] spelling FreeHand uses) or `fast`. GPT-6.3 Astra supports Fast, not Ultrafast.
[ChatGPT/Codex pricing](https://learn.chatgpt.com/docs/pricing#speed-multipliers) lists **2×** included
usage and credits for Astra Fast, subject to plan terms and promotions. Longer histories can consume more.
Faster token generation doesn't guarantee a proportional improvement in elapsed time, especially during builds.

FreeHand uses the [plan API](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations),
not the Codex backend. On 2026-12-26 a ChatGPT sign-in advertised `priority` for Astra. A small streamed
comparison at `max` returned `service_tier: "default"` for **both** `default` and `priority` requests.
The literal `fast` alias returned HTTP 400. This verifies acceptance of `priority` on that connection,
**not delivery of Fast** or a speedup. Other plans, routes or times can differ.

`freehand check --model gpt-6.3-astra --fast` sends **live requests** and reports the agent response tiers.
Only a returned `priority` or `fast` confirms Fast. FreeHand doesn't retry without the tier or change
credentials to obtain it. See [processing tiers](config.md#responses-processing-tier).

## Run Mistral without changing the default

With an existing OpenAI sign-in, use `freehand login mistral` **without** `--default` once if you need to
save a Mistral key. Alternatively, set `MISTRAL_API_KEY` in your environment. Never put the key in the profile.
For a one-off session, use:

```sh
freehand --provider openai-chat --api-base https://api.mistral.ai/v1 \
  --api-key-env MISTRAL_API_KEY --model mistral-5-flash
```

Substitute `mistral-5-nano` for Nano. With this profile the command uses `max`, as it does for Astra; add
`--effort low` or `--effort high` to override it. The explicit route and key variable must uniquely match a saved
connection with options for the model. This selection is in memory only. In the browser, browsing the Mistral group
does not change your default, but **picking a model from another connection** on the new-conversation page
does. Pick Astra under OpenAI again to switch back. Existing sessions stay on their original connections.

## Per-model budgets

| Model | Effort | Local window | Summarize above | Reserve | Keep recent |
| --- | --- | ---: | ---: | ---: | ---: |
| `gpt-6.3-astra` | `max` | 872,000 | 784,800 | 87,200 | 50,000 |
| `mistral-5-flash` | `max` | 1,048,576 | 400,000 | 65,536 | 150,000 |
| `mistral-5-nano` | `max` | 1,048,576 | 400,000 | 65,536 | 150,000 |

The versioned IDs `mistral-5-0-flash` and `mistral-5-0-nano` have the same settings. The windows and efforts
are connection-specific `model_options`. [Compaction](config.md#optional-context-compaction) is enabled for
the profile, but its token budgets are keyed by exact `provider/model` under `compaction.model_overrides`.
These keys name a protocol, not a hostname. A gateway using the same protocol and exact model ID also gets
that budget. The trigger is the smaller of the threshold and the session's window minus the reserve.
Summaries are lossy, cost a model call and retain recent tokens at safe message boundaries.

The installer leaves unrelated cross-model fallback settings alone. Review them separately before installation.

## Why 872k?

The profile follows the **maximum configurable window**, not the short default or the advertised total.
On 2026-12-26 the plan `/v1/models` entry for `gpt-6.3-astra` reported `context_window: 272000`,
`max_context_window: 872000` and `auto_compact_token_limit: null`. The [Codex catalog][catalog] agrees.
The installer uses checked-in settings without discovery. A local setting neither grants access nor
caps every request. Verify the limits of your connection; no million-token request was used to test them.

| Setting | Former short preset | Current preset | Full API, confirmed 922k input |
| --- | ---: | ---: | ---: |
| `context_window` | 272,000 | 872,000 | 1,050,000 |
| `threshold_tokens` | 220,000 | 784,800 | 829,800 |
| `reserve_tokens` | 32,768 | 87,200 | 128,000 |
| `keep_recent_tokens` | 50,000 | 50,000 | 50,000 |

- [Codex model guidance](https://developers.openai.com/codex/models) and the [catalog][catalog] distinguish
  a 272k default from the 872k maximum. Codex [clamps the configured window][clamp], then [computes][math]
  its normal auto limit as 90% of that window (784,800). Its separate 95% usable cap is 828,400; don't
  multiply the two percentages. The 87,200-token margin accommodates estimates and a burst of tool results.
  This is a client policy, not a measured quality optimum. With the context meter, reassess around 600–650k
  or before a large input. Older, shorter sessions should use their own limits.
- The [API model specification](https://developers.openai.com/api/docs/models/gpt-6.3-astra) lists
  **1,050,000 total = 922,000 input + 128,000 output**. On a deployment that supports that input, a comparable policy
  starts summaries at 90% of **input**, leaving 92,200 input tokens plus the output reserve. 90% of the
  headline total would be 945,000, already above the input maximum. This is a derived setting, not an
  OpenAI recommendation. Neither the window nor the reserve is sent as `max_output_tokens`.
- FreeHand summarizes **above** the smaller of the threshold and window minus reserve, not a second
  subtraction from the threshold. It uses reported input plus estimates for additions when possible.
  A large paste can still overflow. Keeping 50k recent avoids raising the post-summary minimum; raise it
  if summaries lose important working state. Longer spans mean fewer summaries but bigger requests, more
  expensive cache refills, and potentially slower turns. [Changing the prefix][prefix] can lose cache hits.

For an isolated comparison, use a **new, idle session's** `config.json` before resuming: set `context_window`
there and merge the three token budgets into `compaction.model_overrides["openai-responses/gpt-6.3-astra"]`
with `compaction.enabled` true. For persistent changes, use `model_options.gpt-6.3-astra.context_window` in
settings and the active connection mirror, plus the same compaction override. Review the window
guidance in your own instructions. Reinstalling the profile restores the 872k window. The short preset
can be preferable when cost or latency matters more than uninterrupted history. Compare task correctness,
compactions, latency and actual plan usage on similar work.

Sources checked 2026-12-26, Codex 0.180.0:

[catalog]: https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/models.json
[clamp]: https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/src/model_info.rs#L20-L32
[math]: https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/openai_models.rs#L606-L630
[prefix]: https://developers.openai.com/api/docs/guides/keep-prefix-unchanged

## Static Vibe 3.2.9 settings for Mistral 5

The checked-in limits were reviewed against the public Vibe 3.2.9 [source revision][vibe-catalog]; the profile does
not contact Vibe or update automatically. The known-model table gives Flash and Nano a 1,048,576-token window,
text/image input and `low`, `high`, `max` reasoning. The reasoning-effort default remains a FreeHand choice: `max`
for both Mistral and Astra, rather than Vibe's catalog default.

On 2026-12-25, Mistral's Vibe Code catalog returned `parameters.auto_compact_threshold = 400000` for both
Flash and Nano. The profile uses that model-specific value, not Vibe's generic fallback. See the
[Vibe configuration reference](https://docs.mistral.ai/vibe/code/cli/configuration-reference) and the
[Vibe source revision][vibe-catalog]. This is a summarization policy, not an API context limit or a
[pricing threshold](usage.md#mistral-5-api-prices). The reserve and recent-history budgets remain Freehand
profile choices. The installer uses the checked-in values without contacting Mistral or Vibe.

[vibe-catalog]: https://github.com/mistralai/mistral-vibe/commit/41cad90b80efbb33d2f6f6d23acca4cdef74d737

## Remote machines

For browser sign-in over SSH, forward the callback on your own computer:

```sh
ssh -L 1455:127.0.0.1:1455 user@host
# Inside that SSH session:
freehand login --no-browser
```

Open the printed link on the computer running SSH. Do not share the URL or copy `auth.json`.

For API billing, save a key with `freehand login openai` and choose `"auth": "api_key"` for the OpenAI
connection before starting a new session. With the standard OpenAI endpoint and `auth: auto`, a ChatGPT
sign-in normally takes precedence. Saving a key does not switch an existing conversation. `freehand status`
lists available credentials; it does not establish which one signs a request. The installer works offline.

## Cost display

For new calls the built-in estimate uses the published standard API rates (USD per million tokens,
30-minute cache writes): input/cached read/write/output **8 / 0.40 / 10 / 40**, or **16 / 0.80 / 20 / 60**
for the full request above 272,000 input tokens. The window preference doesn't set that pricing boundary.
A direct OpenAI Responses call **served** as `fast` or `priority` doubles the corresponding estimate,
including cached reads and writes. An explicit `pricing_per_token` wins. A request for Fast alone does not
prove delivery; an absent tier uses the Standard estimate. The session's `log/journal.jsonl` records
`requested_service_tier` and returned `service_tier` on model calls when available. Plan usage is an API
equivalent, not a subscription invoice. Other tiers, discounts and retention periods can differ. No past
calls are repriced and unknown past spending stays unknown.

## Checking the connection

`freehand check --model gpt-6.3-astra --effort max` explicitly tests Astra. This **sends live requests**
using the configured connection and can incur charges. On the ChatGPT sign-in route plain `freehand check`
still prefers the diagnostic model `gpt-6.1-sol` when offered. Omitting `--effort` uses the selected model's
resolved effort. Both `--effort max check` and `check --effort max` are parsed; the model must support it.
