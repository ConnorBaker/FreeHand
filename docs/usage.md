# Usage

## Commands

```bash
freehand login            # Continue with ChatGPT: requests count toward your ChatGPT plan (Plus or Pro)
freehand login anthropic  # or save an API key instead (also: login openai); it is asked for, never an argument
freehand status           # which credentials are there
cd your/project
freehand                  # interactive session in this directory
freehand -c               # continue the last session here (--resume to pick one)
freehand --resume ID --refresh-config   # save today's model and compaction settings to this session
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
freehand -p "..." --json  # headless with one JSON event per line on stdout
freehand -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | freehand -p -  # headless: the task is read from standard input
freehand check            # a few small live requests that confirm the sign-in works end to end
freehand --provider anthropic        # Claude through the Anthropic API (ANTHROPIC_API_KEY)
freehand --provider openai-chat --api-base https://openrouter.ai/api/v1 --model <id> --api-key-env OPENROUTER_API_KEY
freehand models           # the models you can use (--provider for another provider's, --sync to refresh catalog)
freehand skills           # the skills a session here is told about
freehand acp              # ACP v1 over stdio for editors and other clients (see acp.md)
freehand web              # the same sessions in a browser window (see below)
freehand mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
freehand sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
freehand stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
freehand doctor           # offline environment and security self-check (no API calls)
freehand gc               # reclaim disk space under ~/.freehand (--days 30, --dry-run)
freehand update           # upgrade with whichever tool installed Freehand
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

| Key | What it does |
|---|---|
| Enter | send; while the model works, the message is delivered at its next step |
| ↑, ↓ | go through what you sent; past the newest, back to what you were typing |
| ↑ on an empty input, while the model works | take back the last queued message before the model reads it |
| F2 | answer a pending question without losing your draft; ↑/↓ select or type, Enter confirms, F3 skips, Esc returns |
| Ctrl-R | search what you sent (also while the model works); the pick goes in the input |
| Ctrl-F | find words in the conversation: Enter or `n` older, `N` newer, Esc closes |
| Alt-↑, Alt-↓ (Ctrl-↑, Ctrl-↓) | go to your previous or next message in the conversation |
| End | back to the newest, after scrolling |
| Alt-P | switch model |
| Ctrl-L | draw the screen again |
| Alt+Enter, Ctrl-J | new line (Shift+Enter too, in terminals that tell it apart) |
| Ctrl-G, Ctrl-X Ctrl-E | write the message in `$VISUAL` or `$EDITOR`; what is saved comes back to send |
| Ctrl-Z | suspend to the shell; `fg` brings it back |
| Esc, Ctrl-C | interrupt; background jobs continue outside goals, stop when a goal is paused |
| Esc Esc | clear the input (↑ brings it back), or rewind to before one of your messages |
| Ctrl-V | paste an image (or drag an image file in) |
| Ctrl-O | show the commands' output in full (a running one as it comes), and fold it again |
| PgUp, PgDn | scroll the conversation |
| Ctrl-D | quit; the conversation stays in the terminal's scrollback (while the model works, a second Ctrl-D) |
| `?` | list the shortcuts |

Type `/` for commands and `@` for files (the model reads a file itself if it wants to). A long paste is shown
collapsed. Start a line with `!` to run a command yourself and share its output with the model; `!!` runs it without
sharing.

| Command | What it does |
|---|---|
| `/fast` (`on`, `off`, `status`) | toggle or inspect [Fast mode](config.md#responses-processing-tier) (higher usage) |
| `/model`, `/effort`, `/thinking`, `/theme`, `/resume` | arrow-key pickers; `/model` also takes a name it does not list |
| `/theme auto` | follow terminal appearance where supported; run again to recheck the background |
| `/refresh` | [refresh this session’s model and compaction settings](config.md#refresh-a-session) (may enable Fast) |
| `/resume` keys | Ctrl-A every folder's sessions, Ctrl-R rename, Ctrl-D delete (to `~/.freehand/trash`) |
| `/init`, `/review` | ask the model to write an AGENTS.md for this repository, or to review the uncommitted changes |
| `/goal` | show the session goal; `/goal <objective>` starts one and checks completion ([details](#session-goals)) |
| `/context` | open the model's editable transcript in `$EDITOR` |
| `/context view` | see the current context in reading order, by kind and by largest items |
| `/context edits` | list changes to the context; use `/context edits 2` or `/context edits last` for the diff |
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
| `/ps` | list running commands in this client, unreported session work and recent exits |
| `/stop` | request termination of one background command by job ID, e.g. `/stop t001_c1` (see `/ps`) |
| `/status`, `/usage` | model, credentials, context, token use, MCP servers and skills |
| `/new` (or `/clear`), `/rename` | start a fresh session (in the same folder, as trusted as this one), name this one |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/login` | continue with ChatGPT or paste an API key (typed unseen) |
| `/logout` | remove the ChatGPT sign-in or a saved key; asks which when there are several |
| `/help`, `/quit` (or `/exit`) | commands by group and the keys; leave |

Additional folders are saved in your local Freehand settings for the selected project. The `@` picker inserts
absolute paths for their files. Other projects have their own lists; the working directory and file preview and
undo boundaries stay the same. In web and desktop, the project picker's **Additional folders…** menu also manages
these folders.

With `auto`, supported terminals notify Freehand when their appearance changes. Other terminals are detected at
startup; run `/theme auto` again to request a fresh background reading. Explicit `light` and `dark` selections stay
fixed. If the terminal does not answer a fresh query, the current palette stays in use.

A word after `/` that is no command is not sent to the model: Freehand says so and offers the closest one.

A turn longer than 30 seconds rings the terminal bell when it ends; set `"notify": "system"` (macOS notification) or
`"off"` in `~/.freehand/config.json`.

### When a provider declines a prompt

A policy decision can arrive in an HTTP error or inside an otherwise valid stream. Check the scope before
continuing. `stopped_refusal` ends the turn; a flag alone does not establish what went wrong.

- **Request only:** `content_policy_violation`, `cyber_policy`, a prompt flag or a model refusal stops that turn.
  Don't resubmit it. You can ask a different, permitted question in the same session. `invalid_prompt` alone
  doesn't prove a policy violation: check the diagnostic. Correct a confirmed input error; hold an unclear
  rejection for review instead of retrying it.
- **Conversation:** [`misalignment_policy_violation`][monitoring] stops further requests in this conversation.
  Review the original instructions, the provider diagnostic and what actually ran. You can inspect the session
  locally, but reopening, resuming a goal, rewinding or forking it does not clear the stop. A headless attempt
  returns a [hold](worker-supervision.md) without another model call. If the decision seems mistaken, report it
  to the provider rather than continuing the stopped workflow elsewhere.

Freehand discards actions from a refused response or one cut off by `content_filter`. This is different from
reaching an output token limit. A refusal during automatic summarization stops the turn too. Accepted requests
still count toward usage. Unaccepted submissions stay in local history, not in later requests. An unfinished
goal is blocked, not automatically resumed. Earlier accepted exchanges and file changes remain: a stop is
neither a rollback nor redaction of local files, attachments or request traces.

[monitoring]: https://developers.openai.com/api/docs/guides/safety-checks/misalignment-monitoring

**Upgrading from an older build:** if the last error said “sent a reply that could not be read: Invalid
prompt: your prompt was flagged…”, reopen the same conversation with the updated build and send a different
question. Opening the session alone does not change the saved transcript. When you submit, Freehand can
exclude consecutive declined submissions at the end of an unchanged Responses transcript if the saved error
and journal identify them. It does not guess when those records disagree or an edit or accepted call intervenes.
For a headless request-only refusal, `-p` with `--resume SESSION` can likewise continue with a
different question. Local files, including the original `task.md`, are not redacted.

### Reviewing a provider stop

Freehand automatically prepares a **local Support draft** when a provider refusal stops a turn or a request is
flagged during a turn. You don't need to run a command or enable tracing. Nothing is uploaded or copied to the
clipboard automatically.

- **Terminal:** a stop shows the draft and its location, including when you reopen the stopped session.
  An earlier flag shows its file location without replacing the final answer.
- **Browser:** expand **Support draft (local · not sent)** under the receipt. **Copy draft for review** copies
  only the message, not the provider's raw error or the surrounding conversation.
- **Headless workers and editor sessions:** the draft is saved even when nobody is watching. A top-level
  `-p` run prints the location on stderr. The draft isn't added to JSON results, editor messages or model input.

Inside the session folder (normally `~/.freehand/sessions/SESSION/`), each terminal refusal gets a
`support/turn-N.txt` before Freehand waits for running jobs. Earlier flags are saved separately as
`support/turn-N-flag-M.txt`, even if the turn later succeeds. They show up as individual request notices, not
failed turns. Each file contains a complete message for review, with no fields you have to fill in.

After cleanup the terminal, browser, headless and editor clients also save a **private** snapshot of linked jobs
and workers in `log/stops/turn-N.txt`. Don't send that file. Reopening a hold doesn't create a new incident.
If saving the Support draft fails, you can still copy the preview. Freehand rebuilds the preview from the receipt,
not from edits to a saved file. A reporting failure doesn't change the provider's decision.

For older incidents, updated job details or a second copy, these read-only views are optional:

```sh
freehand trace SESSION --stops             # latest stop, jobs and linked workers; lists earlier stop turns
freehand trace SESSION --stops --turn N    # select an earlier local turn, not an API request number
freehand trace SESSION --support --turn N  # print a draft for review (omit --turn for the latest)
```

Both views are local and read-only, even if call tracing is unavailable. They do not upload anything, contact
an API, resume a turn, acknowledge receipts, or spend allowance. A unique session ID prefix is enough. Do **not**
send the ordinary `trace --request` output: it contains the actual request, not a redacted report.

`--stops` starts with the lead's stop. It shows managed jobs and direct workers launched during that submission,
including receipts written after the stop. Rerun it after cleanup to see late exits. A journal or trace warning means
diagnostic logging is incomplete, not that the refusal was reversed. Workers are matched by parent
session, operation and, where recorded, invocation. Older operation-only links are labeled. A later invocation
of the same worker never replaces the original. A refusal hold alone does not prove a new provider decision.
Missing or incomplete receipts are unknown. Verify partial effects; a successful process exit is not proof of task
completion. Use `/ps` and `/goal` to inspect outstanding work before sending a different permitted request.

New `turn_end` refusal receipts in `log/journal.jsonl` include a small `provider_stop` object. It records the running
runtime fingerprint, interface, provider, phase, scope and available transport evidence at the time of the stop.
A failed WebSocket upgrade has its own HTTP status and optional request ID. A later socket event does **not**
inherit either. An HTTP 200 stream may still contain a refusal. A response ID is not a request ID. Unrecognized,
ambiguous or unavailable fields (including older receipts and private model aliases) are shown as `unknown`;
the report never guesses from the error text, installed package, or current session configuration.

`--support` prints one draft in the same format as the automatic report. Drafts omit prompts, error text,
activity, paths, local IDs, runtime hashes and authentication data. Review the provider identifiers before
sharing. You can add a short redacted task description or safe error wording if helpful. For OpenAI, see
[reporting a suspected mistake](https://help.openai.com/en/articles/20001326) and
[contacting Support](https://help.openai.com/en/articles/6614161). Keep related examples in one case. A draft
is not a submission, a finding of error, or an appeal. The original journal, output and traces remain private
and can contain sensitive details.

### Inspecting context

`/context view` shows the current transcript by item type and estimated token share. For example, if a long
build log is taking up most of the window, look for it under **Largest items**. If the model later replaces
that log with a short summary, `/context edits last` shows the before-and-after diff. Use `/context edits` to
pick an earlier edit or `/context edits 2 full` to expand folded lines in the second edit.

In the browser, open `/context` and switch between **Now** and **Edits**, or click an edit in the conversation.
These views read local data without changing the transcript or calling the model. Older traces may not record
the full pre-edit history. In the terminal, `/context` without arguments opens the transcript in your editor.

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

Only while pursuing a goal, the worker has `get_goal` and `update_goal`. A plain reply leaves the goal active and
starts another turn. The worker checks current evidence against the full objective before marking it complete.
There is no separate reviewer. The worker is instructed to mark a blocker only after the same impasse for three
consecutive goal turns. Resuming starts a fresh audit. Freehand also pauses on three identical non-actions or
unchanged failed tool results; successful polling can continue. Refusals and usage limits stop work immediately.

**There is no default goal step, continuation or token cap.** Continuing uses additional model calls. Existing
session cost and turn limits still apply. Optional budgets can be combined:

```text
/goal --tokens 50000 --steps 300 Fix the failing tests and verify the fix
/goal resume --tokens 80000
/goal resume --steps unlimited
```

`--tokens` sets a total for this goal across runs, counting uncached input plus output. It is checked between
model calls, so the last response can exceed it. `--steps` caps worker iterations per start or resume. Omitted
options retain the previous budgets on resume; `unlimited` explicitly removes a budget. `/goal` shows usage and
active time, excluding idle time and other turns. No background service keeps working after you quit.

`/goal` and `get_goal` report lead, worker and combined uncached input plus output, including direct worker
session and active counts. The lead budget does **not** include workers. Each new goal tracks only the usage
its headless workers report while working for it, even when resuming an older worker. `/usage` in the terminal
shows lifetime session totals instead; goals created before this accounting existed also show that explicitly
labelled session total rather than guessing which goal a child served. These local counts are not plan limits.

The totals read saved metadata on demand, not on every model call. They include direct named and plain `-p`
children in the same Freehand home, not grandchildren, other homes or deleted sessions. Children retain their
original parent. Use the same build for workers: older workers cannot report goal-specific usage. Running calls
may not have reported tokens yet. An unavailable counter makes the displayed total incomplete.

With pending background Bash work a plain reply waits without polling the model. A completion or new message
wakes the session. Inspect the results before ending the goal. Pausing or interrupting a goal requests cleanup of its
managed jobs and prevents later wakeups; check for partial effects before resuming. Detached jobs launched outside the
managed Bash option are not tracked. Specify `timeout_s` for background work: unlike foreground commands,
there is no default timeout. A goal's token and step budgets are not wall-clock limits.

### Interruptions and handoff

Use `/ps` or `/goal` in the terminal or browser to inspect outstanding work without running the model. `/ps`
also lists up to five recent Bash exits from the journal tail. `/stop ID` addresses only a live job in this client.
After a restart, uncertain commands are **not** automatically retried, killed by saved PID or reattached. Inspect
`log/outputs/` in the session directory and check the actual files or external service before repeating work.
A stopped process may have produced useful results; a successful exit does not verify those results.

`/goal resume` supplies a compact, request-local summary of the goal's unreported operations. An unrelated question
won't consume it or restart the goal. Session-only interruptions go to the next ordinary request. A crash while
saving the response can repeat a notice. Historical sessions without operation IDs are not scanned for missing
notifications: the conversation may have been edited intentionally. See [recovery design and sources](interruption-recovery.md).

### Finishing a job on a request hold

If a provider declines a **request**, Freehand stops dispatching work. A top-level session automatically waits
for its already-running managed background commands. There is nothing to enable. Each command keeps its original
`timeout_s` from launch: a build with two minutes left still has two minutes left, not a fresh timeout. Commands
without a timeout get up to 30 seconds from the hold. The deadlines run concurrently. The client remains busy
through cleanup, which can take longer. Use `/ps` to inspect the jobs or `/stop ID` to stop one.

This does not restart the turn or retry the declined request. Unsent follow-ups return to the composer. A goal
stays blocked. Completed jobs leave exit receipts and logs to check, not evidence that the entire task succeeded.
A conversation-wide stop, exhausted budget or explicit cancellation does not grant this wait. Linked workers
cannot start another command or model request on the held lead's behalf. Already-running shell scripts can still
have effects; this is not a sandbox. See [worker supervision](worker-supervision.md#decide-what-can-continue).

## What the model is given

The first message of a session carries the environment (cwd, OS, shell, date, git root), your own
`~/.freehand/AGENTS.md` if you keep one, every `AGENTS.md` from the repository root down to the current directory
(`CLAUDE.md` where a directory has no `AGENTS.md`), and one line per skill. The system prompt is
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

Freehand looks in `~/.freehand/skills/`, and in a folder you trust also in `.agents/skills/` and
`.freehand/skills/` of the repository and of the current directory. The model is told each skill's name,
description and path, and reads the file itself when a task matches; nothing of a skill is in the context until
then. `freehand skills` (or `/skills`) lists what a session is told about. Without skills the first message is what
it was. `/NAME` (a skill's name) asks the model to use that skill.

### Your own commands

A Markdown file in `~/.freehand/commands/` (and, in a folder you trust, in `.freehand/commands/` of the repository)
is a command named after it, in the terminal and the browser: `/fix-issue 42` sends the text of `fix-issue.md`,
with `42` put in at `$ARGUMENTS` (or after the text). A `description:` between `---` lines at the top is shown in
the `/` menu. It sends a message as you would type it; Freehand's own commands keep their names.

## Named agents

Run `freehand agent list`, then `freehand agent run reviewer "WORKER: check the change"` or
`freehand --agent reviewer --json -p "WORKER: check the change"`. These are ordinary headless sessions,
not permission boundaries or a scheduler. Use separate worktrees for concurrent writers. Resume by ID
without `--agent`; only a new session reads the role file. An example `~/.freehand/agents/reviewer.md`:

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
  Files must be in the working directory, the session directory, or a system temporary directory. Missing files
  show an error. Scripts, executables and unknown file types can be revealed or downloaded, not launched from a
  reply. Downloads are limited to 100 MB. Native actions run on the machine hosting Freehand, even in a browser.
- **The conversation.** Your messages, the model's replies as Markdown, and between them the model's work: what
  it thought, as quieter text (`show_thinking` makes that one line each to open, or hides it), and each run of
  commands as one line ("Ran 6 commands · 1 failed") that opens to the commands and their output as it comes.
  Where the model edited its own context, a rule crosses the conversation and says by how much (click it to see
  what the edit changed); while a command that names the transcript runs, the rule says "The model is editing its
  context".
  While the model works, the line above the input says so ("Thinking", "Working", "Writing") and the input's
  edge breathes. When the turn is over, all of that folds into one line above the answer ("Worked for 2m 10s ·
  14 commands"), which opens again on a click.
- **What changed.** A chip in the header says how many files changed since your last message (since the one before
  it after an undo), even while the model works; it opens the diff, with "Undo these" (the terminal's `/undo`).
  **Split** compares old/new side by side; **Wrap** wraps long lines. Files can fold independently, and live
  refresh keeps the reading position. Panels can be resized by dragging their separators (arrow keys also work).
  Beside a narrow window's conversation the diff takes the sidebar's place; a click beside it closes it.
- **Going back.** Hover one of your messages: "back to here" rewinds the conversation, the files, or both, and
  puts the message back in the input with its images (the terminal's Esc Esc), to change and send again.
- **The model's context.** "Look inside the model's context" in the session's menu (`…`, which also says how full
  the context is and what the session has cost) opens the transcript the model reads and edits, item by item with
  its share of the tokens. **Edits** in the same panel lists every edit of the context: the context before and
  after on one scale, what the model said before it edited, and each item the edit removed, wrote or changed, with
  its diff (long cuts are folded; "Show every line" opens them). It is read from the call trace, which the model
  does not see. Both are for looking; nothing there changes the context.
- **The input.** `/` lists the commands, `@` finds a file, `!command` runs in your own shell and shares the output
  with your next message (`!!command` does not share), images are pasted, dropped or attached; a text file attached
  or dropped goes with the message as a fenced block. In the desktop app, other files appear as removable cards
  with their name, type, size and an optional native preview; the model receives the local path. Hold Shift while
  dropping to insert an editable path instead. Your own commands (below) are listed after `/`. Enter while the
  model works sends the message to its next step, or, with a GPT-6 model at OpenAI, steers the response it is
  writing (below). Cmd/Ctrl-Enter queues a separate follow-up until the turn finishes; Shift-Enter adds a new line,
  and Esc stops the model. A queued message can be taken back ("take back") until the model reads it;
  ones a stop left unsent come back into the input. ↑ and ↓ go through what you sent, as in the terminal. What you
  type stays in the input when you pick a model, switch sessions or reload, and anything that comes back to the
  input (a rewound message, a suggestion) goes before it, never in its place, and Cmd+Z takes it back. A failed
  turn has "Try again", which sends the message once more. A word after `/` that is no command stays in the input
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
  words in the conversation, opening folded work where they are (⌘G for the next). ⇧⌘O starts a new session in a
  browser, which keeps ⌘N for itself.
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

`freehand -p TASK` works on one task and prints the successful reply on stdout. Activity and diagnostics go to
stderr. [Automatic supervision](worker-supervision.md) covers every headless worker, including `agent run` and
resumes. Exit 0 means a `done` or `replied` result is ready to review, **not** that the task passed its checks.
A refusal, error, limit or incomplete result holds the assignment (exit 1). Startup errors such as missing
credentials or no task return 2. Interrupts return 129 (SIGHUP), 130 (SIGINT) or 143 (SIGTERM).
Supervision never resubmits a worker.

If the model starts a background Bash command, `freehand -p` waits for it even after the model replies. Freehand
sends the result back to the model when the command finishes. It makes no model calls while waiting. If the run
reaches `max_turns` or `max_cost_usd`, Freehand stops any remaining background commands before exiting.
On a [request hold](#finishing-a-job-on-a-request-hold), running jobs may finish without sending results back
to the model. The invocation still returns a hold, even if every job succeeds.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its provider; `--model`, `--effort` and (on Responses)
  `--fast` or `--no-fast` apply to this run. Add `--refresh-config` to persist the latest model defaults and
  compaction settings before applying those temporary flags. The refresh summary goes to stderr.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its `AGENTS.md` and
  project skills, and stderr says so when it has them.
- A task or message that is a slash command of the kind that is a message (your own, a trusted project's, a
  skill, `/init`, `/review`) is sent as the text it stands for, as in the terminal. Freehand's own commands
  (`/model`, `/undo`, ...) are interactive only.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `invocation`, `path`, `version`, `resumed` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after it |
| `job_hold` | `jobs` (job ID to seconds left at the hold, rounded up), `note` | waiting after a decline |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `compaction_start`, `compaction`, `compaction_failed` | token estimates, archive path or error | optional auto-compaction |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `invocation`, `summary`, `session`, `model`, `usage`, `run_usage` | last |

`invocation` identifies the private record in `~/.freehand/supervision/` (or `$FREEHAND_HOME/supervision/`).
Startup failures may omit the session, usage or both. Check the process exit even if you receive a result.
`usage` is cumulative for the session. To count each invocation once, sum `run_usage`, including on `--resume`.
These counters do not include separate child sessions.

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

**Revert** on a file uses the same turn boundaries as rewind. Freehand first tries to remove just the
agent's edits. If that is ambiguous, it asks before overwriting your changes. A confirmation only applies to
that checkpoint and those versions of the files. If another edit intervenes, review again. After an overwrite,
**Put them back** in the browser (or the next `/undo` in the terminal) can recover your edits, provided the
restored files have not changed again. The offer belongs to the current client, not a permanent undo stack.

Before each of your messages the files are snapshotted into a private repository for the folder, shared by its
sessions, in `~/.freehand/snapshots/` (in a git repository it reads the project's own objects instead of copying
them, and never writes to your repository, index or branches); `/undo` restores them, one turn at a time. Files your `.gitignore` excludes are not
snapshotted, nor are files over 1 MB (data, media, archives) or folders that can be made again (`node_modules`,
`.venv`, `venv`, `__pycache__`, tool caches); a file left out once stays out for the session. The snapshot is taken
while the model is first called, so it does not hold the model up; the model's first command waits for it. Undo
is off when the working directory is your home directory.

## Files

| Path | Contents |
|---|---|
| `~/.freehand/auth.json` | credentials (mode 0600): the ChatGPT sign-in and saved API keys |
| `~/.freehand/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.freehand/AGENTS.md` | your own instructions for every session |
| `~/.freehand/skills/` | your skills |
| `~/.freehand/sessions/` | one directory per session: transcript, journal, call trace, its list of snapshots |
| `~/.freehand/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.freehand/models.json` | cached model list and context windows |

## Long commands and the prompt cache

While a command runs, Freehand can refresh the Anthropic prompt cache rather than pay to rewrite the conversation
when its five-minute lifetime ends. By default it repeats the last cached request every 240 seconds from request
start, with `max_tokens: 0`. It never generates a reply or sends refreshes while waiting for you.

Each refresh is a paid request. Reported usage counts toward the session total and is logged as `cache_keepalive`
in `log/journal.jsonl`. Freehand skips refreshes when prices are unknown or the cache has already expired, and
stops refreshing that request on a miss or error. It also stops if the next read would use up the savings or exceed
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
By default the tool returns immediately so independent work can continue. Answer above the message input, or
press F2 in the terminal. Choose an option or type your own answer. The reply goes to the model like a steering
message, or starts a new turn if it has already finished. With `wait: true` the tool instead waits for your answer
or an explicit skip. A regular message never counts as an answer. No option is selected on your behalf.

Pending questions survive switching conversations or reloading the browser while the same service is running.
Stopping the turn dismisses them. Questions are not permission checks: commands still run without approval.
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
