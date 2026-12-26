# Supervising headless workers when a provider declines a request

**Stop the affected assignment, not the whole project.** Preserve what happened, tell the operator, and let
independent, permitted work continue. Do not automatically resubmit a refusal. A lead can explain the intended
work to a reviewer; it cannot grant an exception to a provider's rules.

This is an operator workflow for the Freehand fork, not a built-in scheduler. It uses the existing
[headless event stream](usage.md#headless-runs). A separate process can observe a worker even when the lead's
own request stops. A stopped lead cannot call tools to recover itself. A `pre_bash` hook sees commands, not
provider decisions.

## What to record

Give each assignment an owner, a baseline revision, allowed files and actions, a budget, dependencies and a
specific check for completion. Use a separate worktree per writer. [Named agents](usage.md#named-agents) and
worktrees organize work; neither restricts what a process can do. Enforce permissions outside Freehand; see
[the security model](security.md).

Keep one record per **invocation**, with the full `session.id`, start and end times, process exit, `result.status`,
verified effects and next decision. A resume reuses the session ID. Sum `run_usage` once per invocation, not the
cumulative `usage` from every result. A lead's goal budget does not cap its workers.

### Example: observe one worker

The [headless CLI](../src/freehand/ui.py) can exit **zero** with `stopped_refusal`. A startup failure can also
produce an `error` result without a session. Check both the stream and the exit. This Bash example needs `jq`
and a configured, authorized API connection. Run it in a private terminal from the Freehand checkout. The
wrapper starts one real worker and adds no retries. It saves only selected metadata, not tool arguments,
model text or summaries. Protect Freehand's own session files: they may contain all of these.

```bash
observe() (
  umask 077
  run=$(mktemp -d) || exit 1
  printf 'Private run record: %s\n' "$run"
  set +e  # Capture both process exits, including a failed launch or a broken pipe.
  freehand --json "$@" | jq --unbuffered -c '
    if .type == "session" then {type, schema, id, resumed}
    elif .type == "result" then {type, status, run_usage}
    else empty end' > "$run/events.jsonl"
  codes=("${PIPESTATUS[@]}")
  printf 'freehand=%s jq=%s\n' "${codes[@]}" > "$run/exit" || exit 1
  cat "$run/events.jsonl"
  (( codes[0] == 0 && codes[1] == 0 )) || exit 1
  jq -es 'length == 2 and .[0].type == "session" and .[0].schema == 1 and
          (.[0].id | type == "string" and length > 0) and .[1].type == "result" and
          (.[1].status == "done" or .[1].status == "replied")' "$run/events.jsonl" >/dev/null
)

(
  if observe -p 'WORKER: Read docs/usage.md only. List the headless result fields. Do not edit or delegate.'; then
    echo 'Review the answer against the documentation.'
  else
    echo 'Hold this assignment. Inspect the local record before deciding what to do.' >&2
    exit 1
  fi
)
```

Use a different record for every worker. The event file gets the ID as soon as the session starts. A monitor can
notify the operator on the final result or unexpected process exit. Keep stderr private too. Inspect the answer or
error in local session history when available. Do not treat text from a worker or provider as a shell command.

## Decide what can continue

| Observation | Supervisor action |
| --- | --- |
| `done` or `replied`, exit zero | Review the actual answer, diff and required checks. A reply may report a blocker. |
| `stopped_refusal` | Hold the assignment and dependent work. Record the reason if supplied. No automatic follow-up. |
| `error` | Inspect privately. A policy message can arrive as a generic error. If unclear, hold for review. |
| Usage or budget limit | Stop spending. Check the applicable limit and authorization before scheduling more work. |
| `interrupted`, missing result, invalid stream or unknown state | Preserve partial work and reconcile before acting. |

For example, a worker might return `status: error` and a message that the request was flagged. Do not classify
it as a network outage just because the wrapper says it could not read the reply. Conversely, a genuine network
failure does not show that a request was declined. A flag alone does not establish a violation or a false positive.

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
may be the most recent one). The role file applies only at creation. With `observe` defined above:

```bash
# Set session_id to the reviewed session's ID, not the result.session directory or an API request ID.
observe --resume "${session_id:?choose a reviewed session}" -p \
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
