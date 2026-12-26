<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand. Give the model a freehand!" width="640">
  </picture>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FreeHand/"><img alt="Project Page" src="https://img.shields.io/badge/project_page-FreeHand-FF8A2A?style=for-the-badge&labelColor=0B0B0C"></a>
  <a href="https://arxiv.org/abs/2612.02442"><img alt="arXiv" src="https://img.shields.io/badge/arXiv-2612.02442-FF4A4A?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=0B0B0C"></a>
  <a href="https://pypi.org/project/freehand-ai/"><img alt="PyPI" src="https://img.shields.io/pypi/v/freehand-ai?style=for-the-badge&logo=pypi&logoColor=white&labelColor=0B0B0C&color=0E9FD8"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

<p align="center"><b>English</b> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.ja.md">日本語</a> · <a href="README.ko.md">한국어</a> · <a href="README.fr.md">Français</a> · <a href="README.es.md">Español</a></p>

# Freehand

> **Experimental fork: `experiment/freehand-goals`.** See [changes and sources](#what-this-fork-changes).
> Reserve `main` for unmodified [upstream Freehand][upstream].
> The paper and benchmark results below describe [upstream Freehand][upstream], not this fork.

<!-- agentopt-series-line:start -->
> 🧭 **Freehand is part of the AgentOpt series**, which covers each part of an agent system: [SkillLens](https://microsoft.github.io/SkillLens/) · [SkillOpt](https://microsoft.github.io/SkillOpt/) · [Resource2Skill](https://microsoft.github.io/Resource2Skill/) · [EnvOpt](https://microsoft.github.io/EnvOpt/) · [EvalOpt](https://microsoft.github.io/EvalOpt/) · **Freehand**. See the [AgentOpt series page](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series-line:end -->

<p align="center">
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/daily?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/weekly?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
</p>

**An agent harness that leaves the decisions to the model.**

Freehand gives a frontier model a runtime description of about 200 words, one `bash` tool, and control over its own
context. Against Codex, Claude Code, Gemini CLI, OpenCode, Pi and DeepSeek Harness, on five benchmarks with three model
families, it scored highest and cost least in every setting we ran, and it was fastest on average.

**Use it with a frontier model.** Freehand leaves the decisions to the model, so it pays off when the model can make
them well: with weaker models, traditional harnesses still do better ([Results](#results)).

[Quick start](#quick-start) · [Paper](https://arxiv.org/abs/2612.02442) · [Usage](docs/usage.md) · [Gateways](docs/gateway.md) ·
[Benchmarks](docs/benchmarks.md) · [Security](docs/security.md) · [Changelog](CHANGELOG.md)

> Alpha. **Freehand has no sandbox:** the model's commands run with your permissions and nothing asks first. Use a
> container or VM for code you do not trust ([how](docs/container.md)), and read the
> [security model](docs/security.md).

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Freehand versus first-party harnesses, OpenCode, Pi and DeepSeek Harness, averaged over five benchmarks with GPT-6-astra and Claude Opus 5.5: best mean score (63.2%), lowest mean cost per task ($3.41) and fastest mean normalized time per task (31.7 minutes).">
</p>

## News

- **[2026.12]** 🪟 **Native Windows support is now in preview.** Run the CLI, web interface and x64 desktop app
  without WSL. [Build from source](docs/windows.md).
- **[2026.12]** ⭐ Thank you to everyone who starred Freehand! See them all on the [stargazers page](https://microsoft.github.io/FreeHand/stargazers/).
- **[2026.12]** 📄 Released the [Freehand paper](https://arxiv.org/abs/2612.02442) and open-sourced `freehand-ai` on [PyPI](https://pypi.org/project/freehand-ai/).

## What this fork changes

On `experiment/freehand-goals`, `nix run . -- --help` runs the fork and `nix build .` builds it.
The [Nix flake](flake.nix)
uses `uv2nix` and `uv.lock` to keep the Anthropic SDK version this branch needs. The [installers below](#install)
install upstream Freehand, not these changes.

- **[Optional Astra and Mistral setup](docs/astra.md).** Preview `nix run .#install-astra-profile -- --dry-run`.
  The preset requests **Fast** for Astra at `max` with an [872k local window](docs/astra.md#why-872k)
  and summaries above 784,800 tokens. Flash and Nano keep their 400k triggers. Omit `--dry-run` to install
  settings, global instructions and four roles. Existing sessions and sign-ins are unchanged.
- **[Astra Fast mode](docs/astra.md#fast-mode).** `freehand --fast` requests Fast without lowering effort.
  Use `--no-fast` for Standard (also available on the installer) or `/fast status` to see the last reported tier.
  Fast normally uses twice the Astra allowance. A service can return Standard instead.
- **[Session goals](docs/usage.md#session-goals).** Start a goal with `/goal OBJECTIVE` in the terminal or browser.
  Set optional step and token limits, or use `/goal --derive OBJECTIVE` to let the model add completion criteria.
  A paused goal stays paused until `/goal resume`. The model reports its own evidence for completion.
- **[Named agents](docs/usage.md#named-agents) and usage.** Run a Markdown role as a headless child session.
  JSON output distinguishes one invocation from lifetime usage. `/goal` shows lead, direct worker and combined
  usage separately. The goal's token limit covers the lead, **not** its workers.
  [Automatic supervision](docs/worker-supervision.md) records each headless run privately. A refusal or
  incomplete result returns nonzero without resubmitting the assignment.
- **[Managed Bash jobs](docs/usage.md#interruptions-and-handoff).** A completion wakes a waiting session without
  polling the model. Inspect live jobs and recent exits with `/ps` or request a stop with `/stop ID`. This does
  not track arbitrary detached commands.
- **[Context inspection](docs/usage.md#inspecting-context).** See what fills the context with `/context view`
  or review the last change with `/context edits last`. Both are read-only. Freehand validates transcript edits
  and preserves later tool exchanges and messages if the provider rejects an edit. Meters and reminders travel
  with the request, not the editable transcript. Edit traces count repeated items individually.
- **[Connection checks](docs/astra.md#checking-the-connection).** `freehand check` uses the selected effort
  for both the agent run and reasoning round trip. It checks status meters on successful requests. Responses
  sends one UUID for both prompt caching and session affinity, unless caching is off.
- **[Mistral 5 Flash and Nano](docs/usage.md#mistral-5-flash-and-nano).** Select `low`, `high` or `max` on
  Mistral's API. Freehand sends that effort, handles streamed thinking and tool calls, and estimates the cost
  of [cached and uncached input](docs/usage.md#mistral-5-api-prices) across the 1M-token window.
- **[Queued messages](docs/interruption-recovery.md#queued-user-input).** After a failed or stopped turn,
  the browser restores unsent follow-ups with their image names and order. Once a correction enters the
  conversation, it is saved before delivery is announced, including during a pending transcript edit.
- **[Declined prompts](docs/usage.md#when-a-provider-declines-a-prompt).** Send a different request in the
  same session. A rejected submission stays visible locally but is not added to later model requests.
  Files and accepted exchanges stay in place. Freehand does not automatically retry or switch models.
  This also covers a first headless task and older sessions where the saved error, journal and transcript
  agree on which trailing submissions were declined.
- **[WebSocket reuse](docs/config.md#retries-and-recovery).** Eligible interactive Responses calls can share
  a connection. They still send full requests. If a send may have reached the provider but no acknowledgement
  arrived, Freehand warns about possible charges and stops instead of silently sending it again. A transport
  switch cannot extend the stream retry budget. Handoff and session shutdown release the idle socket.
- **Rate limits.** A temporary HTTP 429 can recover even without a named error code or `Retry-After`.
  Local waits start around five seconds and never exceed a minute each. Explicit server waits, cancellation,
  retry limits and permanent account errors still take precedence.
- **[File undo](docs/usage.md#undo).** Reverting one file keeps your later edits on other lines. If changes
  overlap, review them before overwriting. Confirmation and **Put them back** both check for newer edits.
- **[Recovery and handoff](docs/interruption-recovery.md).** Freehand records command outcomes separately from
  conversation text. Recovery never reruns a command or reattaches to a saved PID. Rewind and API conversion
  reconcile interrupted work under the session lock or refuse the change. Rewinding does not refund spending.
  `Controller.handoff()` lets a caller stop admitting new work and give running commands time to finish.

The [global instructions snapshot](docs/AGENTS.global.md) tracks `~/.freehand/AGENTS.md` separately from the
[repository rules](AGENTS.md). It includes local context guidance and NixOS/Bash 5.3 examples. Freehand does
not load or sync the copy automatically. To refresh it, review the global file for private content, then run
`cp "${FREEHAND_HOME:-$HOME/.freehand}/AGENTS.md" docs/AGENTS.global.md` and review the diff.

<details>
<summary>Where the implementations came from</summary>

These are adaptations of contributor patches to [microsoft/FreeHand][upstream], not just design references.
The links pin the PR heads we used. Local commits refer to the first integration in the rebased history.

| Change | Upstream PR and author | Source revision | Local commit |
| --- | --- | --- | --- |
| Native transcript validation | [#639][pr639] · vbp1 | [`942911a65b1d`][src639] | `c1191cb` |
| Responses context estimate | [#748][pr748] · McHersheys | [`fe6b19507a4e`][src748] | `c1191cb` |
| Rollback after a rejected edit | [#604][pr604] · RealThanhNguyxn | [`0dbe247af1d0`][src604] | `307215d` |
| Named headless agents | [#773][pr773] · barnuri | [`69afcaf20382`][src773] | `bc29d1b` |
| Per-invocation counters only | [#894][pr894] · barnuri | [`9c2eb5e2fadc`][src894] | `5275e5f` |
| Terminal and browser goals | [#687][pr687] · alzahrani-khalid | [`d4e7ae9b7121`][src687] | `31fd1f7` |
| Managed background Bash | [#607][pr607] · vbp1 | [`575c9bf73ca1`][src607] | `3dc565c` |
| Context inspection and diffs | [#309][pr309] · jeffarese | [`ec563a64df44`][src309] | `bc398c0` |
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
| Selective file revert | [#970][pr970] · orhansonmeztr | [`6cc05ba6592a`][src970] | `86f7a4d` |
| Unsent browser drafts | [#901][pr901] · v1nzzfeat-bit | [`0b62380e0793`][src901] | `9a1bd0f` |
| Post-edit input checkpoints | [#966][pr966] · kaluli123123 | [`3f6518b5353d`][src966] | `9a1bd0f` |
| Repeated trace entries | [#494][pr494] · feiiiiii5 | [`945a60e3b054`][src494] | `9b81b6e` |
| Responses cache identity | [#950][pr950] · daierenao | [`f2f10e27cb0e`][src950] | `9b81b6e` |
| Diagnostic effort | [#269][pr269] · gezerui888 | [`b6785413335a`][src269] | `9b81b6e` |
| Responses WebSocket reuse | [#951][pr951] · mdsvr | [`7ad2adcc7c50`][src951] | `3b17c76` |

The initial `goals.py` and `contextlog.py` matched their respective PRs exactly. Local work includes Nix packaging
(`7db8d4b`), opt-in goal derivation (`48ca670`), request-local meters and retries (`c030bf2`, `62f76db`), worker
accounting (`f4959f5`) and reconstructing edits from older traces (`a14abdf`).

The [recovery guide](docs/interruption-recovery.md#when-updating-freehand) maps the local implementation to
source revisions and regression tests. We used [#685][pr685], [#587][pr587], [#623][pr623] and [#456][pr456]
as design references for persistence, [#414][pr414] and [#617][pr617] for shutdown, and [#751][pr751] for `/ps`.
We compared [#553][pr553] but did not use its hooks to decide when a save was complete. The guide also credits
Perdura, Gemini CLI, OpenCode, Ply, Claude Code, Codex and the OpenAI Agents SDK for specific design comparisons.
Same-session prompt rejection handling (`bd7e28b` and the old-session recovery follow-up) is fork-only;
#977 supplies rate-limit recovery, not that policy.
Local crash and concurrent-client tests led to the [rewind and provider fixes](tests/test_history_mutations.py)
(`b66a49a`, `1802554`).

</details>

See [fork maintenance](docs/fork-maintenance.md) for the integration review, deferred PRs and historical comparison.

[upstream]: https://github.com/microsoft/FreeHand
[pr977]: https://github.com/microsoft/FreeHand/pull/977
[src977]: https://github.com/microsoft/FreeHand/commit/95587ea239410619eef1593952f6cab0aebeb152
[pr970]: https://github.com/microsoft/FreeHand/pull/970
[src970]: https://github.com/microsoft/FreeHand/commit/6cc05ba6592a765b58f29c5693f00a4ea9ddb6e8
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
[pr309]: https://github.com/microsoft/FreeHand/pull/309
[src309]: https://github.com/microsoft/FreeHand/commit/ec563a64df44144af9b178041ea1190f254bb4f9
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

[pr685]: https://github.com/microsoft/FreeHand/pull/685
[pr587]: https://github.com/microsoft/FreeHand/pull/587
[pr623]: https://github.com/microsoft/FreeHand/pull/623
[pr456]: https://github.com/microsoft/FreeHand/pull/456
[pr414]: https://github.com/microsoft/FreeHand/pull/414
[pr617]: https://github.com/microsoft/FreeHand/pull/617
[pr751]: https://github.com/microsoft/FreeHand/pull/751
[pr553]: https://github.com/microsoft/FreeHand/pull/553

## Install

Supported platforms: **macOS, Linux and Windows (Preview)** (also Linux under WSL2). Desktop builds target
macOS (Apple Silicon and Intel), Linux (x64) and Windows (x64); see [desktop/README.md](desktop/README.md) for details.

On macOS or Linux:

```bash
curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
```

On macOS or Linux, you can also install from [PyPI](https://pypi.org/project/freehand-ai/) (Python 3.10+):

```bash
pip install freehand-ai
# or: uv tool install freehand-ai
```

**Native Windows (Preview):** The published PyPI 0.1.6 does not include Windows support.

- **Desktop:** [Build the Windows x64 app](#windows-x64). No separate CLI installation is needed.
- **CLI and web:** Install [Git for Windows](https://git-scm.com/download/win) and [uv](https://docs.astral.sh/uv/).
  From the root of this checkout, run `.\install.ps1` in PowerShell, then `freehand doctor` to check Git Bash.

See the [Windows guide](docs/windows.md) for updates and limitations.

On macOS and Linux, the script installs [uv](https://docs.astral.sh/uv/) if it is missing, then Freehand with its own
Python 3.12. With uv, use `uv tool install --python 3.12 git+https://github.com/microsoft/FreeHand`.
`freehand update` upgrades a uv installation there. To work on Freehand itself, see [Development](#development).

## Quick start

### Terminal

```bash
freehand login            # Continue with ChatGPT (Plus or Pro); or an API key: freehand login openai | anthropic
cd your/project
freehand                  # interactive session in this directory
freehand -c               # continue the last session here
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
freehand web              # the same sessions in a browser window
```

Every command, key, slash command and setting is in [docs/usage.md](docs/usage.md) and
[docs/config.md](docs/config.md).

### Desktop app (beta)

<p align="center">
  <img src="docs/assets/desktop-demo.webp" width="900" alt="The Freehand desktop app opens with its animated logo. In the textkit project, the request 'Add a word_count function to textkit.py, with tests.' GPT-6-astra reads the code, adds the function and seven tests, runs them, and reports that all 12 tests pass.">
  <br>
  <sub>GPT-6-astra in the desktop app, from launch. The model's 22 seconds of work play at 2× speed.</sub>
</p>

The desktop app is optional. It puts files, changes, Git and a terminal next to the conversation, and shares its
sessions and settings with the terminal, so a session started in one continues in the other.

Sign in from the app, or with `freehand login`. More in [desktop/README.md](desktop/README.md),
[docs/web-ui.md](docs/web-ui.md) and [docs/workbench.md](docs/workbench.md).

#### Windows x64

The Windows preview is available from source. Install [Git for Windows](https://git-scm.com/download/win),
[uv](https://docs.astral.sh/uv/) and [Node.js](https://nodejs.org/) 22.12 or later. Open PowerShell at the root of
this repository and run:

```powershell
uv sync --locked
cd desktop
npm ci
npm run dist
```

Double-click `Freehand-Beta-Setup-*.exe` in `desktop\dist` and open **Freehand** from the Start menu. The local
installer is unsigned and includes the CLI. To try the app without installing it, run `npm start` instead of
`npm run dist`.

#### macOS and Linux

Unsigned preview installers (macOS Apple Silicon `.dmg`/`.zip` and Linux `.AppImage`, `.deb` and `.rpm`) are
available on [GitHub Releases](https://github.com/microsoft/FreeHand/releases). Because signed and notarized macOS
builds are not published yet, drag **Freehand.app** into **Applications** and clear the quarantine attribute once
before opening:

```bash
xattr -cr /Applications/Freehand.app
```

Or build it from source (Node 22.12 or later, and `freehand` from [Install](#install)):

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand/desktop
npm install
npm run app        # builds desktop/dist/mac-arm64/Freehand.app; `npm start` runs it without building
```

## The idea

https://github.com/user-attachments/assets/ed6a45ba-9923-444d-b872-0a55e5368f16

The Bitter Lesson holds that knowledge built into AI systems helps at first and is eventually outgrown by general
methods. Mainstream harnesses build in a great deal: prompts prescribe how to approach a task, tool suites and
timeouts fix how to act, and threshold compaction decides what to remember, all before the model has seen the task.
For weaker models these presets are a crutch; for frontier models they become a cage. Freehand follows one rule:
**give the model a shell, its own memory, and a meter, and let it decide everything else.**

<p align="center">
  <img src="docs/assets/harness-overview.png" width="900"
       alt="Mainstream harnesses (Codex, Claude Code, Gemini CLI, DeepSeek Harness, OpenCode, Pi) give the model detailed instructions, 20+ preset tools, runtime reminders and auto-compaction at a fixed threshold. Freehand gives it a runtime description of about 200 words and one bash tool with model-set timeouts, and the model prunes its own history.">
</p>

| Decision | Typical harness | Freehand |
|---|---|---|
| How to approach the task (strategy) | rules, workflows and reminders in a long system prompt | a purely descriptive runtime prompt, with no rules |
| What tools to use (execution) | dozens of pre-designed tools | one `bash` tool, from which the model builds what the task needs |
| How long a command runs (execution) | fixed timeouts and poll intervals | the model sets each command's timeout and can run jobs detached |
| What stays in context (memory) | automatic compaction at a fixed threshold | the model manages its own context at runtime |

Automatic compaction is still available as an option and is off by default. If you prefer it, turn it on in
**Settings → Context** or in `config.json`; see [docs/config.md](docs/config.md#optional-context-compaction).
While it is off, a last-resort fallback summarizes only when the context would no longer fit the model's window, so
a small model does not end its turn there.
Its implementation is adapted from [pi](https://github.com/badlogic/pi-mono).

Before the task begins the model sees about 0.35K tokens and one tool. After every turn it also sees its own meter:
context size, tokens (with the cached share), cost and elapsed time.

The model-facing side stays this small on purpose. The human-facing side is complete: the desktop app (beta), a
browser interface (`freehand web`) and a terminal interface, with streaming Markdown, interrupt, sessions and resume,
per-turn undo, model switching, cost and context display, and HTML export.
[`freehand acp`](docs/acp.md) also exposes the same agent over ACP v1 for editors and other local clients.

## Results

Across 11 settings (five benchmarks with GPT-6-astra, Claude Opus 5.5 and Gemini 4 Carbon), Freehand had the highest
score and the lowest cost in every one, and the shortest mean time per task. Against the first-party harnesses it
scored 5.1 points higher at 45% lower cost, and it also beat OpenCode, Pi, DeepSeek Harness and the bash-only
mini-swe-agent. In a controlled side-by-side rerun on the same machines and API endpoints, each of the other harnesses
took 17–62% longer.

| Benchmark | Model | Freehand (score · cost per task) | First-party harness (score · cost per task) |
|---|---|---|---|
| Terminal-Bench 4 | GPT-6-astra | **57.1%** · **$3.34** | Codex 54.6% · $6.13 |
| | Claude Opus 5.5 | **61.9%** · **$3.38** | Claude Code 54.9% · $4.91 |
| | Gemini 4 Carbon | **57.1%** · **$8.76** | Gemini CLI 49.5% · $13.72 |
| Terminal-Bench Science | GPT-6-astra | **63.8%** · **$8.54** | Codex 58.1% · $12.99 |
| | Claude Opus 5.5 | **55.2%** · **$8.16** | Claude Code 54.3% · $12.86 |
| Agents' Last Exam | GPT-6-astra | **67.5%** · **$2.06** | Codex 63.6% · $4.64 |
| | Claude Opus 5.5 | **66.5%** · **$1.20** | Claude Code 62.2% · $2.29 |
| OSWorld 2.1 | GPT-6-astra | **76.2%** · **$4.51** | Codex 68.3% · $15.33 |
| | Claude Opus 5.5 | **80.1%** · **$2.09** | Claude Code 74.9% · $4.47 |
| AutomationBench | GPT-6-astra | **49.5%** · **$0.61** | Codex 44.8% · $0.89 |
| | Claude Opus 5.5 | **54.4%** · **$0.19** | Claude Code 47.9% · $0.27 |

With lower-tier models the order reverses. On Terminal-Bench 4 the first-party harness scores higher with GPT-6 Sol
(Codex 34.9% vs. 29.2%), Claude Sonnet 5.5 (Claude Code 41.6% vs. 34.9%) and DeepSeek V4.1 Flash (DeepSeek Harness
28.9% vs. 23.8%). Freehand is built for frontier models; with a smaller model, that model's first-party harness may
serve you better.

The other baselines, ablations and analysis are in the paper.

### Running benchmarks

**Use Freehand's headless runtime for benchmark evaluations.** It runs the same agent loop and base system prompt as
the interactive product, without requiring the model to produce human-facing command descriptions. Interactive
progress updates and follow-up suggestions are off by default.

- **Harbor-based benchmarks:** Use the built-in [Harbor adapter](docs/benchmarks.md#using-harbor).
- **Other evaluation frameworks:** Run the [Freehand runtime](src/freehand/runtime/) directly inside your task
  environment. It requires only Python 3.9+ and the standard library for the default Responses API path.
- **Simple automation:** Use `freehand -p` for non-interactive execution with your local configuration.

See [Benchmark runs](docs/benchmarks.md) for setup and configuration.

## Models and providers

| Provider | How to sign in |
|---|---|
| OpenAI (default) | `freehand login`, with a ChatGPT Plus or Pro plan, or `freehand login openai` with an API key |
| Anthropic | `freehand login anthropic`, then `freehand --provider anthropic` |
| GitHub Copilot (experimental) | [Install the optional SDK](docs/copilot.md), then `freehand login copilot` |
| Amazon Bedrock | `freehand login bedrock` (Claude) or `freehand login bedrock-openai`, with a Bedrock API key and a region |
| Azure OpenAI, Claude in Microsoft Foundry | `freehand login azure` or `freehand login azure-claude`, with an API key, the resource and the deployment |
| Google Vertex AI | `pip install 'freehand-ai[vertex]'` and `gcloud auth application-default login`, then `freehand login vertex` (Gemini) or `freehand login vertex-claude`, with the project |
| [Mistral](docs/usage.md#mistral-5-flash-and-nano) | `freehand login mistral`, then choose the Mistral model |
| Any OpenAI-compatible Chat Completions API | `freehand --provider openai-chat --api-base <url> --model <id> --api-key-env <VAR>` |
| A gateway such as LiteLLM, for GPT, Claude and Gemini behind one key | [docs/gateway.md](docs/gateway.md) |

`/model` switches the model, and the provider with it, in a running session.

## Security

Freehand is a local tool that acts with your permissions. It has no sandbox and no approval prompt: you draw the
boundary around Freehand, and inside it every decision is the model's.

- Commands run as you, with your files, network, credentials and environment variables.
- For code you do not trust, use a container or VM: [docs/container.md](docs/container.md).
- Repository content is untrusted input. `AGENTS.md` and project skills load only in folders you have trusted.
- No telemetry. Freehand talks only to the model service and MCP servers you configure (in the web and desktop
  interfaces, public web links in replies also load site favicons from Google's favicon service; see
  [docs/security.md](docs/security.md)).

The full model, including undo, local files and the browser interface, is in [docs/security.md](docs/security.md). To
report a vulnerability, see [SECURITY.md](SECURITY.md).

## Development

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand
uv sync --extra dev
uv run pyflakes src tests
uv run pytest -q
```

The code layout and the rules for a change are in [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md).

<!-- agentopt-series:start -->
## 🧭 AgentOpt Series

Freehand is part of the **AgentOpt** series from Microsoft Research. Each project tackles one part of an agent system: its skills, its training environments, the evaluator that judges it, or the harness it runs in. Projects are listed by release date.

| Project | What it does | Paper | Code | Project page |
|---|---|---|---|---|
| SkillLens | Studies what makes model-generated skills useful, from experience to extraction to use | [arXiv](https://arxiv.org/abs/2605.23899) | [Code](https://github.com/microsoft/SkillLens) | [Project page](https://microsoft.github.io/SkillLens/) |
| SkillOpt | Trains reusable natural-language skills for frozen agents | [arXiv](https://arxiv.org/abs/2605.23904) | [Code](https://github.com/microsoft/SkillOpt) | [Project page](https://microsoft.github.io/SkillOpt/) |
| Resource2Skill | Distills human tutorials and resources into executable agent skills | [arXiv](https://arxiv.org/abs/2606.29538) | [Code](https://github.com/microsoft/Resource2Skill) | [Project page](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | Builds the training environments an agent needs | [arXiv](https://arxiv.org/abs/2611.41901) | [Code](https://github.com/microsoft/EnvOpt) | [Project page](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | Evolves evaluators for open-ended tasks from human feedback | [arXiv](https://arxiv.org/abs/2612.02431) | [Code](https://github.com/microsoft/EvalOpt) | [Project page](https://microsoft.github.io/EvalOpt/) |
| **Freehand** (this repo) | An agent harness that leaves the decisions to the model | [arXiv](https://arxiv.org/abs/2612.02442) | [Code](https://github.com/microsoft/FreeHand) | [Project page](https://microsoft.github.io/FreeHand/) |

More AgentOpt projects are on the way. Overview: [AgentOpt series page](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series:end -->

## Contributing

This project welcomes contributions and suggestions. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Citation

If you find Freehand useful in your research, please cite:

```bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Luo, Zhaoxin and Li, Ji and Fu, Rao and Castro, Carlos and Fu, Shengyu and Zhuang, Bohan
            and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
```

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft
trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft
sponsorship. Any use of third-party trademarks or logos are subject to those third-party's policies.

Freehand is not affiliated with or endorsed by OpenAI, Anthropic or Google. ChatGPT, Codex, Claude, Claude Code,
Gemini and Gemini CLI are trademarks of their owners and are named here only to describe compatibility.

## License

MIT. See [LICENSE](LICENSE).
