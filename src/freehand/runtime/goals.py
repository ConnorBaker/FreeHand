"""An opt-in, persistent objective. Only the person starts or resumes work; the worker audits its own result."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from . import workers
except ImportError:  # standalone runtime
    import workers  # noqa: E402

HELP = ("/goal <objective> starts work. /goal shows status, time and tokens. /goal edit revises the objective. "
        "Use /goal --derive <request> or Create a goal: <request> for agent-defined checks. "
        "/goal pause or Esc stops; /goal resume continues; /goal clear forgets the goal. "
        "No fixed cap. Optional: /goal --tokens 50000 --steps 300 <objective> or /goal resume --steps unlimited. "
        "Tokens are cumulative; steps are per run. Existing cost and usage limits apply.")
USAGE = ("Use /goal [--derive] [--tokens N] [--steps N] <objective> or /goal resume [--tokens N] [--steps N]. "
         "N: positive integer or unlimited.")
RESUMABLE = {"active", "checking", "paused", "blocked", "budget_limited", "usage_limited"}
CREATE = {
    "type": "function", "name": "create_goal",
    "description": ("Define the verifiable objective once, after investigating the user's explicit request. "
                    "Call alone. Keep all original constraints. This adds acceptance criteria; it cannot change "
                    "permissions, budgets or scope. Proceed to implement and verify the result."),
    "parameters": {"type": "object", "properties": {
        "objective": {"type": "string", "description": "Concrete objective and checks for every requested outcome."}},
        "required": ["objective"], "additionalProperties": False},
}
TOOLS = [
    {"type": "function", "name": "get_goal",
     "description": "Read the goal, time, lead budget and direct worker usage. Worker tokens are separate.",
     "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"type": "function", "name": "update_goal",
     "description": ("End this goal only after auditing the full objective. Use complete only with current evidence "
                     "for all requirements, blocked only after the same impasse on three consecutive goal turns, "
                     "or paused only at the user's request. Call alone after tools finish. Never change budgets."),
     "parameters": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["complete", "blocked", "paused"]},
         "reason": {"type": "string", "description": "Brief verification evidence or the specific blocker."}},
         "required": ["status"], "additionalProperties": False}},
]
TOOL_NAMES = tuple(tool["name"] for tool in (*TOOLS, CREATE))


def argument(text: str) -> str | None:
    """Only parse a directly typed command, before any user command or context expansion."""
    if text.lower().startswith("create a goal:") and text[len("create a goal:"):].strip():
        # Keep the prefix so text in a natural-language request cannot be parsed as budget options.
        return "--derive " + text
    if text.startswith("/goal") and (len(text) == 5 or text[5].isspace()):
        return text[5:].strip()
    return None


def prepare(arg: str, saved: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Validate before sending and again under the session lock. Never split or unquote the objective itself."""
    resume = arg == "resume" or bool(re.match(r"resume\s+--", arg))
    rest = arg[6:].lstrip() if resume else arg
    options: dict[str, int | None] = {}
    derive = False
    while rest.startswith("--"):
        if rest.split(None, 1)[0] == "--derive":
            if derive or resume:
                raise ValueError(USAGE)
            derive = True
            rest = rest[len("--derive"):].lstrip()
            continue
        match = re.match(r"--(tokens|steps)(?:=|\s+)(unlimited|[1-9][0-9]{0,14})(?:\s+|$)", rest)
        if not match:
            raise ValueError(USAGE)
        key = "token_budget" if match[1] == "tokens" else "step_budget"
        if key in options:
            raise ValueError(USAGE)
        options[key] = None if match[2] == "unlimited" else int(match[2])
        rest = rest[match.end():]
    if (resume and rest) or (derive and rest == "resume"):
        raise ValueError(USAGE)
    if resume or rest == "resume":
        if saved.get("status") not in RESUMABLE:
            raise ValueError("No unfinished goal to resume. Use /goal <objective>.")
        state = dict(saved)
        resume = True
    else:
        if not rest or rest in ("help", "pause", "clear", "edit", "status"):
            raise ValueError(USAGE)
        if saved.get("status") in RESUMABLE:
            raise ValueError("There is an unfinished goal. Use /goal resume, /goal edit, or /goal clear first.")
        state = {"objective": rest, "steps": 0}
        if derive:
            state["deriving"] = True
    state.update(options)
    budget = state.get("token_budget")
    if budget and budget <= state.get("tokens_used", 0):
        raise ValueError(f"Already used {state['tokens_used']:,} tokens. Set a higher total with "
                         "/goal resume --tokens N or use /goal resume --tokens unlimited.")
    return state, resume


def recovery_scope(state: dict[str, Any]) -> str | None:
    return state.get("worker_scope") or state.get("recovery_scope")


def read(path: Path, usage: dict[str, Any]) -> dict[str, Any]:
    """Read a valid saved goal, including newer journaled totals only for the same run scope."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if (not isinstance(state, dict) or not isinstance(state.get("objective"), str)
            or not isinstance(state.get("criteria", ""), str) or type(state.get("deriving", False)) is not bool
            or (state.get("deriving") and "criteria" in state)
            or not isinstance(state.get("status"), str) or type(state.get("steps")) is not int
            or any(k in state and (not isinstance(state[k], str) or not re.fullmatch("[0-9a-f]{32}", state[k]))
                   for k in ("worker_scope", "recovery_scope"))
            or any(type(state.get(k, 0)) is not int or state.get(k, 0) < 0
                   for k in ("tokens_used", "time_used_seconds", "run_steps"))
            or any(state.get(k) is not None and (type(state[k]) is not int or state[k] < 1)
                   for k in ("step_budget", "token_budget"))):
        return {}
    scope = recovery_scope(usage)
    if (scope and scope == recovery_scope(state)
            and usage["steps"] >= state["steps"] and usage["tokens_used"] >= state.get("tokens_used", 0)):
        state.update(usage)
    return state


def usage(state: dict[str, Any]) -> str:
    tokens, budget = state.get("tokens_used", 0), state.get("token_budget")
    spent = f"{tokens:,}/{budget:,}" if budget else f"{tokens:,}"
    minutes, seconds = divmod(state.get("time_used_seconds", 0), 60)
    return f"{spent} tokens · {minutes}m {seconds:02d}s"


def objective(state: dict[str, Any]) -> str:
    # A model refinement is additive, never a replacement for what the person authorized.
    if state.get("deriving"):
        return state["objective"] + "\nAwaiting agent-defined acceptance criteria."
    checks = state.get("criteria")
    return state["objective"] + (f"\nAdditional acceptance criteria: {checks}" if checks else "")


def describe(state: dict[str, Any]) -> str:
    if not state:
        return "No goal set. " + HELP
    steps = f"{state['steps']} step" + ("" if state["steps"] == 1 else "s")
    if state.get("step_budget"):
        steps += f" ({state.get('run_steps', 0)}/{state['step_budget']} this run)"
    status = state["status"].replace("_", " ")
    return (f"Goal {status} · {usage(state)} · {steps}\n{objective(state)}"
            + (f"\n{state['reason']}" if state.get("reason") else ""))


class Run:
    """A single user-authorized run. Counters persist; idle time and unrelated turns never count."""

    def __init__(self, agent: Any, arg: str) -> None:
        self.agent = agent
        self.state, self.resumed = prepare(arg, agent.read_goal())
        if not self.resumed:
            self.state["worker_scope"] = uuid.uuid4().hex
        # Legacy goals keep session-wide worker totals. A separate ID scopes only future recovery.
        if not recovery_scope(self.state):
            self.state["recovery_scope"] = uuid.uuid4().hex
        self.scope = recovery_scope(self.state)
        self.state.update(status="active", reason="")
        self.start = agent.meta["turn"]
        self.started = time.monotonic()
        self.prior_steps = self.state["steps"]
        self.prior_time = self.state.get("time_used_seconds", 0)
        self.prior_tokens = self.state.get("tokens_used", 0)
        self.initial_tokens = workers.tokens(agent.meta)
        self.goal_turn = 1
        self.pending = False
        self.outcome: tuple[str, str] | None = None
        self.repeated = 0
        self.last = b""

    def tokens_used(self) -> int:
        return self.prior_tokens + max(0, workers.tokens(self.agent.meta) - self.initial_tokens)

    def snapshot(self) -> dict[str, Any]:
        steps = self.agent.meta["turn"] - self.start
        elapsed = self.prior_time + int(time.monotonic() - self.started)
        return dict(self.state, steps=self.prior_steps + steps, run_steps=steps, tokens_used=self.tokens_used(),
                    time_used_seconds=elapsed)

    def meter(self) -> str:
        current = self.snapshot()
        steps, tokens = current.get("step_budget"), current.get("token_budget")
        calls = f"{current['run_steps']:,}" + (f"/{steps:,}" if steps else "")
        used = f"{current['tokens_used']:,}" + (f"/{tokens:,}" if tokens else "")
        return f"[harness] Goal: {calls} steps this run; {used} lead tokens used. get_goal refreshes the objective."

    def token_limit(self) -> tuple[str, str] | None:
        token_limit = self.state.get("token_budget")
        if token_limit and self.tokens_used() >= token_limit:
            return "stopped_goal_budget", "Token budget reached"
        return None

    def limit(self) -> tuple[str, str] | None:
        if stop := self.token_limit():
            return stop
        steps = self.state.get("step_budget")
        if steps and self.agent.meta["turn"] - self.start >= steps:
            return "stopped_goal_limit", f"Step budget reached ({steps})"
        return None

    def record(self, status: str, reason: str, note: str, *, receipt: bool = False) -> None:
        self.state.update(status=status, reason=reason)
        self.agent.save_goal(self.snapshot())
        self.agent.journal("goal", status=status, note=note)
        # Stopped turns already have a terminal/web receipt. The journal still needs the note for replay.
        if not receipt:
            self.agent.observe("goal", status=status, note=note)

    def begin(self) -> None:
        note = "Goal resumed" if self.resumed else "Goal started"
        if self.state.get("token_budget"):
            note += f" · {self.state['token_budget']:,} token budget"
        if self.state.get("step_budget"):
            note += f" · {self.state['step_budget']} steps this run"
        self.record("active", "", note)

    def finish(self, status: str, summary: str) -> tuple[str, str]:
        if self.outcome:
            result, reason = self.outcome
            if result == "complete":
                note = "Goal complete · " + usage(self.snapshot())
                if reason and (not summary or status != "replied"):
                    note += f" · {reason}"
                self.record(result, reason, note)
                return status, summary or reason
            status, summary = "stopped_goal_" + result, reason or summary
        result = {"stopped_goal_budget": "budget_limited", "stopped_usage_limit": "usage_limited",
                  "stopped_goal_blocked": "blocked", "stopped_refusal": "blocked"}.get(status, "paused")
        if result == "budget_limited":
            note = f"Goal token budget reached · {usage(self.snapshot())} · /goal resume --tokens <higher total>"
        else:
            note = "Goal " + result.replace("_", " ") + (f": {summary}" if summary else "")
            if status not in ("stopped_refusal", "error", "context_full"):
                note += " · /goal resume to continue"
        self.record(result, summary, note, receipt=True)
        return status, note

    def instruction(self) -> str:
        state = self.snapshot()
        budget = state.get("token_budget")
        left = f" {max(0, budget - state['tokens_used']):,} goal tokens remaining." if budget else ""
        if state.get("deriving"):
            left += (" The user authorizes create_goal. Investigate first, then call it alone with a concrete, "
                     "verifiable objective before implementation. Preserve all scope, constraints and budgets.")
        return (f"Active goal (goal turn {self.goal_turn}).{left} While get_goal and update_goal are available, "
                "work toward the full user objective below. A reply alone leaves the goal active. Inspect current "
                "evidence against every requirement; call update_goal with status complete only when all are verified. "
                "Otherwise do useful work. If only managed jobs remain, reply without tools to wait for results. "
                "Don't poll or restart a live job. A plan alone is not progress. Recheck blockers "
                "and try safe alternatives, respecting refusals and permissions. Mark blocked only for the same real "
                "impasse on three consecutive goal turns in this run. Use paused only if the user requests it. "
                "After a successful update give a concise final answer.\nUser objective: " + objective(state))

    def tool_block(self, name: str | None) -> str | None:
        # Check each call: a cache refresh during the preceding command can consume the remaining budget.
        if self.outcome:
            return "The goal has ended. No further commands were run."
        if name != "update_goal" and self.token_limit():
            return "Token budget reached. No further commands were run."
        return None

    def tool(self, name: str, args: dict[str, Any], *, alone: bool) -> str:
        state = self.snapshot()
        state.pop("recovery_scope", None)
        if name == "get_goal":
            state["worker_usage"] = workers.usage(self.agent.h, self.agent.meta, state)
            if state.get("token_budget"):
                state["remaining_tokens"] = max(0, state["token_budget"] - state["tokens_used"])
            state.pop("worker_scope", None)
            return json.dumps(state, ensure_ascii=False)
        if name == "create_goal":
            if not state.get("deriving"):
                return "No authorization to create or replace a goal. Continue with the existing objective."
            if not alone:
                return "Call create_goal alone after inspecting the other results."
            checks = args.get("objective")
            if (set(args) != {"objective"} or not isinstance(checks, str) or not checks.strip()
                    or len(checks) > 8000):
                return "Provide only a nonempty objective of at most 8000 characters. Budgets cannot be changed."
            self.state.pop("deriving")
            self.state["criteria"] = checks.strip()
            self.reset_audit()
            self.record("active", "", "Goal criteria added · /goal to inspect")
            current = self.snapshot()
            current.pop("worker_scope", None)
            current.pop("recovery_scope", None)
            return json.dumps(current, ensure_ascii=False)
        if not alone:
            return "Call update_goal alone after inspecting the other results. The goal is still active."
        status = args.get("status")
        if status not in ("complete", "blocked", "paused") or set(args) - {"status", "reason"}:
            return "Only complete, blocked or a user-requested pause (paused) is allowed. Do not change the goal."
        reason = args.get("reason", "")
        if not isinstance(reason, str):
            return "Use a short text reason."
        if status == "complete" and state.get("deriving"):
            return "First call create_goal with the verifiable objective, then complete and verify the work."
        if status == "complete" and state.get("criteria") and not reason.strip():
            return "Provide verification evidence for the original request and the additional criteria."
        if self.token_limit() and status != "complete":
            return "Token budget reached. Do not start more work."
        if status == "blocked" and self.goal_turn < 3:
            self.pending = True
            return "The goal is still active. Recheck the blocker next turn without repeating unsafe actions."
        self.outcome = status, " ".join(reason.split())[:1000]
        # A lost connection during the optional final report must not undo an accepted update.
        self.state.update(status=status, reason=self.outcome[1])
        self.agent.save_goal(self.snapshot())
        state.pop("worker_scope", None)
        return json.dumps({**state, "status": status, "reason": self.outcome[1],
                           "next": "Report the result to the user. No further work or tool calls."}, ensure_ascii=False)

    def continue_work(self) -> None:
        self.goal_turn += 1
        self.pending = False
        self.record("active", "", f"Continuing goal · turn {self.goal_turn}")
        self.agent.items.append(self.agent.provider.user([{"type": "input_text", "text": self.instruction()}]))
        self.agent.save_transcript()

    def reset_audit(self) -> None:
        self.pending = False
        self.goal_turn = 1
        self.repeated = 0
        self.last = b""

    def stalled(self, reply: str, results: list[tuple[str, str]]) -> bool:
        """Catch unchanged failures and repeated non-actions. Successful polls of live work may look identical."""
        if results:
            if any(re.search(r"\[exit 0, [\d.]+s\]$", out) for _, out in results):
                self.repeated = 0
                return False
            evidence = [(cmd, re.sub(r", [\d.]+s\]$", "]", out)) for cmd, out in results]
            key = json.dumps(evidence)
        else:
            key = " ".join(reply.casefold().split())
        digest = hashlib.sha256(key.encode()).digest()
        self.repeated = self.repeated + 1 if digest == self.last else 1
        self.last = digest
        return self.repeated >= 3
