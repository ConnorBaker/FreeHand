# Usage

## Commands

```bash
freehand login            # Continue with ChatGPT: requests count toward your ChatGPT plan (Plus or Pro)
freehand login anthropic  # or save an API key instead (also: login openai); it is asked for, never an argument
freehand status           # which credentials are there
cd your/project
freehand                  # interactive session in this directory
freehand -c               # continue the last session here (--resume to pick one)
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
freehand -p "..." --json  # headless with one JSON event per line on stdout
freehand -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | freehand -p -  # headless: the task is read from standard input
freehand check            # a few small live requests that confirm the sign-in works end to end
freehand --provider anthropic        # Claude through the Anthropic API (ANTHROPIC_API_KEY)
freehand --provider openai-chat --api-base https://openrouter.ai/api/v1 --model <id> --api-key-env OPENROUTER_API_KEY
freehand models           # the models you can use (--provider for another provider's, --sync to refresh catalog)
freehand agent list       # named Markdown roles available here
freehand trace ID --stops # inspect a provider stop and linked operations locally
freehand skills           # the skills a session here is told about
freehand acp              # ACP v1 over stdio for editors and other clients (see acp.md)
freehand web              # the same sessions in a browser window (see below)
freehand mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
freehand sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
freehand stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
freehand stats --refusals --days 7 --by-model  # local Freehand calls only, across projects
freehand doctor           # offline environment and security self-check (no API calls)
freehand gc               # reclaim disk space under ~/.freehand (--days 30, --dry-run)
freehand update           # upstream releases only; for the fork see Updates below
```

Without a ChatGPT sign-in, the OpenAI API key is used: `OPENAI_API_KEY`, or the one saved with
`freehand login openai`. With nothing to sign in with, an interactive session opens on the choices (continue with
ChatGPT, paste an OpenAI or an Anthropic API key, or how to set up a gateway or a local server) and sends nothing
until one is there; a pasted key is typed unseen and kept in `~/.freehand/auth.json` only. `/login` brings the same
list back at any time.

## Providers

| Provider | Flag | Credentials |
|---|---|---|
| OpenAI Responses (default) | none | `freehand login` (ChatGPT plan), `freehand login openai` or `OPENAI_API_KEY` |
| Anthropic Messages | `--provider anthropic` | `freehand login anthropic` or `ANTHROPIC_API_KEY` |
| OpenAI-compatible Chat Completions | `--provider openai-chat --api-base <url> --model <id> --api-key-env <VAR>` | the variable you name, or `freehand login --key-env <VAR>` |

Claude subscriptions cannot be used; Claude models need an API key.

Choose a frontier model, such as GPT-6-astra, Claude Opus 5.5 or Gemini 4 Carbon. Freehand leaves the decisions to the
model; with lower-tier models (GPT-6 Sol, Claude Sonnet 5.5, DeepSeek V4.1 Flash) the paper found each model's
first-party harness scoring higher.

`"provider": "anthropic"` in `~/.freehand/config.json` makes a provider the default, and so does
`freehand login anthropic --default`. The first credential you add decides it by itself. A saved key is kept in
`~/.freehand/auth.json`, which only your account can read; a key in the environment is passed on to commands.
Every setting is in [config.md](config.md).

### Multiple ChatGPT accounts

Keep your ChatGPT sign-ins together without sharing credentials between registrations. If you already signed in,
start with `freehand accounts`. For each additional account, run `freehand login --new-account` and choose that
account in the browser. There is no need to log out first. To **renew** a registration, use
`freehand login --account ID`, not `--new-account`. The latter can create a separate registration for the same email.
Freehand keeps each registration separate because an email alone cannot identify a workspace.

```bash
freehand accounts                            # IDs, emails, default, sign-in status and assignment mode
freehand accounts default ID                 # default ChatGPT account, not a change of provider
freehand --account ID                        # select a sign-in for a new conversation
freehand --account ID --resume SESSION       # move just this conversation; saves the change
freehand --account ID -p "Review my diff"    # choose an account for a headless run
freehand accounts round-robin on             # optional; off by default
freehand accounts round-robin off            # use the default again
freehand login --account ID                  # renew one saved sign-in, if needed
freehand login --account ID --default        # also make it the default account and provider for new work
freehand logout --account ID                 # sign out of just that registration
```

Use the local ID shown by `freehand accounts`, or a unique email. Registrations with the same email have separate
IDs. In the terminal use `/account`, or `/account ID` for the open conversation. In the browser and desktop,
manage sign-ins and assignment in **Settings → Models** and choose an account in the conversation. Account selection
applies to ChatGPT on the direct OpenAI Responses connection, not API-key connections, gateways or other providers.

A successful sign-in with plan usage replaces a signed-out or unusable default, but leaves a usable default
alone unless you specify `--default`. If you already have a ready sign-in and the default is signed out, run
`freehand accounts default ID` with a ready ID. No new login is needed. This only changes **new** conversations.
On resume, choose a saved account in the terminal picker or renew the assigned registration. Esc leaves the
conversation unchanged. This also applies to conversations from before the account picker was added.

**Round-robin assigns conversations, not requests or tokens.** It starts at the default and cycles through saved,
signed-in accounts with plan usage enabled. An explicit choice takes precedence and does not advance the rotation.
Resuming, retrying, forking and running workers do not consume a slot. A new worker inherits its parent's ChatGPT
account unless you choose one explicitly. A resumed worker retains its own assignment. Changing the default does not
move ongoing conversations. Reopen clients running an older Freehand version to use these controls.

On an **Automatic** connection, a conversation that started on an API key keeps using that key's billing method
when you sign in. Choose an account explicitly to move it to a plan. Signing out of a conversation's assigned
account does not move it to another plan or an API key.

The browser and desktop remember an explicit account with an unsent draft. If the assignment changes while you
send (for example, another window takes the next round-robin slot), Freehand can return the message to the
composer instead of sending it on a different account. Check the account picker before sending again.

Switch accounts only between turns. The next request sends the conversation history, including any attached
content in that history, under the selected account. Switch only when that account may see it. A switch closes the
old connection, keeps the transcript and cumulative spending limits, and may lose the prompt-cache discount.
For long conversations, prefer moving **new** work rather than repeatedly moving a large shared prefix.

A plan limit stops the turn: Freehand does not try another account. If a pinned sign-in expires or is revoked,
renew that registration or explicitly select a different one. Freehand cannot predict resets or divide subscription
capacity evenly. The browser's Codex CLI limits are for the account signed in to **Codex CLI**, not necessarily
this conversation's account. Check [ChatGPT usage](https://chatgpt.com/settings/usage) under each account.

### Mistral 5 Flash and Nano

To keep an existing ChatGPT sign-in and default model, omit `--default`. Save a Mistral API key when
prompted (or set `MISTRAL_API_KEY`), then start a **new** session on the Mistral connection:

```bash
freehand login mistral
freehand --provider openai-chat --api-base https://api.mistral.ai/v1 \
  --api-key-env MISTRAL_API_KEY --model mistral-5-flash --effort max
```

Use `mistral-5-nano` for Nano. The versioned IDs `mistral-5-0-flash` and `mistral-5-0-nano` work too.
Both support `/effort low` for speed, `high` (the service default) or `max` for more reasoning. The optional
[Astra and Mistral profile](astra.md#per-model-budgets) selects `max` and a 400k compaction threshold for
both. The one-off command above leaves the saved OpenAI default unchanged. Remove any earlier
`request_extra.reasoning_effort` workaround if you want the picker and `--effort` to control it. In a
session saved with an unsupported level, use `/effort high` before sending. To run a **billable** connection
check instead of starting a session, use `freehand check mistral --model mistral-5-flash --effort max`.

The [Flash](https://docs.mistral.ai/models/mistral-5-flash) and
[Nano](https://docs.mistral.ai/models/mistral-5-nano) model cards list 1M context and up to 256K output.
Freehand's offline defaults are 1,048,576 total tokens and a suggested output limit of 256,000. **Input and
output share that window.** Allow room for the reply, tool definitions and results. A service-reported limit,
a synced catalog or your own settings may give you a different local window. That changes the context meter
and when compaction can run, not the [price per token](#mistral-5-api-prices).

**Flash loop recovery is automatic**, including on resume. Flash can repeat earlier commands even after
receiving their results. Freehand checks complete, ordered batches of foreground Bash calls. A new user
message, a background launch, a different tool or an incomplete exchange separates them. There are two checks:

- When both the visible text and all the call arguments match, Freehand keeps the latest assistant reply.
  The batches need not be adjacent. Changed and truncated results stay with their calls. Identical output
  and exit status (ignoring elapsed time) can share a receipt such as “3 matching executions, including this
  one.” This does not mean the command had no side effects.
- When consecutive batches have the same arguments and Flash copies most of a long reasoning trace,
  Freehand also withholds that reasoning from later requests, **including the latest copy**. The visible
  wording can differ. This check compares neighbors both before and after redundant batches are removed.
  It does not change reasoning effort, add a prompt or remove fresh reasoning from unrelated work.

**Every requested command still runs normally.** This reduces repetition in Flash's input; it cannot
prevent the first repeat or guarantee that the loop will stop. It does not hide displayed replies or rewrite
the transcript, journal, output files or charges. The `flash_replay` call trace note counts older batches
removed (`collapsed`), older batches kept for distinct results (`retained`) and remaining assistant messages
whose copied reasoning was withheld (`withheld`). Nano and other models do not use this filter.

## In a session

The conversation scrolls up: your messages, the model's replies as rendered Markdown, a run of commands as one line
("Read 2 files, ran 3 shell commands"), and a line whenever the model edits its own context. A command that failed
stays under that line with how it ended and the end of its output; Ctrl-O shows every command with all of its output.
While the model works, a line above the input names the command that is running and for how long. Below sit the
input and a footer with the model, context use and cost.

A web link in a reply is shown as its words and its address. Click either to open it in your browser; over ssh or
without a desktop the address is copied instead. With `/mouse` off, clicks belong to the terminal.

| Key | What it does |
|---|---|
| Enter | send; while the model works, the message is delivered at its next step |
| ↑, ↓ | go through what you sent; past the newest, back to what you were typing |
| ↑ on an empty input, while the model works | take back the last queued message before the model reads it; an answer goes back to its question |
| F2 | leave a question for your draft, and come back to it. A question opens by itself, your draft kept: Enter or its number takes a choice, ↑/↓ move, the last row is the one to type on, ←/→ or Tab change question, Esc declines them all. A click on a choice answers. [`keys.answer`](config.md#interface) changes the key |
| Ctrl-R | search what you sent (also while the model works); the pick goes in the input |
| Ctrl-F | find words in the conversation: Enter or `n` older, `N` newer, Esc closes |
| Alt-↑, Alt-↓ (Ctrl-↑, Ctrl-↓) | go to your previous or next message in the conversation |
| End | back to the newest, after scrolling |
| Alt-P | switch model |
| Ctrl-L | draw the screen again |
| Alt+Enter, Ctrl-J | new line (Shift+Enter too, in terminals that tell it apart) |
| Ctrl-G, Ctrl-X Ctrl-E | write the message in `$VISUAL` or `$EDITOR`; what is saved comes back to send |
| Ctrl-Z | suspend to the shell; `fg` brings it back |
| Esc, Ctrl-C | interrupt the model and foreground command; outside goals, managed jobs can still wake the model |
| Esc Esc | clear the input (↑ brings it back), or rewind to before one of your messages |
| Ctrl-V | paste an image (or drag an image file in); Cmd+V too where the terminal sends a paste without text, as VS Code does |
| Ctrl-O | show the commands' output in full (a running one as it comes), and fold it again |
| PgUp, PgDn | scroll the conversation |
| Ctrl-D | quit; the conversation stays in the terminal's scrollback (while the model works, a second Ctrl-D) |
| `?` | list the shortcuts |

Type `/` for commands and `@` for files (the model reads a file itself if it wants to). A long paste is shown
collapsed. Start a line with `!` to run a command yourself and share its output with the model; `!!` runs it without
sharing.

| Command | What it does |
|---|---|
| `/model`, `/effort`, `/thinking`, `/theme`, `/resume` | arrow-key pickers; `/model` also takes a name it does not list |
| `/theme auto` | follow terminal appearance where supported; run again to recheck the background |
| `/resume` keys | Ctrl-A every folder's sessions, Ctrl-R rename, Ctrl-D delete (to `~/.freehand/trash`) |
| `/init`, `/review` | ask the model to write an AGENTS.md for this repository, or to review the uncommitted changes |
| `/goal` | inspect, start, edit, pause, resume or clear an [objective](#session-goals) |
| `/ps`, `/stop` ID | inspect managed jobs or stop one by its displayed ID |
| `/fast` [on/off/status] | toggle, set or inspect the [Responses tier](config.md#responses-processing-tier) |
| `/refresh` | [refresh this session's model and compaction settings](config.md#refresh-a-session) |
| `/context` | open the model's editable transcript in `$EDITOR` |
| `/skills` | the skills this folder's sessions are told about |
| `/add-dir` | add a folder to this project's `@` file completion (optional path argument) |
| `/remove-dir` | remove an additional folder from this project's `@` file completion (optional path argument) |
| `/diff` | what the files changed since your last message (`/diff all`: the whole session; `/diff PATH` for one) |
| `/undo` | restore the files to before one of your messages, one turn at a time |
| `/copy` | copy the model's last reply as Markdown; `/copy N` the Nth from the end, `/copy code` a code block |
| `/fork` (or `/branch`) | go on in a copy of this session; it stays as it was (`--resume ID --fork` from the shell) |
| `/vim` | vim keys in the input, or the usual ones again (`editor_mode` in config) |
| `/mouse` | leave selection and scrolling to the terminal, or take them back (`mouse` in config) |
| `/export` | save the session as a self-contained web page |
| `/status`, `/usage` | model, credentials, context, tokens, [refusal stats](#refusal-statistics), MCP and skills |
| `/new` (or `/clear`), `/rename` | start a fresh session (in the same folder, as trusted as this one), name this one |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/login` | continue with ChatGPT or paste an API key (typed unseen) |
| `/account` [ID] | manage [ChatGPT accounts](#multiple-chatgpt-accounts) or switch an idle conversation |
| `/logout` | remove a ChatGPT sign-in or a saved key; asks which when there are several |
| `/help`, `/quit` (or `/exit`) | commands by group and the keys; leave |

Additional folders are saved in your local Freehand settings for the selected project. The `@` picker inserts
absolute paths for their files. Other projects have their own lists; the working directory and file preview and
undo boundaries stay the same. In web and desktop, the project picker's **Additional folders…** menu also manages
these folders.

With `auto`, supported terminals notify Freehand when their appearance changes. Other terminals are detected at
startup; run `/theme auto` again to request a fresh background reading. Explicit `light` and `dark` selections stay
fixed. If the terminal does not answer a fresh query, the current palette stays in use.

Colours are drawn exactly where the terminal says it draws them all (`COLORTERM=truecolor` or `24bit`), and as the
nearest of 256 otherwise. `PROMPT_TOOLKIT_COLOR_DEPTH` (`DEPTH_24_BIT`, `DEPTH_8_BIT`) overrides that, and `NO_COLOR`
turns colour off.

A word after `/` that is no command is not sent to the model: Freehand says so and offers the closest one.

A turn longer than 30 seconds rings the terminal bell when it ends; set `"notify": "system"` (macOS notification) or
`"off"` in `~/.freehand/config.json`.

## Session goals

In the terminal or browser, try `/goal Fix the failing tests and run the suite to verify the fix`. A new objective
starts immediately, with the same permissions as a normal turn. Clear or edit an unfinished goal before replacing it.

- `/goal` or `/goal status` shows the objective, progress, and the latest check or blocker. `/goal help` lists the
  controls. None of these calls the model.
- `/goal edit` puts the current objective in the input. Revise it and press Enter to save without starting work.
- `/goal pause` or Esc stops the current goal. `/goal resume` continues a paused or blocked goal, including after
  you reopen the session with `freehand -c`. Opening a session or sending an ordinary message never restarts it.
- `/goal clear` removes the saved goal when idle. It does not roll back files or delete conversation history.
  New sessions and forks do not inherit the goal.

You can delegate defining completion instead of writing the checks yourself. Type a direct message beginning
`Create a goal:` (including the colon) or use `/goal --derive` with optional user-set limits:

```text
Create a goal: Investigate what the migration still needs, implement it and verify affected dependents.
/goal --derive --steps 80 --tokens 250000 Finish the local recovery tests. Do not provision cloud resources.
```

These are alternative ways to start one run. Discovery already counts against the same limits. The model can
investigate, then call `create_goal` once to add concrete criteria to the original request. `/goal` shows both.
The model cannot replace the request, grant itself permission, set a budget or mark completion before defining
criteria and providing a reason. Evidence is self-reported, not independently checked. A manual `/goal edit`
replaces the objective and clears derived criteria without resetting usage. Neither macros, quoted examples,
ordinary tasks nor headless `-p` workers authorize creation. Start a message with a space to send it literally.

Only while pursuing a goal, the lead has `get_goal` and `update_goal`. A plain reply leaves the goal active and
starts another turn unless Freehand is waiting for managed jobs. The lead checks evidence against the objective.
There is no separate reviewer. The lead is instructed to mark a blocker only after the same impasse for three
consecutive goal turns. Resuming starts a fresh audit. Freehand also pauses on three identical non-actions or
unchanged failed tool results; successful polling can continue. A terminal refusal or usage limit stops new work.
The lead must review pending managed results before completion. Completion is saved before the optional final
report. Interrupting that report does not restart the goal or refund tokens from a billed response, even
if the response contained no text.

**There is no default goal step, continuation or token cap.** Continuing uses additional model calls. Existing
session cost and turn limits still apply. Optional budgets can be combined:

```text
/goal --tokens 50000 --steps 300 Fix the failing tests and verify the fix
/goal resume --tokens 80000
/goal resume --steps unlimited
```

`--tokens` sets a total for this goal across runs, counting uncached input plus output. It is checked between
model calls, so the last response can exceed it. `--steps` caps lead iterations per start or resume. Omitted
options retain the previous budgets on resume; `unlimited` explicitly removes a budget. `/goal` shows usage and
active time, excluding idle time and unrelated turns. With [Persistent](config.md#persistent), resuming the
same goal reuses its original hosted deadline, even after an independent task received a later one. This also
applies if you reopen a completed goal with `/goal edit` after compaction. Editing or removing the deadline
in the transcript, even during a summary, prevents continuation; restore the original to resume.

`/goal` and `get_goal` report uncached input plus output separately for the lead, direct workers, and nested
workers. Combined usage includes each once. The budget only limits the lead. `/usage` reports session totals.
Counts use saved metadata on demand, not a live invoice. Only workers in this Freehand home with links back
to this session count. Resuming a worker does not reassign its parent. Deleted sessions or an incomplete
chain of parents can make totals incomplete. A new goal starts a new accounting and recovery scope.
Older experimental goals without a worker scope are not migrated or resumed. Keep the original session and
use its matching checkout if you need those records.

### Managed jobs and recovery

The model can set `background: true` on Bash in ordinary turns, goals and headless runs. It can continue other
work immediately. A reply without tool calls waits while jobs are outstanding; a completion or new message wakes
the model without polling. The model receives output and exit status. Managed jobs have **no default timeout**.
An explicit `timeout_s` is 1–86,400 seconds. Detached commands launched outside this mechanism are not tracked.

- `/ps` shows live jobs in this client, unreported work and up to five recent Bash exits. `/stop ID` stops one
  live job. `/goal` shows unreported work for that goal, not the list of live job IDs.
- In the **terminal**, Esc or Ctrl-C outside a goal leaves managed jobs running. A completion can trigger another
  model call even if you type nothing. Quitting the terminal requests cleanup of its jobs.
- **Web Stop** cancels managed jobs. Closing a tab or quitting the desktop app is not Stop: the service can
  continue working. Pausing or interrupting a **goal** requests cleanup and prevents later job wakeups.
- Hitting a lead budget stops remaining managed jobs. Step and token budgets are not wall-clock deadlines.

After a restart, uncertain commands are **not** automatically retried, killed by saved PID or reattached. Inspect
`log/outputs/` in the session directory and check the actual files or external service before repeating work.
A stopped process may have produced useful results; a successful exit does not verify those results.
If the output file disappears, Freehand still reports the recorded exit status and marks the output unavailable.

`/goal resume` supplies a compact, request-local summary of the goal's unreported operations. An unrelated question
won't consume it or restart the goal. Session-only interruptions go to the next ordinary request. A crash before
the next response is committed can repeat a notice, not execute the command. Edits are validated before adoption.
A rejected edit restores the last accepted history plus subsequent messages and completed exchanges.
The usage meter and silence reminders are request-local, not part of the editable history.

### Provider stops

`freehand trace ID --stops` shows the latest recorded refusal. Add `--turn N` to select a turn. It reads local
records, including request or response identifiers when available, direct workers linked to that submission and
late job outcomes. If the final journal receipt is missing, the report labels the journal incomplete. It shows
the current saved stop checkpoint or, after a later turn, any surviving refusal event for that turn. Neither
fallback tries to link jobs or workers. Missing receipts do not establish success. No Support message is
generated or sent.

A flag during a [retry](config.md#retries-and-recovery) is not itself a terminal result. Check the final status.
`stopped_refusal` stops the affected assignment. A rejected submission stays in local history only. If the
service accepted the request but returned a refusal, the accepted input and valid usage counts remain; the
refused response is not adopted and its tool calls do not run. Malformed token counts make the cost unknown,
not zero, and do not turn a refusal into a retry. A different, permitted request can follow a request-level
stop. A conversation-wide stop survives reopening, rewinding and forking; inspect locally instead. Account and
quota errors are distinct from content decisions.

If a provider declines a **request**, Freehand stops dispatching work. A top-level session automatically waits
for its already-running managed background commands. There is nothing to enable. Each command keeps its original
`timeout_s` from launch: a build with two minutes left still has two minutes left, not a fresh timeout. Commands
without a timeout get up to 30 seconds from the hold. The deadlines run concurrently. The client remains busy
through cleanup, which can take longer. Use `/ps` to inspect the jobs or `/stop ID` to stop one.

This does not restart the turn or retry the declined request. Unsent follow-ups return to the composer. A goal
stays blocked. Completed jobs leave exit receipts and logs to check, not evidence that the entire task succeeded.
A conversation-wide stop, exhausted budget or explicit cancellation does not grant this wait. Linked workers
cannot start another command or model request on the held lead's behalf. Already-running shell scripts can still
have effects; this is not a sandbox.

### Refusal statistics

Repeated flags on one model call update **one notice** in the terminal and browser, for example
`Request flagged by the provider · 2 retries · recovered`. Reopening the conversation shows the outcome.
A recovery means that the same call returned a completed, non-refused answer or tool call. It doesn't mean
that the task succeeded or that a later, independent message got an answer.

- `/usage` shows this session's counts when there are flags or refusals.
- `freehand stats --refusals` covers the last seven days across projects in this Freehand home. Add `--days 30`
  or `--by-model`. Linked workers, including nested workers, are counted separately from lead sessions.
- **Settings → Usage** filters these counts by service and period. Choose **All projects** or **This conversation**.
  Unlike token estimates, a call counts on the date of its first flag or refusal, even if the session continues
  later. Private model names outside the built-in pricing table appear as stable `custom-…` labels.

An **affected call** counts once. **Flags and refusals** counts each provider decision, including the final
refusal if there was one. **Retry attempts** counts when Freehand starts another provider attempt after a
flag, not when it announces a wait. It doesn't count ordinary connection, rate-limit or server retries.
An attempt isn't proof that a provider received or billed a request.

**Retry recovery** is recovered calls divided by calls that were actually retried and then recovered or
refused. **Overall recovery** also includes immediate refusals in the denominator. For example, two recoveries,
one exhausted sequence and one immediate refusal give 2/3 (66.7%) and 2/4 (50%). Interrupted, pending and
unknown outcomes are shown separately and excluded from both rates. No eligible calls means `N/A`, not 0%.

The reports read local journal records, not request traces. A rewind doesn't undo a provider call. New forks
show the copied history but don't count its calls again. Older records can establish a stop without proving
how many retries ran; those stops count toward refusals, not retry attempts or rates. Deleted sessions and
missing records can leave gaps. These statistics never initiate a retry or change the retry policy.

## What the model is given

The first message of a session carries the environment (cwd, OS, shell, date, git root), your own
`~/.freehand/AGENTS.md` if you keep one, every `AGENTS.md` from the repository root down to the current directory
(`CLAUDE.md` where a directory has no `AGENTS.md`), and the available skills, roles and MCP servers.
The system prompt is
[`src/freehand/prompt.md`](../src/freehand/prompt.md).

## Skills

A skill is a directory with a `SKILL.md` that opens with its name and description (the
[Agent Skills](https://agentskills.io) format):

```markdown
---
name: release
description: Cut a release: bump the version, tag, build, publish.
---
1. ...
```

The default profile looks in `~/.agents/skills/` (shared, read-only in Settings), then `~/.freehand/skills/`.
If you set `FREEHAND_HOME` to a different directory, only `$FREEHAND_HOME/skills/` supplies personal skills.
In a trusted folder Freehand also checks `.agents/skills/` and `.freehand/skills/` in the repository root and
then the current directory. A later skill with the same name wins. Your home directory is not a project override.

`freehand skills` (or `/skills`) lists available skills. `/NAME` asks the model to use one. Normally the model
sees the name, description and path and reads the file when a task matches. Set `disable-model-invocation: true`
in the header to keep a skill manual-only. If a header starts with `---` but does not close within 64 KiB,
Freehand also keeps the skill manual-only.

### Your own commands

A Markdown file in `~/.freehand/commands/` (and, in a folder you trust, in `.freehand/commands/` of the repository)
is a command named after it, in the terminal and the browser: `/fix-issue 42` sends the text of `fix-issue.md`,
with `42` put in at `$ARGUMENTS` (or after the text). A `description:` between `---` lines at the top is shown in
the `/` menu. It sends a message as you would type it; Freehand's own commands keep their names.

## Named agents

Run `freehand agent list`, then `freehand agent run reviewer "WORKER: check the change"` or
`freehand --agent reviewer --json -p "WORKER: check the change"`. To stream JSON with the first form, use
`freehand --json agent run reviewer "WORKER: check the change"`. These are ordinary headless sessions,
not permission boundaries or a scheduler. Use separate worktrees for concurrent writers. Resume by ID
with `freehand --resume ID --json -p "WORKER: follow up"` and no role option. Only a new session reads the role
file. An example `~/.freehand/agents/reviewer.md`:

```markdown
---
name: reviewer
description: Independently review a change
---
Read only. Report concrete issues with file and line references. Do not delegate.
```

Names use letters, digits, `_`, `.` or `-` (start with a letter, digit or `_`). The initial context lists
names and descriptions. Only the selected role's body is inserted in the child. Trusted folders can override
roles via `.agents/agents/` or `.freehand/agents/`. The child records `agent` and, when launched from another
session's Bash tool, `parent_session` in `session.json`.

## MCP servers

Freehand gives the model one tool, bash, and MCP does not change that: a server is reached with a command.

```bash
freehand mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes   # a server started as a process
freehand mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'   # one over HTTP
freehand mcp                      # list them; `freehand mcp remove NAME` removes one
freehand mcp tools files          # a server's tools, one line each
freehand mcp tools files read_file   # one tool with its description and input schema
freehand mcp call files read_file '{"path": "todo.md"}'
```

Servers are kept under `mcp_servers` in `~/.freehand/config.json`. `${NAME}` in `--env` and `--header` values is
read from the environment at each call, so a token does not have to be in the file.

A `--persistent` server is kept running between calls, one per repository (or per folder outside a repository), and is
started there. If the server configuration sets `cwd`, that directory takes precedence. Relative paths are
resolved from the calling folder; calls sharing the same resolved directory share the server.

A server that asks for OAuth (it answers `401` with a `WWW-Authenticate: Bearer resource_metadata=...` header) needs no
header and no setup. Add it by its URL; the first call that gets the `401` opens your browser to sign in, and from then
on Freehand keeps the sign-in going by itself:

```bash
freehand mcp add docs --url https://example.com/mcp
freehand mcp tools docs           # first call: the browser opens (the link is printed too), then the tools are listed
freehand mcp login docs           # the same sign-in on request, e.g. to switch accounts; `logout` forgets it
```

Freehand finds the server's authorization server (RFC 9728 and RFC 8414), registers a client there (RFC 7591), and
signs in with the authorization code flow and PKCE through a loopback address. The tokens are kept in
`~/.freehand/mcp-oauth.json` (readable by your account only) and the access token is sent as `Authorization: Bearer`.
It is renewed from the refresh token before it expires, or once after a `401`, and calls that run at the same time
share one renewal. If the server refuses the refresh token, the next call signs in again. The sign-in link is printed
on standard error, so a command run by the model, or over SSH, shows it. `FREEHAND_MCP_AUTOLOGIN=0` turns the
automatic sign-in off, leaving it to `freehand mcp login`. A server that does not allow registering a client takes
`"oauth": {"client_id": "...", "client_secret": "${NAME}", "scope": "..."}` in its `mcp_servers` entry. An
`Authorization` header of your own, as above, is used instead of a sign-in.

A session whose first message is sent while servers are set up is told their names and the `tools` and `call`
commands, nothing more. The model lists a server's tools when it wants them, so no tool description is in the
context before that, and a session without servers starts as it always did.

A server is started (or connected to) for each call, with your permissions, like any other command. Tools are all
this client asks a server for; a server's own requests (sampling, roots, elicitation) are declined. A repository cannot add servers.

## In a browser, and the desktop app

```bash
freehand web              # opens http://127.0.0.1:<port>/ in your browser; Ctrl-C stops it
freehand web --no-open --port 8123
```

These are the same sessions as in the terminal: one started here continues there with `freehand --resume`, and the
other way round. The page is its own interface, not the terminal's redrawn.
See also the [interface controls guide](web-ui.md) for previews, code wrapping and panel shortcuts:

- **Conversations.** Use `+` beside **Conversations** to start without a project, or choose **No project** from
  **Work in** on the welcome page. The desktop app starts here when it has no saved selection; `freehand web` still
  starts in the folder you launched it from. No directory is created until you start a session. Each new session gets
  `~/.freehand/workspaces/<session-id>/` as its working directory (`$FREEHAND_HOME/workspaces/` with a custom home).
  Its files persist across restarts. These sessions appear directly in **Conversations**, separate from
  **Projects**. The session menu's **Copy working directory** gives you the path. Forks share that directory, just as
  project sessions share a folder; deleting a conversation or running `freehand gc` does not delete these files.
  Remove a workspace yourself when you no longer need it. Commands still run with your permissions, not in a sandbox.
- **Files in replies.** Click a local Markdown link (`[review](output/review.pdf)`) to open a document in its
  default application. Use the `⋯` next to it, or right-click it, for **Show in Finder** (macOS), **Open in Preview**
  (PDFs and images on macOS), **Preview in sidebar**, **Download**, and **Copy path**. Images in replies also
  have the right-click menu. Sidebar previews are read-only, with file tabs and Markdown source/rendered modes.
  Relative paths use that session's working directory, including **No project**; saved conversations work too.
  Paths with spaces can use angle brackets (`[review](<output/review draft.pdf>)`) or URL encoding (`%20`).
  For files outside the working directory, its registered Git worktrees, the session directory and temporary
  directories, a direct absolute path (such as `~/Downloads/report.zip`) offers only **Show in Finder** /
  **Show in folder** and **Copy path**. Preview, download and opening in an app stay within those directories.
  Scripts, executables and unknown file types cannot be launched from a reply. Downloads are limited to 100 MB.
  Native actions run on the machine hosting Freehand, even in a browser.
- **The conversation.** Your messages, the model's replies as Markdown, and between them the model's work: what
  it thought, as quieter text (`show_thinking` makes that one line each to open, or hides it), and each run of
  commands as one line ("Ran 6 commands · 1 failed") that opens to the commands and their output as it comes.
  Where the model edited its own context, a rule crosses the conversation and says by how much; while a command
  that names the transcript runs, the rule says "The model is editing its context".
  While the model works, the line above the input says so ("Thinking", "Working", "Writing") and the input's
  edge breathes. When the turn is over, all of that folds into one line above the answer ("Worked for 2m 10s ·
  14 commands"), which opens again on a click.
- **What changed.** A chip in the header says how many files changed since your last message (since the one before
  it after an undo), even while the model works; it opens the diff, with "Undo these" (the terminal's `/undo`).
  **Split** compares old/new side by side; **Wrap** wraps long lines. Files can fold independently, and live
  refresh keeps the reading position. Panels can be resized by dragging their separators (arrow keys also work).
  Beside a narrow window's conversation the diff takes the sidebar's place; a click beside it closes it.
- **Going back.** Hover one of your messages: "back to here" rewinds the conversation by default, without
  waiting for a file scan or adding a note to the model. You can also preview and restore the files. The
  message goes back in the input with its images (the terminal's Esc Esc), to change and send again.
- **The model's context.** "Look inside the model's context" in the session's menu (`…`, which also says how full
  the context is and what the session has cost) opens the transcript the model reads and edits, item by item with
  its share of the tokens. It is for looking; nothing there changes it.
- **The input.** `/` lists the commands, `@` finds a file, `!command` runs in your own shell and shares the output
  with your next message (`!!command` does not share), images are pasted, dropped or attached; a text file attached
  or dropped goes with the message as a fenced block. In the desktop app, other files appear as removable cards
  with their name, type, size and an optional native preview; the model receives the local path. Hold Shift while
  dropping to insert an editable path instead. Your own commands (below) are listed after `/`. Enter while the
  model works sends the message to its next step, or, with a GPT-6 model at OpenAI, steers the response it is
  writing (below). Cmd/Ctrl-Enter queues a separate follow-up until the turn finishes; Shift-Enter adds a new line,
  and Esc stops the model. A queued message can be taken back ("take back") until the model reads it;
  an answer to the model's questions goes back to its question, open again as you answered it;
  ones a stop left unsent come back into the input. ↑ and ↓ go through what you sent, as in the terminal. What you
  type stays in the input when you pick a model, switch sessions or reload, and anything that comes back to the
  input (a rewound message, a suggestion) goes before it, never in its place, and Cmd+Z takes it back. A failed
  turn has "Try again", which continues from the last saved step without adding a message. To start the turn
  over instead, use the rewind button under your message. A word after `/` that is no command stays in the input
  to correct; a path such as `/usr/local/bin …` is sent. `!command` says it is running, and Esc stops it. Esc keeps
  what the model had written of its reply, for it to go on from. Math in replies ($…$, $$…$$, \(…\), \[…\]) is
  set as math.
- **Model and effort.** The chip by the send button opens one panel: type to narrow the models (a name the
  service does not list can still be used), ↑ ↓ and Enter pick one, and the reasoning effort is under them. The list
  is fetched when the page opens and kept, so the panel does not wait for a gateway. A model's star (⌘D for the
  highlighted one) keeps it among the favorites; favorites and recent choices are kept in this browser, separately
  from model configuration.
- **Finding things.** ⌘K opens a switcher for sessions (including their contents), projects and existing interface
  actions; the shortcut button beside Settings opens it too. In the desktop app ⌘F finds
  your messages and final replies (⌘G for the next match). Choose **Include agent work** in the search scope
  menu to also find intermediate updates, commands and output. If only the work matches, **Search agent work →**
  switches scopes without retyping. ⇧⌘O starts a new session in a browser, which keeps ⌘N for itself.
- **Settings.** General (how the model's thinking shows, the editor files open in, a notification when a reply is
  ready while you are elsewhere), Appearance (light or dark, type, density, language), Shortcuts, Models (sign in
  with ChatGPT or save an API key), Context, MCP servers (add, check, remove), Skills, Usage, Workspaces, Trash,
  Advanced (the defaults new conversations start with) and About.
- **Projects.** The sidebar lists the folders you have worked in, each with its sessions. `+` beside "Projects"
  adds a folder; `+` beside a project starts a session in it; its menu takes it off the list (the sessions stay,
  and working there again brings it back). "New conversation" starts one in the project you are in.
- **Sessions.** Search (the magnifier, across Conversations and Projects; it finds projects by name too), rename
  (F2, or Enter on the title), pin to the top, archive (off the list; the Conversations or project menu lists them,
  and search still finds them),
  export as a web page or Markdown, delete (the session moves to `~/.freehand/trash/`; nothing is erased). A
  session the terminal or another window is working on shows the work as it happens; what you send meanwhile waits
  in the input. With notifications on, a session that finishes in the background says so, and the tab's title
  starts with ● while one works.

Keys: `⌘N` / `Ctrl+N` new session, `⌘K` search sessions, `⌘B` the sidebar, `⌘/` every key, `⌘,` settings, `F2`
rename.

Not there: editing the transcript by hand (`/context` in the terminal opens it in your editor).

The server listens on 127.0.0.1 only and answers only requests that carry the token in the address it printed (the
page keeps it in this origin's storage, not a cookie). Anyone who has that address while the server runs can run
commands as you, so do not share it, and do not put the port behind a proxy.

The desktop app in [`desktop/`](../desktop/README.md) is a window around this page, with the system's folder dialog,
an application menu, and a mark in the Dock when a turn ends in the background. Its server keeps running when the
app quits, so turns that are running carry on, and the app shows them when it opens again; the server ends by itself
after ten minutes with nothing running and no window open.

## Headless runs

`freehand -p TASK` works on one task and prints the model's summary on stdout; what it does on the way goes to
stderr. Exit 0 means a completed result is available to review, not that the assignment was verified. Errors,
refusals, missing results and exhausted limits are held (nonzero). Startup errors use 2; Ctrl-C uses 130.
The launcher records the invocation in `$FREEHAND_HOME/supervision/` (default `~/.freehand/supervision/`).
A plain reply is not the final result while [managed jobs](#managed-jobs-and-recovery) are still pending.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its provider; `--model` and `--effort` apply to this run.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its `AGENTS.md` and
  project skills, and stderr says so when it has them.
- A task or message that is a slash command of the kind that is a message (your own, a trusted project's, a
  skill, `/init`, `/review`) is sent as the text it stands for, as in the terminal. Freehand's own commands
  (`/model`, `/undo`, ...) are interactive only.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `path`, `version`, `resumed`, `invocation` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after the tool returns; a background launch is **not** a command exit |
| `job_hold` | `jobs`, `note` | waiting for already-running commands after a request-level stop |
| `transport_fallback` | `message`, `detail` | switching from WebSocket to HTTP |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `compaction_start`, `compaction`, `compaction_failed` | token estimates, archive path or error | optional auto-compaction |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a retry is scheduled |
| `provider_refusal` | `id`, `turn`, `flags`, `retries`, `outcome` | cumulative snapshot for one affected call |
| `result` | `status`, `summary`, `session`, `model`, `usage`, `run_usage`, `invocation` | last |

For `provider_refusal`, keep the last snapshot per local `id`; **don't sum the snapshots**. `pending` is
provisional. Final outcomes are `recovered`, `exhausted` (retry budget spent), `not_retried` (ineligible),
`stopped` (a different refusal after retry), `interrupted` or `unknown`. The final `result` still reports the
invocation's outcome. See [refusal statistics](#refusal-statistics).

Use `--resume ID --fork -p TASK` or `-c --fork -p TASK` to continue in a copy. It shares the **working directory**,
not the session ID. The copy inherits prior usage and the session cost cap, not an active goal. A busy source
needs a stable checkpoint: a fork during a provider conversion can fail rather than copy mismatched settings
and history. An idle full fork keeps unverified edits separate from the last accepted transcript. Resolve
those edits before branching from an earlier reply; a rollback must not bring back discarded messages.
A worker launching a headless fork gets credit only for the copy's new work and its descendants.

Check the process exit and final status (`done` or `replied` for review). Match `invocation` to
`supervision/<invocation>.json` and inspect `decision`, `reason`, `worker_exit` and `cli_exit`. A hold does not
automatically stop an independent sibling. `usage` is cumulative, including copied history. Sum `run_usage`
once per invocation across forks and resumes instead. Neither field includes separate child sessions.
When spending is uncertain, the affected field and its corresponding receipt use `"cost_usd": null` and
`"cost_known": false`, not a zero charge. Token counts still reflect the valid counters. A later invocation
can have a numeric `run_usage.cost_usd` even when the cumulative `usage.cost_usd` is still unknown.

An interrupted run normally ends with `status: interrupted`. A handled signal exits with 128 plus the signal
number (Ctrl-C: 130; on Linux, SIGTERM: 143 and SIGHUP: 129). Interrupting a refusal hold keeps
`stopped_refusal` and the signal-derived exit code.

For a startup failure after argument parsing, `result` has `status: error`, `summary` and `error_code` instead
of model and usage fields. It includes `session` only if the stream started with a `session` event. Otherwise
`result` is the only event. `session_not_found` means no session matched and `session_not_unique` means several
did. `session_busy` means another process owns the session, including with `--refresh-config`.
`session_changed` means the client must reopen the saved connection before continuing.

`schema` is 1. It goes up when an event changes its meaning or loses a field; new events and new fields do not
change it, so ignore what you do not know.

## Trust and permissions

Freehand has no sandbox and does not ask before a command runs. Every command the model runs, and every MCP server it
calls, does whatever your account can do: read and write any of your files, use the network, push with your git
credentials. That is by design: you draw the boundary around Freehand, not inside it. For a repository or a task
you do not trust, run Freehand in a container or a VM ([container.md](container.md) has a ready setup).

The first interactive start in a folder asks whether you trust it; the answer is kept per repository under `projects`
in `~/.freehand/config.json`. Trust decides one thing: whether the folder's `AGENTS.md` (or `CLAUDE.md`) and its
project skills (`.agents/skills/`, `.freehand/skills/`) go into the first message of a session. A folder you have
not trusted cannot add instructions to the model that way. It does not limit what commands can do.

What still keeps a mistake small:

- **Undo.** `/undo` and rewinding restore the working directory's files from per-turn snapshots (below). They do not
  undo anything outside it, anything a command sent over the network, or a `git push`.
- **Environment.** `shell_environment_policy` in `config.json` keeps variables out of commands, for example
  `{"ignore_default_excludes": false}` to leave out every `*KEY*`, `*SECRET*` and `*TOKEN*` variable
  ([config.md](config.md)).
- **Hooks.** A `pre_bash` hook in `config.json` sees every command first and can refuse it, which is where a policy
  of your own goes (for example, no `git push`).

See the [security model](security.md).

## Undo

Before each of your messages the files are snapshotted into a private repository for the folder, shared by its
sessions, in `~/.freehand/snapshots/` (in a git repository it reads the project's own objects instead of copying
them, and never writes to your repository, index or branches); `/undo` restores them, one turn at a time.
Freehand skips files your `.gitignore` excludes, common download partials (`.part`, `.crdownload`, `.download`),
files larger than 10 MiB and rebuildable folders (`node_modules`, `.venv`, `venv`, `__pycache__`, tool caches).
A file that grows past the limit stops being captured. Undo does not truncate it to an earlier, smaller version.
Keep your own backups for these files.

**Putting overwritten files back.** If you choose **Revert anyway**, Freehand keeps a copy of the files it
replaces. **Put them back** restores those saved versions, not just the lines you lost. In the terminal, the
next `/undo` can offer the same recovery. If you edit an affected file after the rewind, restoring that copy
can overwrite your newer work. To keep both versions, copy your current files elsewhere or commit your edits
before restoring, then compare the versions. Saving in your editor alone is not a backup.

A turn can capture up to 100 MiB of changed regular file contents across its start and end, before compression.
The initial scan can count the whole folder, except unchanged files borrowed from a project's Git history.
If the limit is exceeded or disk space is low, Freehand skips the file checkpoint rather than offering a partial
undo. This does not limit files the agent can work on.

When sessions overlap in one working folder, Freehand cannot tell which one made each edit. It refuses to
undo ambiguous changes, even with force, and keeps that protection when the other session's checkpoints
expire. Use separate worktrees for concurrent edits. Rewinding only the conversation does not restore files.

Each session keeps up to 100 file checkpoints. After 30 days without a new file checkpoint or recorded turn end,
its file history expires. Older file diffs and restores may no longer be available; your conversations and working
files are not deleted. Shared content stays while another session still needs it. Reclamation is not immediate:
Freehand periodically checks idle stores and keeps recent objects for at least a day. `freehand gc --dry-run`
previews stale temporary data and unused references; `freehand gc` also asks Git to compact eligible stores.

Each snapshot starts alongside the first model call. The first command waits for it, not the model. Undo is off
when the working directory is your home directory.

## Files

| Path | Contents |
|---|---|
| `~/.freehand/auth.json` | credentials (mode 0600): ChatGPT registrations and saved API keys |
| `~/.freehand/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.freehand/AGENTS.md` | your own instructions for every session |
| `~/.agents/skills/`, `~/.freehand/skills/` | your skills |
| `~/.freehand/sessions/` | one directory per session: transcript, journal, recovery state and snapshot list |
| `~/.freehand/trace/` | per-session model call traces, separate from editable history |
| `~/.freehand/supervision/` | per-invocation headless receipts |
| `~/.freehand/agents/` | optional named Markdown roles |
| `~/.freehand/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.freehand/models.json` | cached model list and context windows |

## Updates

**For this fork**, update the `experiment/freehand-next` checkout and rebuild or reinstall from it. Do not use
`freehand update` to select a fork revision: the pip fallback installs Microsoft FreeHand. See
[Run this fork](../README.md#run-this-fork).

Interactive terminals check PyPI in the background at startup and during long sessions. Terminals sharing a
Freehand home make at most one request every 24 hours, even if several are open. A check never interrupts the
current session to announce or install a new version. The standalone web interface does not check separately.

**New default `install.sh` installations on macOS and Linux update automatically.** Freehand installs
that release's matching GitHub tag in a separate directory, checks `freehand --version`, then switches the launcher
for future sessions. Running sessions keep their version. An installation failure leaves the current launcher in
place. An explicit `freehand update` still installs from GitHub `main`.

**Direct `pip install freehand-ai` installs in writable virtual environments or the Python user site also update
by default.** Freehand downloads the exact release wheel from public PyPI and waits up to a day for CLI sessions
using that installation to exit. pip checks the installation plan offline. If new dependencies are needed or the
installed pip cannot preview the plan, the update is left for `freehand update`. Automatic installs do not upgrade
other packages. pip updates in place; `--rollback` is only for managed script installs. If interrupted, reinstall
with `python -m pip install --force-reinstall freehand-ai` in the same environment.

**Plain `uv tool install freehand-ai` and `pipx install freehand-ai` installations update by default.** After
sessions exit, Freehand confirms the manager still targets this installation and asks it to upgrade that tool to
the exact release. The manager may update dependencies in the tool environment. These are in-place updates without
`--rollback`. If a tool is pinned, its receipt is unrecognized, or the manager cannot confirm the target directory,
use the original manager to update manually.

Set `"auto_update": false` in `~/.freehand/config.json` for notices only, especially if using a private package
index or pinned environment. pip does not record the index or the original version constraint. Older releases need
one manual upgrade to gain this behavior. Shared system packages, Git and local
source installs stay manual. If an update is still available at the next start, the terminal shows:

```
Freehand 0.2.2 is available: freehand update
```

`"update_check": false` or `FREEHAND_NO_UPDATE_CHECK=1` disables checking, notices and automatic installation.
Headless runs (`freehand -p`) and source checkouts never check. A repository cannot change these settings.

For managed installs, `freehand update --rollback` restores the previous launcher offline without changing settings
or conversations. Turn off automatic updates first to stay on that version. Old builds remain in `.freehand-versions`
beside the launcher (normally `~/.local/bin/freehand`); they take disk space but may still be serving running sessions.
`previous` in that directory also launches the previous build directly. These private environments are not managed
by `uv tool upgrade` or `uv tool uninstall`.

## Long commands and the prompt cache

While a command runs, Freehand can refresh the Anthropic prompt cache rather than pay to rewrite the conversation
when its five-minute lifetime ends. By default it repeats the last cached request every 240 seconds from request
start, with `max_tokens: 0`. It never generates a reply or sends refreshes while waiting for you.

Each refresh is a paid request. Reported usage counts toward the session total and is logged as `cache_keepalive`
in `log/journal.jsonl`. Freehand skips refreshes if pricing or the original bill is unknown, or the cache has
expired. It stops on a miss, incomplete bill or error, or if the next read would use up the savings or exceed
`max_cost_usd`. Set `cache_keepalive_s` to `0` or `null` to turn it off, or `cache_keepalive_max` to limit refreshes
per command.

## Prices

The cost shown to you and to the model comes from a built-in table of list prices
(`PRICING` in [`runtime/agent.py`](../src/freehand/runtime/agent.py), with the date each block was read). Providers
change prices; when the table is out of date, set `pricing_per_token` in a session's `config.json`. A model the table
does not know shows no cost rather than a wrong one. With a ChatGPT sign-in the figure is what the tokens would cost
at API prices, not what you are charged.

### Mistral 5 API prices

[Mistral's standard API pricing](https://docs.mistral.ai/inference/pricing) on 2026-12-25 lists the following
USD rates per million tokens. **No separate long-context tier is listed** for either model. In particular,
[Astra's 272,000-input-token price threshold](astra.md) does not apply here.

| Model | Uncached input | Cached input | Output |
| --- | ---: | ---: | ---: |
| Mistral 5 Flash | $0.21 | $0.025 | $0.60 |
| Mistral 5 Nano | $0.105 | $0.0125 | $0.30 |

You pay for tokens processed per request, not for the configured window. A Flash call with 500,000 input
and 10,000 output tokens costs about **$0.111** uncached. If 400,000 of those input tokens are cache hits,
it costs **$0.037**: $0.021 fresh + $0.010 cached + $0.006 output. Nano costs half as much. Thinking tokens
included in completion usage count once. A higher effort can produce more tokens, not a higher unit price.

Each tool follow-up or new turn can send the history again. On the direct Mistral API, Freehand includes a
stable `prompt_cache_key` for these models unless disabled in the session's `config.json`. This can help
[reuse a shared prefix](https://docs.mistral.ai/inference/conversations/advanced/prompt-caching); only
reported cache hits get the discount. They still occupy context. If an enterprise request is actually
[served as Priority](https://docs.mistral.ai/inference/priority-tier), the estimate uses 1.75× the standard
cost after cache discounts. Freehand doesn't request Priority by default. Gateways may price differently;
for these models a reported charge takes precedence over list rates. Explicit `pricing_per_token` rates
still override estimates. Check the provider's usage report for actual charges.

## Steering a running response

A message you send while the model works normally waits for its next step: after the command it is running, before
it is called again. With the GPT-6 family at OpenAI (a ChatGPT sign-in or an OpenAI API key), the interactive
session and the browser instead use the Responses API's WebSocket mode and send the message into the response the
model is writing (`response.steer`). The service lets the model finish the item it is on (a paragraph of its reply,
a thought, a tool call) and continues in a new response that has your message, so the model changes course without
first finishing what it was doing. A response that ends in a command is not continued by the service; your message
then goes with the command's output, as before. `"mid_turn_steering": false` in `config.json` turns this off,
`true` turns it on for a gateway that supports it; headless runs never use it.

### Questions from the model

In the terminal, browser and desktop app the model can call `request_user_input` with up to three questions.
To disable this tool, turn off **Settings → General → Proactive questions** in the browser or desktop app,
or set [`"request_user_input": false`](config.md#questions-from-the-model).
By default the tool returns immediately so independent work can continue. Answer above the message input. In
the terminal the question opens as a card in place of the input as soon as it arrives, or once you pause if you
are typing, and your draft stays as it is. Its choices are numbered and the first is highlighted: Enter, the
number, or one click on a choice answers, and the last row is the one to type an answer of your own on. Several
questions have a mark each in the card's frame (click one to go to it) and end on a page that lists your answers,
where Enter sends them; one question is sent at once.
Esc declines the request; F2 goes back to your draft and returns to the question.
Choose an option or type your own answer; with several questions you can move between
them and change an answer until you send. The reply goes to the model like a steering
message, or starts a new turn if it has already finished. With `wait: true` the tool instead waits for your answer
or an explicit skip. A regular message never counts as an answer. No option is selected on your behalf.

If work later depends on an unanswered request, the model can wait for it by passing its `request_id` and
`wait: true` instead of asking again. While a request is pending, a new call returns the outstanding IDs and
question titles unless the model explicitly adds independent questions with `append: true`. The browser and
desktop app show one question at a time. Use the arrows to move between groups. Sending or skipping applies
only to the current group.

When a turn finishes normally, its unanswered groups expire unless you have selected an option or typed an
answer in that group. Even a partial draft keeps every question in the group. Other groups expire independently.
Expiry sends no reply and never means you agreed or skipped. A blocking request still waits for you.

The browser reports only which groups have drafts, not what you typed. At the end of a turn, Freehand gives
connected windows up to one second to report. A sleeping or disconnected window may miss that check.
Pending questions survive switching conversations or reloading the browser while the same service is running,
but unsubmitted answers do not. Stopping the turn dismisses pending questions.
Questions are not permission checks: commands still run without approval.
Headless runs and ACP clients do not receive this tool.

### Local images in an edited transcript

An explicit image attachment in a user message can point to a local image, for example a `file:///tmp/shot.png`
URL or a path relative to the session's working directory. Freehand reads only regular PNG, JPEG, GIF or WebP
files under the working directory, the session's `images` folder or the system temporary directories. The limit
is 20 MB or a smaller configured `image_max_bytes`. Plain text paths and tool arguments do not attach files.

When Freehand takes up a local attachment, the image is copied to `image-blobs/` in that session. The transcript
keeps a short content reference. Each request sends the saved image, even if the original file later changes or
is deleted. Add the path again to show a newer screenshot. If a local file cannot be used, a text note replaces
only that attachment. Keep `image-blobs/` with the transcript when moving a session; forks copy it automatically.

### Optional fixed-threshold context compaction

By default, the model decides what to keep by editing its own transcript. To enable automatic rolling summaries,
open **Settings → Context** in the browser or desktop app: turn on **Summarize automatically**, set where it
starts (a token threshold), and choose how much recent context to keep. Save for new conversations, or for the current conversation and
new defaults. A running turn finishes before the setting changes. Turning it off restores model-managed behavior
for future requests; existing summaries remain. While it is off, a last-resort fallback still summarizes once
if the context would no longer fit the model's window. See [configuration](config.md#optional-context-compaction) for
JSON settings, per-model overrides, archives, token estimates and the information that summaries may lose.
