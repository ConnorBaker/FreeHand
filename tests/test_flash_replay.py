"""The Flash workaround changes subsequent model input, never the tools, transcript or bill."""
from __future__ import annotations

import copy
import json

import pytest

from fake_providers import FakeChat
from fakes import make_session, meta, transcript
from freehand.runtime import agent as runtime, calltrace, compaction, flash, providers
from freehand.runtime.transcript import validate
from test_mistral import BASE, FLASH, NANO, route_to, thinking
from test_provider_conformance import _dummy_agent


def batch(turn, *results, text="Checking the reports."):
    calls, outputs = [], []
    for n, result in enumerate(results or ("same\n[exit 0]",)):
        key = f"c{turn:06d}{n:02d}"
        fn = {"name": "bash", "arguments": json.dumps({"command": f"cat report-{n}", "background": False})}
        calls.append({"type": "function", "id": key, "function": fn})
        outputs.append(providers.Chat().tool_result(key, result))
    chunks = [{**thinking(f"turn {turn}"), "signature": str(turn)}, {"type": "text", "text": text}]
    return [{"role": "assistant", "content": chunks, "tool_calls": calls}, *outputs]


def counted(receipt, n):
    return {**receipt, "content": receipt["content"] + f"\n[harness] {n} matching executions, including this one."}


def test_long_nonconsecutive_loop_keeps_latest_complete_batch_and_unrelated_work():
    other = batch(20, text="Running another check.")
    other[0]["tool_calls"][0]["function"]["arguments"] = '{"command":"ls"}'
    batches = [batch(i, *(f"result {k}\n[exit 0, {i}.1s]" for k in range(4))) for i in range(17)]
    history = sum(batches[:8], []) + other + sum(batches[8:], [])
    original = copy.deepcopy(history)
    plan = flash.project(history)
    latest = batches[-1]
    assert plan == flash.Replay(other + [latest[0]] + [counted(r, 17) for r in latest[1:]], 16, 0)
    assert flash.project(plan.items).items == plan.items
    assert history == original
    validate(plan.items, providers.CHAT)


def test_only_redundant_calls_are_removed_and_ordered_evidence_survives():
    clipped = "prefix …[30 chars truncated; full output: /tmp/result]… suffix\n[exit 0]"
    old = batch(1, "same\n[exit 0, 2.0s]", "before\n[exit 0]", clipped, "[exit 1]", "[exit 0, 1.2s]\n[exit 0]")
    new = batch(2, "same\n[exit 0, 4.1s]", "after\n[exit 0]", clipped, "[exit 0]", "[exit 0, 3.4s]\n[exit 0]")
    plan = flash.project(old + new)
    assert (plan.collapsed, plan.retained) == (0, 1)
    assert plan.items[0] == {"role": "assistant", "content": "", "tool_calls": old[0]["tool_calls"][1:]}
    assert plan.items[1:] == old[2:] + [new[0], counted(new[1], 2)] + new[2:]
    validate(plan.items, providers.CHAT)
    assert flash.project(plan.items).items == plan.items


@pytest.mark.parametrize("middle", ["Checking the reports.", "Verifying.", ""])
def test_polling_state_can_return_to_a_previous_value(middle):
    history = batch(1) + batch(2, "different\n[exit 0]", text=middle) + batch(3)
    plan = flash.project(history)
    assert plan.items[1::2] == history[1::2]
    assert plan.items[-2:] == history[-2:]
    assert plan.items[0]["content"] == ""
    if middle != "Checking the reports.":
        assert plan.items[2] == history[2]
    validate(plan.items, providers.CHAT)


@pytest.mark.parametrize("boundary", [
    [{"role": "user", "content": "again"}], [{"role": "assistant", "content": "done"}],
    [{"role": "system", "content": "note"}], batch(9, "[killed after 2s timeout]"),
    batch(9, "[exit 0, 0.2s]\n[descendant cleanup unverified]"), batch(9, "[exit 0; recorded output unavailable]"),
    batch(9, "[background started: job ID t009_c1, shell PID 1]"), batch(9)[:1],
])
def test_never_match_across_an_interruption_or_delivery(boundary):
    items = batch(1) + boundary + batch(2)
    assert flash.project(items).items is items


@pytest.mark.parametrize("case", ["no text", "different text", "arguments", "goal", "background", "wrong id",
                                  "missing result", "reordered", "invalid arguments", "final reply"])
def test_do_not_infer_a_repeat_from_text_or_commands_alone(case):
    first, last = batch(1, "[exit 0]", "[exit 0]"), batch(2, "[exit 0]", "[exit 0]")
    if case == "no text":
        first[0]["content"] = last[0]["content"] = ""
    elif case == "different text":
        last[0]["content"] = "Checking another time."
    elif case == "arguments":
        last[0]["tool_calls"][1]["function"]["arguments"] = '{"command":"true"}'
    elif case == "wrong id":
        last[1]["tool_call_id"] = "not the call"
    elif case == "missing result":
        last.pop()
    elif case == "reordered":
        last[1], last[2] = last[2], last[1]
    else:
        for group in (first, last):
            fn = group[0]["tool_calls"][1]["function"]
            if case == "background":
                fn["arguments"] = '{"command":"true", "background":true}'
            elif case == "invalid arguments":
                fn["arguments"] = "{"
            elif case == "goal":
                fn["name"] = "get_goal"
            else:
                del group[0]["tool_calls"], group[1:]
    items = first + last
    assert flash.project(items).items is items


@pytest.mark.parametrize("model,extra,expected", [
    (FLASH[0], {}, 1), (FLASH[1], {}, 1), ("mistralai/" + FLASH[0], {}, 1),
    (NANO[0], {}, 2), ("mistral-5-flash-other", {}, 2), ("other", {}, 2),
    (FLASH[0], {"model": NANO[1]}, 2), (NANO[0], {"model": FLASH[0]}, 1),
])
def test_only_the_effective_flash_model_changes_replay(model, extra, expected):
    a = _dummy_agent(model, BASE, batch(1) + batch(2))
    a.cfg.update(request_extra=extra, send_reasoning=False)
    messages = providers.Chat().body(a)["messages"]
    assert len([m for m in messages if m["role"] == "tool"]) == expected
    assert "thinking" not in str(messages) and "thinking" in str(a.items)
    a.cfg["request_extra"] = {"messages": a.items}
    assert providers.Chat().body(a)["messages"] == a.items


@pytest.mark.parametrize("stream", [True, False])
def test_repeated_commands_run_and_are_billed_but_do_not_accumulate_on_the_wire(tmp_path, monkeypatch, stream):
    def step(i):
        return {"content": [thinking(str(i)), {"type": "text", "text": "Writing marker."}],
                "tool_calls": [("bash", {"command": "printf x >> markers; printf ok"})]}

    steps = [step(i) for i in range(3)] + [{"content": "Done"}, {"content": "Reopened"}]
    if stream:
        steps.insert(2, ("error", 400, {"error": {"message": "unsupported stream_options"}}))
    srv = FakeChat(steps if stream else [("json", step) for step in steps],
                   usage={"prompt_tokens": 10000, "completion_tokens": 500})
    route_to(monkeypatch, srv)
    try:
        h = make_session(tmp_path, BASE, model=FLASH[0], provider=providers.CHAT, stream=stream,
                         pricing_per_token=None, reasoning_effort="max", context_window=1_048_576)
        a = runtime.Agent(h)
        a.start()
        assert a.submit("go") == ("replied", "Done")
        saved = transcript(h)
        b = runtime.Agent(h)
        assert b.start() and b.items == saved
        assert b.submit("continue") == ("replied", "Reopened")
    finally:
        srv.close()
    assert (tmp_path / "work/markers").read_text() == "xxx"
    assert len([m for m in saved if m.get("tool_calls")]) == len([m for m in saved if m["role"] == "tool"]) == 3
    events = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
    assert sum(e["kind"] == "tool_result" for e in events) == 3
    assert meta(h)["model_calls"] == 5 and meta(h)["cost_usd"] == 0.012
    if stream:
        assert srv.requests[2]["messages"] == srv.requests[3]["messages"]
    trace = calltrace.Reader(a.trace.dir)
    assert all(trace.check(n) for n in trace.requests)
    assert [(n["collapsed"], n["retained"]) for n in trace.notes if n["kind"] == "flash_replay"] == (
        [(1, 0)] * (2 if stream else 1) + [(2, 0), (2, 0)])
    for req in srv.requests[1:]:
        validate(req["messages"], providers.CHAT)
        assert req["reasoning_effort"] == "max"
        assert len([m for m in req["messages"] if m["role"] == "tool"]) == 1
    latest, = [m for m in srv.requests[-1]["messages"] if m.get("tool_calls")]
    assert latest["content"][0] == thinking("2")
    assert "3 matching executions, including this one" in str(srv.requests[-1]["messages"])
    assert "matching executions" not in str(transcript(h))


def test_compaction_tracks_projected_input_and_archives_the_native_history(tmp_path, monkeypatch):
    h = make_session(tmp_path, BASE, provider=providers.CHAT, model=FLASH[0], context_window=500000,
                     compaction={"enabled": True, "keep_recent_tokens": 1, "threshold_tokens": 400000})
    a = runtime.Agent(h)
    a.start()
    initial = [{"role": "user", "content": "inspect"}]
    a.items = initial + batch(1) + batch(2)
    a.meta["compaction_usage"] = {**compaction.usage_checkpoint(a), "tokens": 9000}
    assert a.meta["compaction_usage"]["count"] == len(initial + batch(2))
    other = batch(3, text="separate work")
    other[0]["tool_calls"][0]["function"]["arguments"] = '{"command":"pwd"}'
    a.items += other
    assert compaction.context_tokens(a) == 9000 + compaction.estimate(other)
    a.items += batch(4) + [{"role": "user", "content": "next"}]
    expected = initial + other + [a.items[-3], counted(a.items[-2], 3), a.items[-1]]
    assert compaction.context_tokens(a) == (compaction.estimate(a.prompt) + compaction.estimate(a.tools)
                                            + compaction.estimate(expected))
    a.save_state()
    original = copy.deepcopy(a.items)
    assert not a.compact_context()
    seen = []

    def reply():
        seen.append(a._summary_request.items[0]["content"])
        return {"status": "completed", "output": {"role": "assistant", "content": "checkpoint"},
                "usage": {"input_tokens": 500, "output_tokens": 10}}

    monkeypatch.setattr(a, "call_model", reply)
    assert a.compact_context(force=True)
    assert len(seen) == 1 and seen[0].count("Checking the reports.") == 1 and "separate work" in seen[0]
    assert "3 matching executions" in seen[0]
    archive, = a.out_dir.glob("compaction-*.json")
    assert json.loads(archive.read_text())["items"] == original
    assert a.items[-1] == original[-1]


@pytest.mark.parametrize("forced", [True, False])
def test_compaction_must_shorten_the_request_even_when_the_cut_splits_a_repeat(tmp_path, monkeypatch, forced):
    h = make_session(tmp_path, BASE, provider=providers.CHAT, model=FLASH[0], context_window=500000,
                     compaction={"enabled": True, "keep_recent_tokens": 1, "threshold_tokens": 100})
    a = runtime.Agent(h)
    a.start()
    output = "z" * 6000 + "\n[exit 0]"
    original = [{"role": "user", "content": "inspect"}] + batch(1, output) + batch(2, output)
    a.items = copy.deepcopy(original)
    a.save_state()
    response = {"role": "assistant", "content": "summary" * 100}
    monkeypatch.setattr(a, "call_model", lambda: {"status": "completed", "output": response,
                                                "usage": {"input_tokens": 2000, "output_tokens": 200}})
    assert not a.compact_context(force=forced)
    assert a.items == transcript(h) == original
    assert not list(a.out_dir.glob("compaction-*.json"))


def test_counts_follow_each_command_and_never_cross_an_output_change_or_user_turn():
    one = batch(1, "[exit 0]", "waiting\n[exit 0]")
    two = batch(2, "[exit 0]", "waiting\n[exit 0]")
    three = batch(3, "[exit 0]", "ready\n[exit 0]")
    four = batch(4, "[exit 0]", "ready\n[exit 0]")
    user = {"role": "user", "content": "repeat"}
    five = batch(5, "[exit 0]", "ready\n[exit 0]")
    plan = flash.project(one + two + three + four + [user] + five)
    assert (plan.collapsed, plan.retained) == (2, 1)
    assert plan.items[0]["tool_calls"] == two[0]["tool_calls"][1:]
    assert plan.items[1:] == [counted(two[2], 2), four[0], counted(four[1], 4), counted(four[2], 2), user, *five]
    validate(plan.items, providers.CHAT)
    assert flash.project(plan.items).items == plan.items


def long_thought(seed=0):
    # Distinct stretches let us change the beginning and end without changing the material in between.
    return "".join(f"{seed}:{index:05d} " for index in range(2048))


def with_thought(group, thought):
    group[0]["content"][0] = thinking(thought)
    return group


@pytest.mark.parametrize("alternating, turns", [(False, 9), (True, 6)])
def test_flash_stops_feeding_back_copied_reasoning_even_if_wording_alternates(alternating, turns):
    groups = []
    for i in range(turns):
        text = "Reading the checks." if alternating and i % 2 else "Reviewing the checks."
        group = batch(i, "unchanged\n[exit 0]", f"state {i}\n[exit 0]", text=text)
        groups.append(with_thought(group, f"attempt {i}: " + long_thought() + str(i)))
    user = {"role": "user", "content": "Check this."}
    history = [user] + sum(groups, [])
    saved = copy.deepcopy(history)
    plan = flash.project(history)
    assert not any("thinking" in str(m.get("content")) for m in plan.items)
    assert plan.withheld == (2 if alternating else 1)
    assert plan.retained == turns - plan.withheld
    assert [m["content"][0] for m in plan.items if m["role"] == "assistant" and m["content"]] == [
        g[0]["content"][1] for g in groups[-plan.withheld:]]
    assert [m for m in plan.items if m.get("role") == "tool" and m["content"].startswith("state")] == [
        g[2] for g in groups]
    assert plan.items[-2] == (groups[-1][1] if alternating else counted(groups[-1][1], turns))
    assert plan.items[-3]["tool_calls"] == groups[-1][0]["tool_calls"]
    assert history == saved
    assert flash.project(plan.items).items == plan.items
    validate(plan.items, providers.CHAT)


def test_copied_reasoning_with_alternate_prose_only_changes_thinking_and_stays_out_after_progress():
    first = with_thought(batch(1), long_thought())
    second = batch(2, text="Different wording.")
    second[0]["content"] = [thinking(long_thought()[:2031]), {"type": "text", "text": "Different "},
                            thinking(long_thought()[2031:]), {"type": "text", "text": "wording."}]
    third = with_thought(batch(3, text="New evidence."), long_thought(1))
    a = _dummy_agent(FLASH[0], BASE, first + second + third, effort="max")
    a.request_note = "[harness] status"
    body, plan = providers.Chat()._request(a)
    assert body["reasoning_effort"] == "max"
    expected = copy.deepcopy(first + second)
    providers.Chat().strip_reasoning(expected)
    assert plan.items == expected + third
    assert (plan.collapsed, plan.retained, plan.withheld) == (0, 0, 2)
    assert body["messages"][1:-2] == plan.items
    assert body["messages"][-1]["content"] == a.request_note
    assert "thinking" in str(first) and "thinking" in str(second)
    a.cfg["model"] = NANO[0]
    assert providers.Chat().body(a)["messages"][1:-2] == first + second + third


@pytest.mark.parametrize("case", ["short", "different thinking", "different command", "order", "user", "delivery",
                                  "other work", "missing result", "background", "malformed", "no thinking"])
def test_echo_rule_requires_long_copied_thinking_and_consecutive_complete_matching_calls(case):
    a = with_thought(batch(1, "[exit 0]", "[exit 0]"), long_thought())
    b = with_thought(batch(2, "[exit 0]", "[exit 0]", text="A different lead-in."), long_thought())
    middle = []
    if case == "short":
        with_thought(a, long_thought()[:1023])
        with_thought(b, long_thought()[:1023])
    elif case == "different thinking":
        with_thought(b, long_thought(1))
    elif case == "different command":
        b[0]["tool_calls"][1]["function"]["arguments"] = '{"command":"true"}'
    elif case == "order":
        b[0]["tool_calls"].reverse()
        b[1:] = reversed(b[1:])
    elif case == "user":
        middle = [{"role": "user", "content": "again"}]
    elif case == "delivery":
        middle = [{"role": "user", "content": "[harness] job completed"}]
    elif case == "other work":
        middle = batch(9, text="Other work.")
    elif case == "missing result":
        b.pop()
    elif case == "background":
        for group in (a, b):
            group[0]["tool_calls"][0]["function"]["arguments"] = '{"command":"ls", "background":true}'
    elif case == "malformed":
        b[0]["content"][0]["thinking"] = [None, {"type": "text", "text": 123}]
    else:
        del b[0]["content"][0]
    history = a + middle + b
    assert flash.project(history).items is history


def test_matching_text_and_calls_do_not_strip_fresh_reasoning():
    first = with_thought(batch(1), long_thought())
    latest = with_thought(batch(2), long_thought(1))
    plan = flash.project(first + latest)
    assert plan.items == [latest[0], counted(latest[1], 2)]
    assert plan.withheld == 0


def test_one_shared_fragment_cannot_stand_in_for_an_entire_trace():
    first = with_thought(batch(1), "x" * 128 + "a" * 896)
    latest = with_thought(batch(2, text="Different."), "x" * 768 + "b" * 256)
    items = first + latest
    assert flash.project(items).items is items


def test_signed_reasoning_with_nested_references_is_compared_without_mutating_the_source():
    groups = [with_thought(batch(i), long_thought()) for i in range(2)]
    for i, group in enumerate(groups):
        block = group[0]["content"][0]
        block["signature"] = str(i)
        block["thinking"].append({"type": "tool_reference", "name": "file"})
    original = copy.deepcopy(groups)
    plan = flash.project(groups[0] + groups[1])
    assert plan.withheld == 1 and plan.items[0]["content"] == groups[1][0]["content"][1:]
    assert original == groups


@pytest.mark.parametrize("model", [FLASH[0], NANO[0]])
def test_compacting_between_two_copied_traces_does_not_reintroduce_thinking(tmp_path, monkeypatch, model):
    h = make_session(tmp_path, BASE, provider=providers.CHAT, model=model, context_window=500000,
                     compaction={"enabled": True, "keep_recent_tokens": 1, "threshold_tokens": 100})
    a = runtime.Agent(h)
    a.start()
    groups = [with_thought(batch(i, f"state {i}\n[exit 0]", text=f"Step {i}."), long_thought()) for i in range(2)]
    original = [{"role": "user", "content": "prior material " * 10000}] + groups[0] + groups[1]
    a.items = copy.deepcopy(original)
    a.save_state()
    assert compaction.prepare(original, 1)["kept"] == groups[1]
    response = {"role": "assistant", "content": "summary"}
    monkeypatch.setattr(a, "call_model", lambda: {"status": "completed", "output": response,
                                                "usage": {"input_tokens": 2000, "output_tokens": 10}})
    assert a.compact_context()
    archive, = a.out_dir.glob("compaction-*.json")
    assert json.loads(archive.read_text())["items"] == original
    b = runtime.Agent(h)
    assert b.start()
    assert b.items[1:] == (groups[0] + groups[1] if model == FLASH[0] else groups[1])
    wire = providers.Chat().body(b)["messages"]
    assert (long_thought() in str(wire)) == (model != FLASH[0])
    validate(wire, providers.CHAT)


@pytest.mark.parametrize("stream", [True, False])
def test_echo_recovery_survives_resume_without_losing_results_or_extra_charges(tmp_path, monkeypatch, stream):
    steps = [{"content": [thinking(long_thought()), {"type": "text", "text": text}],
              "tool_calls": [("bash", {"command": "printf x >> markers; cat markers"})]}
             for text in ("Checking.", "Checking again.")]
    steps += [{"content": "Progress"}, {"content": "Reopened"}]
    srv = FakeChat(steps if stream else [("json", step) for step in steps],
                   usage={"prompt_tokens": 10000, "completion_tokens": 500})
    route_to(monkeypatch, srv)
    try:
        h = make_session(tmp_path, BASE, model=FLASH[0], provider=providers.CHAT, stream=stream,
                         pricing_per_token=None, reasoning_effort="max", context_window=1_048_576)
        a = runtime.Agent(h)
        a.start()
        assert a.submit("go") == ("replied", "Progress")
        b = runtime.Agent(h)
        assert b.start()
        assert b.submit("continue") == ("replied", "Reopened")
    finally:
        srv.close()
    assert (tmp_path / "work/markers").read_text() == "xx"
    assert len(srv.requests) == meta(h)["model_calls"] == 4
    assert meta(h)["cost_usd"] == 0.0096
    assert long_thought() in str(srv.requests[1]["messages"])
    native = transcript(h)
    assert sum(long_thought() in str(m) for m in native) == 2
    receipts = [m for m in native if m["role"] == "tool"]
    assert [m["content"].splitlines()[0] for m in receipts] == ["x", "xx"]
    for req in srv.requests[2:]:
        assert req["reasoning_effort"] == "max"
        assert long_thought() not in str(req["messages"])
        validate(req["messages"], providers.CHAT)
        wire = [m for m in req["messages"] if m["role"] == "tool"]
        assert [m["content"] for m in wire] == [m["content"] for m in receipts]
        assert len({m["tool_call_id"] for m in wire}) == 2
        assert [providers._text(m["content"]) for m in req["messages"] if m.get("tool_calls")] == [
            "Checking.", "Checking again."]
    trace = calltrace.Reader(b.trace.dir)
    assert all(trace.check(n) for n in trace.requests)
    assert [(n["collapsed"], n["retained"], n["withheld"]) for n in trace.notes if n["kind"] == "flash_replay"] == [
        (0, 0, 2), (0, 0, 2)]


def test_copied_traces_brought_together_by_receipt_collapse_are_withheld_in_the_first_request():
    first = with_thought(batch(1), long_thought())
    second = with_thought(batch(3, text="Different wording."), long_thought())
    other, later = batch(2, text="Separate work."), batch(4, text="Separate work.")
    for group in (other, later):
        group[0]["tool_calls"][0]["function"]["arguments"] = '{"command":"ls"}'
    assert flash.project(first + other + second).withheld == 0
    plan = flash.project(first + other + second + later)
    assert (plan.collapsed, plan.retained, plan.withheld) == (1, 0, 2)
    assert long_thought() not in str(plan.items)
    assert plan.items[-2:] == [later[0], counted(later[1], 2)]
    assert flash.project(plan.items).items == plan.items


@pytest.mark.parametrize("reverse", [False, True])
def test_copying_only_a_small_section_of_a_longer_trace_is_not_an_echo(reverse):
    first = with_thought(batch(1), long_thought())
    second = with_thought(batch(2, text="Checking elsewhere."), long_thought()[:2048])
    history = second + first if reverse else first + second
    assert flash.project(history).items is history
