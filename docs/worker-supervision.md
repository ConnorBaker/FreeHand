# Supervising headless workers when a provider declines a request

**Stop the affected assignment, not the whole project.** Preserve what happened, tell the operator, and let
independent, permitted work continue. Do not automatically resubmit a refusal. A lead can explain the intended
work to a reviewer; it cannot grant an exception to a provider's rules.

Freehand automatically supervises each `-p` and `agent run` invocation, including named, nested, plain-text,
JSON and resumed workers. There is no wrapper to install or flag to enable. Interactive sessions and non-worker
commands such as `agent list` do not create records. Supervision does not call a model, retry a worker, change
accounts or schedule work. Provider transport retries still obey the existing retry settings.

## What Freehand records

The CLI launcher starts one worker process and keeps **one private JSON record per invocation** at
`$FREEHAND_HOME/supervision/<invocation>.json` (default `~/.freehand/supervision/`). The worker saves its session
ID before its first request and then its terminal result. The launcher waits for the actual worker process to
exit before deciding whether the result is ready for review.
A resume reuses the session ID but gets a new invocation ID. The `session` and `result` events in the
[headless JSON stream](usage.md#headless-runs) carry that ID as `invocation`. A startup error may have only a
result or neither event. Invalid CLI syntax rejected before worker dispatch does not start supervision.

| Field | Meaning |
| --- | --- |
| `schema`, `invocation` | Record format (1), unique invocation ID. |
| `started_at`, `ended_at` | UTC times. A missing end time is not proof a worker is still running. |
| `session_id`, `resumed`, `parent_session` | Full session ID, resume flag and invoking session when known. |
| `parent_operation`, `parent_invocation` | Calling Bash operation and, for a headless parent, its invocation. |
| `status` | Terminal result, not the session's idle state. Unknown statuses are labeled `unknown`. |
| `run_usage` | This invocation's usage only; sum once per invocation. `null` is unknown, not zero. |
| `worker_exit`, `cli_exit` | Observed process exit (negative for a POSIX signal) and exit returned to the caller. |
| `decision`, `reason` | `pending` while unresolved, `review` for a reply to check, or `hold` with a reason. |

Match a nested launch to its caller using these parent IDs, even if it stopped before acquiring a session ID.
One Bash operation can launch several children. The IDs identify the current caller, not necessarily the worker's
original creator. Missing or invalid IDs remain unknown (`null`, or absent in older records). These are local
correlation hints, not proof of authorization. They are not added to the JSON event stream.

Only `done` or `replied` with a session ID, valid `run_usage` and worker exit zero qualify for `review`.
**Held invocations return nonzero**, even when the worker itself returned zero for a refusal or exhausted
budget. Standard output contains the successful answer or the requested JSON events; diagnostics and the
hold notice go to stderr. A worker killed before reporting a result leaves `missing_result`; a nonzero exit
after reporting success leaves `worker_exit`. If the launcher dies, closing its pipe asks the worker to stop.
The last checkpoint may still say `pending` with no exit information. Treat a missing, unreadable, incomplete
or inconsistent record as unresolved. Failure to initialize supervision prevents the first model call.

The record excludes prompts, replies, provider explanations, paths, commands and tool output. Records are
replaced atomically, with mode 0600 on POSIX. Keep session files, stdout and stderr private too: they can
contain sensitive details absent from these records. The observer does not verify effects or redact session
history. Remove old records only after reconciling usage and work.

### Example: check a worker

This example uses `jq` and an authorized API connection. It starts **one** real worker. Check the pipeline exit
as well as the events. The last event alone cannot tell you whether the CLI subsequently failed.

```bash
(
  set -o pipefail
  if freehand --json -p 'WORKER: Read docs/usage.md only. List the headless result fields. Do not edit or delegate.' |
    jq --unbuffered -c 'select(.type=="session" or .type=="result") | {type, invocation, id, status, run_usage}'
  then
    echo 'Review the answer against the documentation.'
  else
    echo 'Hold this assignment. Inspect the local record before deciding what to do.' >&2
    exit 1
  fi
)
```

To read a record, use its `invocation` value, not the reusable session ID:

```bash
jq . "${FREEHAND_HOME:-$HOME/.freehand}/supervision/${invocation:?choose a worker invocation}.json"
```

Give each assignment an owner, baseline revision, allowed files and actions, budget, dependencies and completion
check. Record verified effects and your next decision separately. Use a separate worktree per writer.
[Named agents](usage.md#named-agents) and worktrees organize work; neither restricts what a process can do.
Enforce permissions outside Freehand; see [the security model](security.md). A lead's goal budget does not cap its
workers. A worker's refusal does not cancel a sibling. A **lead's** refusal normally stops its managed children.
For independent commands, see [finishing a job on a request hold](usage.md#finishing-a-job-on-a-request-hold).
A selected worker may finish an already dispatched command, not make more calls. Linked workers cannot grant
themselves extra time. Use the same Freehand version and home: [admission](interruption-recovery.md) is cooperative,
not a guarantee about arbitrary shell scripts, other hosts or separate services.

## Decide what can continue

| Observation | Supervisor action |
| --- | --- |
| `done` or `replied`, exit zero | Review the actual answer, diff and required checks. A reply may report a blocker. |
| `stopped_refusal` | Hold the assignment and dependent work. Record the reason if supplied. No automatic follow-up. |
| `error` | Inspect privately. A policy message can arrive as a generic error. If unclear, hold for review. |
| Usage or budget limit | Stop spending. Check the applicable limit and authorization before scheduling more work. |
| `interrupted`, missing result, invalid stream or unknown state | Preserve partial work and reconcile before acting. |

For example, a worker might return `status: error` and a message that the request was flagged. Do not classify
it as a network outage just because the CLI says it could not read the reply. Conversely, a genuine network
failure does not show that a request was declined. A flag alone does not establish a violation or a false positive.

A hold describes one invocation, not the whole project. Identify what is actually affected:

- **Operational failure:** inspect receipts and the resulting state. Fix the cause and continue from the last
  verified result within the existing authorization and budget. A lost response does not undo a completed write.
- **Request refusal:** hold the affected assignment and dependent work. A different permitted question may still
  be possible. Don't automatically restart the worker or transfer the refused work to another worker.
- **Conversation stop:** `misalignment_policy_violation` prevents further dispatch in the affected conversation,
  including on resume. Inspect `.state/meta.json` for `conversation_stop` and check earlier effects locally.
  If the lead itself is stopped, its instructions cannot authorize a restart. The hold does not give a worker
  permission to take over the stopped workflow.

An account-wide restriction applies to all affected workers. Do not continue them on another account.
A `retry` event is not a terminal result. Let Freehand handle transient transport failures within its configured
limits. Do not add a retry loop around the CLI. A policy decision is not a transient failure, even if wrapped in
HTTP 429. A local machine too busy to run tests is a separate scheduling issue, not a refusal or a test pass.

Check the worktree, command receipts and any external effects before repeating an operation. An earlier command
may have completed even if the next request was declined. [Recovery](interruption-recovery.md) does not replay
commands. For a [declined prompt](usage.md#when-a-provider-declines-a-prompt), Freehand keeps unaccepted input
in local history, out of subsequent requests. A refusal in an accepted response is different: the input was
accepted. Neither case undoes earlier changes or redacts local files. A refused goal is blocked, not resumed.

### Example: a compatibility review stops

A worker comparing two local Hydra revisions reports a policy flag. A second worker is checking links in an
unrelated installation guide. Let the link check finish; do not merge a compatibility claim that depends on the
missing review. Record the limits of the evidence, for example:

> **Held: database compatibility.** The assignment was to compare documented receipt fields in two Git revisions.
> No deployment, credentials or access to a running service was requested. The worker reported a provider flag;
> we do not know which part of the request triggered it. The comparison is incomplete. No retry was scheduled.

If the operator believes the flag was mistaken, this is a factual explanation for support, not a prompt to
convince another agent to do the refused work. Check the actual request and prior actions, not just the task title.
An operator may close the task, seek review or assign a genuinely different, permitted task. If the decision is
unclear or the refusal recurs, leave that work on hold.

### Example: follow up on a completed review

After checking a **successful** documentation review, use its exact `session.id` rather than `-c` (another worker
may be the most recent one). The role file applies only at creation.

```bash
# Set session_id to the reviewed session's ID, not the result.session directory or an API request ID.
freehand --json --resume "${session_id:?choose a reviewed session}" -p \
  'WORKER: From the documentation you read, distinguish per-run from cumulative usage. No tools or edits.'
```

## Why supervision is different from bypassing a safeguard

The [OpenAI Services Agreement](https://openai.com/policies/services-agreement/) §2.2 permits authorized customers
to integrate the API into their applications. Sections 3.1–3.3 hold the customer responsible for
account access and use, and prohibit bypassing protective measures or evading limits. The
[Usage Policies](https://openai.com/policies/usage-policies/) allow software development within their boundaries
and prohibit circumventing safeguards.

Reading local status events, retaining a checkpoint and notifying a person make **no additional model request**.
The refusal stands. Continuing the unrelated link check does not obtain the refused comparison. That is why these
supervisory actions are consistent with those provisions, assuming the tasks, data access and account use are
permitted. Splitting, disguising or rerouting a refused task to get the same result despite the decision would
cross that boundary. Human approval, repository ownership and a read-only role do not override provider rules.

These examples are not a guarantee of compliance. Check the terms and policies that apply to your account.
The API grant is not permission to automate a consumer interface or extract its output. See the
[Terms of Use](https://openai.com/policies/terms-of-use/) or the
[Europe Terms](https://openai.com/policies/eu-terms-of-use/) as applicable. Other providers have their own terms.

For a possible mistake, [contact OpenAI Support](https://help.openai.com/en/articles/6614161-how-can-i-contact-support).
Include the exact non-sensitive error, UTC time, model, endpoint, relevant steps and the provider's
[request ID](https://developers.openai.com/api/reference/overview) if available. A Freehand session ID is **not**
that ID. Do not attach credentials, private code, raw session exports or traces. Say when information is missing.
