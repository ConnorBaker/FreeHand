"""Opt-in summaries use only scripted APIs, and preserve usable native history."""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, say, transcript
from fake_providers import FakeAnthropic, FakeChat, text as anthropic_text, thinking, tool_use
from freehand.runtime import compaction as c, providers


def user(text):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def history(provider="openai-responses"):
    items = [user("old user request\n" + "x" * 12000), say("old progress\n" + "y" * 6000),
             user("recent request\n" + "z" * 1200)]
    return providers.convert(items, providers.RESPONSES, provider)


def agent(tmp_path, url="http://127.0.0.1:1", provider=providers.RESPONSES, **config):
    opts = {"enabled": True, "threshold_tokens": 2000, "keep_recent_tokens": 200}
    opts.update(config.pop("compaction", {}))
    h = make_session(tmp_path, url, provider=provider, compaction=opts, **config)
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.provider = mod._providers.get(provider)
    a.credentials = lambda force_refresh=False: ("test-key", "api_key")
    a.load_prompt()
    a.items = history(provider)
    a.save_transcript()
    a.save_meta()
    return a, mod


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_summary_and_continuation_use_current_provider_and_preserve_tail(tmp_path, provider):
    server = {providers.RESPONSES: lambda: FakeResponses([[say("checkpoint")], [say("finished")]]),
              providers.CHAT: lambda: FakeChat([{"content": "checkpoint"}, {"content": "finished"}]),
              providers.ANTHROPIC: lambda: FakeAnthropic([[anthropic_text("checkpoint")],
                                                        [anthropic_text("finished")]])}[provider]()
    try:
        a, _ = agent(tmp_path, server.url, provider, reasoning_effort="low")
        events = []
        a.observer = lambda kind, data: events.append((kind, data))
        original = copy.deepcopy(a.items)
        status, reply = a.run_turn(interactive=True)
        assert (status, reply) == ("replied", "finished")
        assert len(server.requests) == 2
        assert not server.requests[0].get("tools")
        assert server.requests[1]["tools"]
        assert server.requests[0]["model"] == server.requests[1]["model"]
        assert a.items[1] == original[-1]
        assert c.text(a.items[0]["content"]) == c.PREFIX + "checkpoint" + c.SUFFIX
        archives = list(a.out_dir.glob("compaction-*.json"))
        assert len(archives) == 1
        assert json.loads(archives[0].read_text())["items"] == original
        assert a.meta["model_calls"] == 2
        assert a.meta["input_tokens"] >= 2000
        assert [x for x in events if x[0] == "compaction"]
        streamed = str([x for x in events if x[0] == "stream"])
        assert "checkpoint" not in streamed
        assert "finished" in streamed
        assert c.context_tokens(a) >= a.meta["last_context_tokens"]
        records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
        assert len([r for r in records if r.get("purpose") == "compaction"]) == 1
    finally:
        server.close()


def test_anthropic_continues_after_compaction_without_stale_thinking(tmp_path):
    def respond(body):
        if not body.get("tools"):
            return [anthropic_text("checkpoint")]
        if "old-signature" in str(body["messages"]) or "old-redaction" in str(body["messages"]):
            return "error", 400, {"error": {"type": "invalid_request_error", "message": "Invalid thinking signature"}}
        return [anthropic_text("finished")]

    server = FakeAnthropic([respond] * 9)
    try:
        a, _ = agent(tmp_path, server.url, providers.ANTHROPIC, max_turns=3)
        tool = tool_use("bash", 1, command="true")
        a.items.extend([
            {"role": "assistant", "content": [thinking("recent", "old-signature"),
                                              {"type": "redacted_thinking", "data": "old-redaction"},
                                              anthropic_text("progress"), tool]},
            a.provider.tool_result(tool["id"], "output" * 200),
        ])
        a.save_transcript()
        original = copy.deepcopy(a.items)
        assert a.run_turn(interactive=True) == ("replied", "finished")
        assert [bool(r.get("tools")) for r in server.requests] == [False, False, True]
        assert a.items[1]["content"] == [anthropic_text("progress"), tool]
        assert a.items[2] == original[-1]
        archive, = a.out_dir.glob("compaction-*.json")
        assert json.loads(archive.read_text())["items"] == original
    finally:
        server.close()


@pytest.mark.parametrize("rejected", ["image", "reasoning"])
def test_recover_compacted_tail_once_across_three_messages(tmp_path, rejected):
    provider = providers.RESPONSES if rejected == "image" else providers.CHAT
    a, mod = agent(tmp_path, provider=provider, max_turns=4)
    if rejected == "image":
        a.items[-1]["content"].append({"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="})
        marker, error = "input_image", "Invalid image: could not process image"
    else:
        a.items.append({"role": "assistant", "content": "recent progress", "reasoning_content": "stale"})
        marker, error = "reasoning_content", "Invalid reasoning signature"
    original = copy.deepcopy(a.items)
    a.save_transcript()
    requests = []

    def respond():
        if a._compacting:
            requests.append("summary")
        elif marker in json.dumps(a.items):
            requests.append("rejected")
            raise mod.ModelError(400, error)
        else:
            requests.append("reply")
        output = [say("ok")] if provider == providers.RESPONSES else {"role": "assistant", "content": "ok"}
        return {"status": "completed", "output": output, "usage": {"input_tokens": 100}}

    a.call_model = respond
    replies = []
    for i in range(3):
        if i:
            a.queue_message(f"follow up {i}")
        replies.append(a.run_turn(interactive=True)[0])
    assert requests == ["summary", "rejected", "reply", "reply", "reply"]
    assert replies == ["replied"] * 3
    assert marker not in json.dumps(transcript(a.h))
    assert "recent request" in json.dumps(a.items) and "follow up 2" in json.dumps(a.items)
    archive, = a.out_dir.glob("compaction-*.json")
    assert json.loads(archive.read_text())["items"] == original


def test_oversized_argument_padding_does_not_buy_or_fill_a_summary(tmp_path):
    server = FakeResponses([[say("checkpoint")]])
    try:
        a, _ = agent(tmp_path, server.url, compaction={"threshold_tokens": 20_000})
        tool = call("bash", 1, command="echo 'a  b'")
        tool["arguments"] = json.dumps(json.loads(tool["arguments"]), separators=(",", ":"))
        a.items[2:2] = [user("run it"), tool, a.provider.tool_result(tool["call_id"], "result")]
        normal = c.context_tokens(a)
        # A longer retention budget should include the earlier assistant text, not split at the padding.
        assert c.prepare(a.items, 1000, agent=a)["cut"] == 1
        raw = tool["arguments"].replace(":", ":" + " " * 1_100_000)
        tool["arguments"] = raw
        a.save_state()
        assert c.context_tokens(a) == normal
        prepared = c.prepare(a.items, 1000, agent=a)
        assert prepared["cut"] == 1 and tool in prepared["kept"]
        assert not a.compact_context() and not server.requests
        assert a.compact_context(force=True)
        prompt = c.text(server.requests[0]["input"][0]["content"])
        assert "echo 'a  b'" in prompt and len(prompt) < 30_000
        archive, = a.out_dir.glob("compaction-*.json")
        assert json.loads(archive.read_text())["items"][3]["arguments"] == raw
    finally:
        server.close()


def test_compaction_changes_only_old_responses_reasoning_not_tool_history(tmp_path):
    server = FakeResponses([[say("earlier")], [say("checkpoint")], [call("bash", 2, command="true")], [say("ok")]])
    try:
        a, _ = agent(tmp_path, server.url)
        old = {"type": "reasoning", "summary": [], "encrypted_content": "old prefix"}
        tool = call("bash", 1, command="echo progress")
        tail = [say("progress"), tool, a.provider.tool_result(tool["call_id"], "result" * 200)]
        a.items.extend([old, *tail])
        a.save_transcript()
        assert a.run_turn(interactive=True) == ("replied", "ok")
        first, second = [request["input"] for request in server.requests if request.get("tools")]
        assert all(item["type"] != "reasoning" for item in first)
        assert transcript(a.h)[1:4] == tail
        assert [item["encrypted_content"] for item in second if item["type"] == "reasoning"] == ["enc2"]
        archive, = a.out_dir.glob("compaction-*.json")
        assert json.loads(archive.read_text())["items"][-4:] == [old, *tail]
    finally:
        server.close()


@pytest.mark.parametrize("switch_model", [False, True])
def test_failed_repair_keeps_images_and_skips_only_the_same_summary_on_resume(tmp_path, switch_model):
    a, mod = agent(tmp_path, max_turns=4)
    a.items[-1]["content"].append({"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="})
    a.save_transcript()
    original = copy.deepcopy(a.items)
    seen = []

    def reject():
        if a._compacting:
            seen.append("summary")
            return {"status": "completed", "output": [say("checkpoint")]}
        if "input_image" in json.dumps(a.items):
            seen.append("image")
            raise mod.ModelError(400, "Invalid image")
        seen.append("other")
        raise mod.ModelError(400, "messages.1.content: invalid type")

    a.call_model = reject
    assert a.run_turn(interactive=True)[0] == "error"
    assert seen == ["summary", "image", "other"]
    assert transcript(a.h) == original and a.meta["model_calls"] == 1
    assert json.loads((a.state_dir / "transcript.last_good.json").read_text())["items"] == original
    resumed = mod.Agent(a.h)
    assert resumed.start()
    resumed.queue_message("try again")
    if switch_model:
        resumed.cfg["model"] = "other-model"
    calls = []

    def reply():
        calls.append(resumed._compacting)
        return {"status": "completed", "output": [say("ok")], "usage": {"input_tokens": 100}}

    resumed.call_model = reply
    assert resumed.run_turn(interactive=True) == ("replied", "ok")
    assert calls == ([True, False] if switch_model else [False])
    assert "rejected_compaction" not in resumed.meta


@pytest.mark.parametrize("mode", ["threshold", "fallback", "overflow"])
def test_rejected_compaction_restores_history_and_stops_before_paying_again(tmp_path, mode):
    a, mod = agent(tmp_path, max_turns=4, compaction={"enabled": mode == "threshold"})
    if mode == "fallback":
        a.cfg["context_window"] = c.context_tokens(a) + 1000
    original = copy.deepcopy(a.items)
    a.queue_message("first follow-up")
    from test_anthropic_images import PNG
    image = mod.image_part(PNG)
    seen = []

    def respond():
        seen.append(a._compacting)
        if a._compacting:
            if mode == "overflow":
                a.queue_message("during forced summary", [image])
            return {"status": "completed", "output": [say("checkpoint")], "usage": {"input_tokens": 100}}
        if mode == "overflow":
            if len(seen) == 1:
                raise mod.ModelError(400, "prompt is too long")
            if "input_image" in json.dumps(a.items):
                raise mod.ModelError(400, "Invalid image")
        raise mod.ModelError(400, "messages.1.content: invalid type")

    a.call_model = respond
    status, reason = a.run_turn(interactive=True)
    assert status == "error" and "compact" in reason and "invalid type" in reason
    assert seen == ([False, True, False, False] if mode == "overflow" else [True, False])
    expected = original + [user("first follow-up")]
    if mode == "overflow":
        # A failed repair must not strip images from the rollback copy of a late message.
        expected.append(user("during forced summary"))
        expected[-1]["content"].append({**image, "image_url": "freehand-image:" + mod.sha(PNG)})
    assert transcript(a.h) == a.items == expected
    assert not a.edited_pending and a.meta["model_calls"] == 1 and a.meta["cost_usd"] > 0
    assert len(list(a.out_dir.glob("compaction-*.json"))) == 1
    resumed = mod.Agent(a.h)
    assert resumed.start() and resumed.items == expected and not resumed.edited_pending


def test_rejected_forced_summary_preserves_a_background_result(tmp_path):
    a, mod = agent(tmp_path, max_turns=3, compaction={"enabled": False})
    original = copy.deepcopy(a.items)
    delivered = []

    def respond():
        if a._compacting:
            a.tool_bash({"command": "echo finished", "background": True}, 1)
            with a._inbox_lock:
                assert a._inbox_lock.wait_for(lambda: a._finished, timeout=5)
                delivered.append(user(a._finished[0][1]))
            return {"status": "completed", "output": [say("checkpoint")]}
        if not delivered:
            raise mod.ModelError(400, "prompt is too long")
        assert a.items[-1] == delivered[0]
        raise mod.ModelError(422, "messages.1.content: invalid type")

    a.call_model = respond
    assert a.run_turn()[0] == "error"
    assert len(delivered) == 1 and "finished" in delivered[0]["content"][0]["text"]
    assert transcript(a.h) == a.items == original + delivered


def test_rollback_after_unverified_summary_and_pause_keeps_the_completed_exchange(tmp_path):
    from test_runtime import edit_transcript

    a, mod = agent(tmp_path, max_turns=8, compaction={"enabled": False, "keep_recent_tokens": 1100})
    edit = edit_transcript("t['items'].append({'type':'message','role':'user','content':'provisional'})")
    tool = call("bash", 1, command=edit + "\necho once >> effects; echo evidence")

    def summarize():
        if a._compacting:
            return {"status": "completed", "output": [say("summary")]}
        if a.edited_pending:
            raise mod.ModelError(400, "prompt is too long")
        return {"status": "completed", "output": [tool]}

    a.call_model = summarize
    assert a.submit("check", goal="--steps 2 check")[0] == "stopped_goal_limit"
    b = mod.Agent(a.h)
    assert b.start() and b.edited_pending and c.text(b.items[0]["content"]).startswith(c.PREFIX)
    inputs = []

    def reject_once():
        inputs.append(b.items.copy())
        if len(inputs) == 1:
            raise mod.ModelError(400, "invalid history")
        return {"status": "completed", "output": [call("update_goal", 2, status="complete"), say("done")]}

    b.call_model = reject_once
    assert b.submit("/goal resume", goal="resume --steps 3")[0] == "replied"
    assert len(inputs) == 2 and (tmp_path / "work/effects").read_text().splitlines() == ["once"]
    for items in [*inputs, transcript(b.h)]:
        assert items.count(tool) == 1
        result = items[items.index(tool) + 1]
        assert result["call_id"] == tool["call_id"] and result["output"].startswith("evidence")
    assert all(i.get("content") != "provisional" for i in inputs[-1]) and inputs[-1] != inputs[0]


def test_rejected_compaction_does_not_promote_a_pending_manual_edit(tmp_path):
    a, mod = agent(tmp_path, max_turns=3)
    accepted = copy.deepcopy(a.items)
    edited = accepted + [user("unverified edit")]
    (a.h / "transcript.json").write_text(json.dumps({"items": edited}))

    def respond():
        if a._compacting:
            return {"status": "completed", "output": [say("checkpoint")]}
        raise mod.ModelError(422, "messages.1.content: invalid type")

    a.call_model = respond
    assert a.run_turn()[0] == "error"
    assert a.edited_pending and transcript(a.h)[:len(edited)] == edited
    assert json.loads((a.state_dir / "transcript.last_good.json").read_text())["items"] == accepted


def test_accepted_continuation_allows_compaction_again_after_progress(tmp_path):
    a, _ = agent(tmp_path, max_turns=3)
    seen = []

    def respond():
        seen.append(a._compacting)
        if a._compacting:
            output = say("checkpoint")
        elif seen.count(False) == 1:
            a.queue_message("next request" + "x" * 1200)
            output = call("bash", 1, command="true")
        else:
            output = say("finished")
        return {"status": "completed", "output": [output], "usage": {"input_tokens": 3000}}

    a.call_model = respond
    assert a.run_turn() == ("done", "finished")
    assert seen == [True, False, True, False]


def test_disabled_keeps_existing_behavior(tmp_path):
    server = FakeResponses([[say("normal reply")]])
    try:
        a, _ = agent(tmp_path, server.url, compaction={"enabled": False})
        before = copy.deepcopy(a.items)
        expected = a.provider.body(a, False)["input"]
        assert a.run_turn(interactive=True) == ("replied", "normal reply")
        assert len(server.requests) == 1
        assert server.requests[0]["input"] == expected
        assert a.items[:len(before)] == before
        assert not list(a.out_dir.glob("compaction-*.json"))
        assert "compaction_usage" not in a.meta
    finally:
        server.close()


def test_defaults_and_thresholds():
    assert c.settings({})["enabled"] is False
    cfg = {"context_window": 200000, "compaction": {"enabled": True}}
    assert c.threshold(cfg, c.settings(cfg)) == 183616
    cfg["compaction"].update(threshold_tokens=100000, model_overrides={
        "anthropic/my-model": {"threshold_tokens": 80000, "keep_recent_tokens": 12000}})
    assert c.threshold(cfg, c.settings(cfg)) == 100000
    cfg.update(provider="anthropic", model="my-model")
    assert c.threshold(cfg, c.settings(cfg)) == 80000
    assert c.settings(cfg)["keep_recent_tokens"] == 12000
    assert c.threshold({}, c.settings({})) is None
    assert c.threshold({}, c.settings({"compaction": {"threshold_tokens": 1000}})) == 1000


@pytest.mark.parametrize("value", [True, [], {"enabled": "true"}, {"threshold_tokens": 0},
                                  {"keep_recent_tokens": -1}, {"reserve_tokens": True},
                                  {"threshold_tokens": 1.5}, {"threshold_tokens": 2**53},
                                  {"model_overrides": []}, {"model_overrides": {"bad": {}}},
                                  {"model_overrides": {"p/m": {"enabled": False}}}, {"typo": 1}])
def test_invalid_settings(value):
    with pytest.raises(ValueError):
        c.validate(value)


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_split_keeps_tool_pairs_and_native_reasoning(provider):
    items = [user("earlier task"), say("earlier answer"), user("current task"),
             {"type": "reasoning", "summary": [{"type": "summary_text", "text": "private thought"}],
              "encrypted_content": "do not summarize"}, call("bash", 1, command="cat file"),
             {"type": "function_call_output", "call_id": "call_bash_1", "output": "a" * 12000},
             {"type": "reasoning", "summary": [], "encrypted_content": "recent thought"},
             call("bash", 2, command="echo next"),
             {"type": "function_call_output", "call_id": "call_bash_2", "output": "b" * 1200}]
    native = providers.convert(items, providers.RESPONSES, provider)
    result = c.prepare(native, 200)
    assert result and result["prefix"]
    assert "current task" in c.serialize(result["prefix"], providers.get(provider))
    assert "earlier task" in c.serialize(result["history"], providers.get(provider))
    kept = c.serialize(result["kept"], providers.get(provider))
    assert "echo next" in kept and "b" * 1200 in kept
    assert not providers.get(provider).open_calls(result["kept"])
    assert result["kept"] == native[result["cut"]:]
    summary_input = c.serialize(native, providers.get(provider))
    assert "do not summarize" not in summary_input and "private thought" not in summary_input
    assert "a" * 2000 in summary_input and "a" * 2001 not in summary_input
    assert "truncated" in summary_input


@pytest.mark.parametrize("budget", [None, "cost", "goal"])
def test_split_and_rolling_summary(tmp_path, budget):
    srv = FakeResponses([[say("updated history")], [say("task checkpoint")]])
    try:
        a, _ = agent(tmp_path, srv.url, max_cost_usd=0.00001 if budget == "cost" else None,
                     compaction={"keep_recent_tokens": 600})
        a.items = [user(c.PREFIX + "previous checkpoint" + c.SUFFIX), user("old request"),
                   say("old answer"), user("current request"), call("bash", 1, command="cat log"),
                   {"type": "function_call_output", "call_id": "call_bash_1", "output": "a" * 14000},
                   call("bash", 2, command="tail log"),
                   {"type": "function_call_output", "call_id": "call_bash_2", "output": "b" * 3200}]
        a.save_state()
        if budget:
            original = copy.deepcopy(a.items)
            if budget == "goal":
                assert a.submit("/goal task", goal="--tokens 100 task")[0] == "stopped_goal_budget"
                assert a.read_goal()["tokens_used"] == 150
            else:
                assert a.run_turn()[0] == "stopped_max_cost" and a.items == original
            assert len(srv.requests) == 1 and not srv.requests[0]["tools"]
            assert "old answer" in str(srv.requests[0]) and "cat log" not in str(srv.requests[0]["input"])
            assert transcript(a.h)[:len(original)] == original and not list(a.out_dir.glob("compaction-*.json"))
            return
        assert a.compact_context()
        assert len(srv.requests) == 2
        assert "previous checkpoint" in str(srv.requests[0]["input"])
        assert "current request" in str(srv.requests[1]["input"])
        assert "updated history" in c.text(a.items[0]["content"])
        assert "task checkpoint" in c.text(a.items[0]["content"])
    finally:
        srv.close()


@pytest.mark.parametrize("bad", ["empty", "incomplete", "refusal", "tool", "large", "error", "cancel"])
def test_failed_summary_keeps_original_context_and_settings(tmp_path, bad):
    a, mod = agent(tmp_path)
    original = copy.deepcopy(a.items)
    original_cfg, original_prompt = a.cfg, a.prompt
    a.meta["last_context_tokens"] = 5000
    a.request_ends = [1, 2]
    events = []
    a.compaction_event = lambda kind, **fields: events.append((kind, fields.get("error", "")))

    def respond():
        if bad == "cancel":
            raise mod.Cancelled()
        if bad == "error":
            raise mod.ModelError(400, "summary request failed")
        output = [call("bash", 9, command="false")] if bad == "tool" else [say(
            "" if bad == "empty" else "z" * 30000 if bad == "large" else "checkpoint")]
        return {"status": "incomplete" if bad == "incomplete" else "completed", "output": output,
                "refusal": {"type": "refusal"} if bad == "refusal" else None,
                "usage": {"input_tokens": 100, "output_tokens": 20}}
    a.call_model = respond
    if bad == "cancel":
        with pytest.raises(mod.Cancelled):
            a.compact_context()
    elif bad == "refusal":
        with pytest.raises(mod._AuxiliaryRefusal):
            a.compact_context()
    else:
        assert not a.compact_context()
        assert events[-1][0] == "compaction_failed"
        reasons = {"empty": "the summary came back empty", "tool": "the model called a tool",
                   "incomplete": "the summary did not finish"}
        if bad in reasons:
            assert events[-1][1].startswith(reasons[bad])
    assert a.items == original and transcript(a.h) == original
    assert a.cfg is original_cfg and a.prompt == original_prompt
    assert a.meta["last_context_tokens"] == 5000
    assert a.request_ends == [1, 2]
    assert not a._compacting
    assert not list(a.out_dir.glob("compaction-*.json"))


def test_usage_checkpoint_rejects_edits_and_model_switches(tmp_path):
    a, _ = agent(tmp_path)
    checkpoint = {**c.usage_checkpoint(a), "tokens": 12345}
    a.meta["compaction_usage"] = checkpoint
    a.items.append(user("new request"))
    assert c.context_tokens(a) == 12345 + c.estimate(a.items[-1])
    a.items[0]["content"][0]["text"] = "edited"
    assert c.context_tokens(a) < 12345
    a.items = history()
    assert c.context_tokens(a) == 12345
    a.cfg["model"] = "other"
    assert c.context_tokens(a) < 12345


def test_concurrent_transcript_edit_wins(tmp_path):
    a, _ = agent(tmp_path)
    changed = [user("edit while the summary request runs")]
    def respond():
        (a.h / "transcript.json").write_text(json.dumps({"items": changed}))
        return {"status": "completed", "output": [say("checkpoint")]}
    a.call_model = respond
    assert not a.compact_context()
    assert a.items == changed and transcript(a.h) == changed
    assert not list(a.out_dir.glob("compaction-*.json"))


def test_runtime_stays_python39_compatible():
    for name in ("agent.py", "compaction.py"):
        path = Path(__file__).parents[1] / "src" / "freehand" / "runtime" / name
        ast.parse(path.read_text(), feature_version=(3, 9))


@pytest.mark.parametrize("error", ["maximum context length exceeded", "prompt is too long",
                                  "input token count exceeds the maximum", "exceeds the available context size"])
def test_overflow_summarizes_once_then_retries(tmp_path, error):
    a, mod = agent(tmp_path, compaction={"threshold_tokens": 500000})
    seen = []
    def respond():
        seen.append(a._compacting)
        if len(seen) == 1:
            raise mod.ModelError(400, error)
        return {"status": "completed", "output": [say("checkpoint" if a._compacting else "finished")],
                "usage": {"input_tokens": 100, "output_tokens": 20}}
    a.call_model = respond
    assert a.run_turn(interactive=True) == ("replied", "finished")
    assert seen == [False, True, False]


# Wording from pi-mono's packages/ai/src/utils/overflow.ts; a missed match would bypass the fallback summary.
OVERFLOW_WORDING = {
    "bedrock": '{"message":"Input is too long for requested model."}',
    "qwen": '{"error":{"code":"invalid_parameter_error","message":"Range of input length should be [1, 129024]"}}',
    "zhipu-cn": '{"error":{"code":"1261","message":"Prompt exceeds max length"}}',
    "copilot": "prompt token count of 140000 exceeds the limit of 128000",
    "openrouter-poolside": "Input length 300000 exceeds the maximum allowed input length of 262144 tokens.",
    "together": "The input (300000 tokens) is longer than the model's context length (131072 tokens).",
    "lm-studio": "The number of tokens to keep from the initial prompt is greater than the context length.",
    "ds4": "Prompt has 140,000 tokens, but the configured context size is 131,072 tokens",
}


@pytest.mark.parametrize("service", sorted(OVERFLOW_WORDING))
def test_service_overflow_wording(service):
    assert c.overflow(providers.HTTPStatusError(400, OVERFLOW_WORDING[service]))


def test_throttling_that_mentions_tokens_is_not_an_overflow():
    # Bedrock words throttling as "Too many tokens"; a summary would not help and a retry might.
    assert not c.overflow(providers.HTTPStatusError(400, "ThrottlingException: Too many tokens, please wait "
                                                         "before trying again."))


def test_overflow_recovery_is_bounded_even_when_new_context_is_still_too_large(tmp_path):
    a, mod = agent(tmp_path, compaction={"threshold_tokens": 500000})
    seen = []
    def respond():
        seen.append(a._compacting)
        if not a._compacting:
            raise mod.ModelError(400, "prompt is too long")
        return {"status": "completed", "output": [say("checkpoint")]}
    a.call_model = respond
    assert a.run_turn(interactive=True)[0] == "context_full"
    assert seen == [False, True, False]
    assert c.text(a.items[0]["content"]).startswith(c.PREFIX)


def test_no_summary_for_rate_limit_or_unsplittable_history(tmp_path):
    a, mod = agent(tmp_path, compaction={"threshold_tokens": 500000})
    assert not c.overflow(mod.ModelError(429, "rate limit: input token count exceeds the maximum"))
    assert not c.overflow(mod.ModelError(413, "Request Entity Too Large"))
    assert c.overflow(mod.ModelError(413, "Copilot prompt token limit exceeded (205,000 > 200,000 tokens)."))
    assert c.prepare([user("x" * 10000)], 200) is None
    unfinished = [user("old"), call("bash", 1, command="long task")]
    assert c.prepare(unfinished, 0) is None
    a.cfg["compaction"]["enabled"] = False
    a.items = [user("x" * 10000)]
    def respond():
        assert not a._compacting
        raise mod.ModelError(400, "prompt is too long")
    a.call_model = respond
    assert a.run_turn(interactive=True)[0] == "context_full"
    assert not list(a.out_dir.glob("compaction-*.json"))


def test_exact_threshold_does_not_trigger_and_config_survives_restart(tmp_path):
    a, mod = agent(tmp_path)
    a.cfg["compaction"]["threshold_tokens"] = c.context_tokens(a)
    assert not a.compact_context()
    a.meta["compaction_usage"] = {**c.usage_checkpoint(a), "tokens": 7777}
    a.save_meta()
    resumed = mod.Agent(a.h)
    assert resumed.start()
    assert c.context_tokens(resumed) == 7777


def test_queued_user_text_is_not_consumed_by_summary(tmp_path):
    a, _ = agent(tmp_path)
    def respond():
        assert a._summary_request.cfg["mid_turn_steering"] == "off"
        assert not a._summary_request.tools
        a.queue_message("a follow-up while summarizing")
        return {"status": "completed", "output": [say("checkpoint")]}
    a.call_model = respond
    assert a.compact_context()
    assert a.take_inbox() == ["a follow-up while summarizing"]


def test_summary_cost_can_stop_the_main_request(tmp_path):
    server = FakeResponses([[say("checkpoint")]])
    try:
        a, _ = agent(tmp_path, server.url, max_cost_usd=0.00001)
        assert a.run_turn(interactive=True)[0] == "stopped_max_cost"
        assert len(server.requests) == 1 and a.meta["model_calls"] == 1
    finally:
        server.close()


def test_summary_request_isolated_from_live_context_but_cancel_reaches_transport(tmp_path):
    a, _ = agent(tmp_path)
    original, original_cfg, original_prompt = a.items, a.cfg, a.prompt
    def respond():
        req = a._summary_request
        assert a.items is original and a.cfg is original_cfg and a.prompt == original_prompt
        assert req.items != original and req.prompt == c.SYSTEM and req.tools == []
        sentinel = object()
        req._resp = sentinel
        assert a._resp is sentinel
        req._resp = None
        req.request_ends.append(1)
        assert a.request_ends == []
        return {"status": "completed", "output": [say("checkpoint")]}
    a.call_model = respond
    assert a.compact_context()
    assert a._summary_request is None


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_parallel_tool_calls_cannot_be_cut_between_results(provider):
    native = providers.convert([user("old user " + "x" * 12000), say("old answer"), user("new task"),
                                call("bash", 1, command="first"), call("bash", 2, command="second"),
                                {"type": "function_call_output", "call_id": "call_bash_1", "output": "a" * 4000},
                                {"type": "function_call_output", "call_id": "call_bash_2", "output": "b" * 1200}],
                               providers.RESPONSES, provider)
    result = c.prepare(native, 200)
    assert result is not None
    retained = c.serialize(result["kept"], providers.get(provider))
    assert "first" in retained and "second" in retained
    assert "a" * 2000 in retained and "b" * 1200 in retained
    assert not providers.get(provider).open_calls(result["kept"])


def test_compaction_notifications_survive_history_and_html_export(tmp_path):
    from freehand import control, export, ui
    server = FakeResponses([[say("checkpoint")], [say("finished")]])
    try:
        a, _ = agent(tmp_path, server.url)
        assert a.run_turn(interactive=True)[0] == "replied"
        messages = control.history(a.h)
        event = next(e for e in messages if e.get("type") == "compaction")
        assert "Context compacted:" in event["note"] and "archived" in event["note"]
        assert "Context compacted:" in export.export_html(a.h)
        assert ui.compaction_note({"error": "summary failed"}) == "Context compaction skipped: summary failed"
    finally:
        server.close()


def test_headless_events_and_main_request_baseline_follow_compaction(tmp_path):
    import io
    from freehand.ui import JsonEvents
    server = FakeResponses([[say("checkpoint")], [say("finished")]])
    try:
        a, _ = agent(tmp_path, server.url)
        output = io.StringIO()
        observer = JsonEvents(output)
        starts = []
        def observe(kind, data):
            observer(kind, data)
            if kind == "model_call":
                starts.append(copy.deepcopy(a.items))
        a.observer = observe
        assert a.run_turn(interactive=True)[0] == "replied"
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        kinds = [e["type"] for e in events]
        assert kinds.index("compaction_start") < kinds.index("compaction") < kinds.index("model_call")
        assert len(starts) == 1 and c.text(starts[0][0]["content"]).startswith(c.PREFIX)
        assert "checkpoint" not in str([e for e in events if e["type"] in ("text", "reasoning")])
    finally:
        server.close()


def summarizing(a, input_tokens=100):
    seen = []
    def respond():
        seen.append(a._compacting)
        return {"status": "completed", "output": [say("checkpoint" if a._compacting else "finished")],
                "usage": {"input_tokens": input_tokens, "output_tokens": 20}}
    a.call_model = respond
    return seen


def test_with_summaries_off_a_fallback_waits_for_the_window_edge(tmp_path):
    # A start point chosen for opted-in compaction does not apply to the fallback.
    a, _ = agent(tmp_path, compaction={"enabled": False, "threshold_tokens": 1000, "reserve_tokens": 1000})
    seen = summarizing(a)
    before = c.context_tokens(a)
    a.cfg["context_window"] = before + 1000
    assert not a.compact_context() and seen == []
    a.cfg["context_window"] = before + 999
    assert a.compact_context() and seen == [True]
    assert c.text(a.items[0]["content"]).startswith(c.PREFIX)
    event = [e for e in map(json.loads, (a.log_dir / "journal.jsonl").read_text().splitlines())
             if e["kind"] == "compaction"][-1]
    assert event["reason"] == "fallback" and event["fallback"] is True
    from freehand import ui
    assert ui.compaction_note(event).startswith("Context nearly full, compacted as a fallback: ")


def test_fallback_uses_reported_usage_when_estimate_is_low(tmp_path):
    a, _ = agent(tmp_path, context_window=10000, compaction={"enabled": False, "reserve_tokens": 1000})
    seen = summarizing(a, input_tokens=9100)
    assert c.context_tokens(a) < 9000
    assert a.run_turn(interactive=True) == ("replied", "finished")
    assert a.submit("continue") == ("replied", "finished")
    assert seen == [False, True, False]


def test_fallback_needs_a_known_window_before_the_overflow(tmp_path):
    a, _ = agent(tmp_path, compaction={"enabled": False, "threshold_tokens": 1000})
    seen = summarizing(a)
    a.cfg.pop("context_window", None)
    assert not a.compact_context() and seen == []


@pytest.mark.parametrize("detail", ["Request Entity Too Large", "Payload too large (independent of context window)"])
def test_http_413_preserves_images_without_summarizing_or_retrying(tmp_path, detail):
    server = FakeChat([("error", 413, {"error": {"message": detail}})])
    try:
        a, _ = agent(tmp_path, server.url, providers.CHAT, context_window=1048576, compaction={"enabled": False})
        image = {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="}
        a.items.append(a.provider.user([image]))
        a.save_transcript()
        original = copy.deepcopy(a.items)
        status, message = a.run_turn(interactive=True)
        assert len(server.requests) == 1
        assert status == "error" and "HTTP 413" in message and detail in message
        assert "images" in message and "attachments" in message
        assert a.items == transcript(a.h) == original
        assert not list(a.out_dir.glob("compaction-*.json"))
    finally:
        server.close()


@pytest.mark.parametrize("status, body", [
    (400, "prompt is too long"),
    (413, "Copilot prompt token limit exceeded (205,000 > 200,000 tokens)."),
    (413, json.dumps({"error": {"code": "context_length_exceeded"}})),
])
def test_fallback_summarizes_once_on_overflow_then_retries(tmp_path, status, body):
    a, mod = agent(tmp_path, compaction={"enabled": False})
    seen = []
    def respond():
        seen.append(a._compacting)
        if len(seen) == 1:
            raise mod.ModelError(status, body)
        return {"status": "completed", "output": [say("checkpoint" if a._compacting else "finished")],
                "usage": {"input_tokens": 100, "output_tokens": 20}}
    a.call_model = respond
    assert a.run_turn(interactive=True) == ("replied", "finished")
    assert seen == [False, True, False]


@pytest.mark.parametrize("summary", [False, True])
def test_unknown_cost_blocks_the_next_request_and_survives_restart(tmp_path, summary):
    first = say("summary") if summary else call("bash", 1, command="true")
    server = FakeResponses([[first], [say("unexpected")], [say("unexpected")]])
    try:
        a, runtime = agent(tmp_path, server.url, max_cost_usd=1, pricing_per_token=None,
                           compaction={"enabled": summary})
        status, message = a.run_turn(interactive=True)
        assert status == "stopped_max_cost" and "new session" in message
        assert len(server.requests) == 1
        resumed = runtime.Agent(a.h)
        assert resumed.start()
        resumed.cfg["pricing_per_token"] = {"input": 0.00001, "output": 0.00002}
        assert resumed.run_turn()[0] == "stopped_max_cost"
        assert len(server.requests) == 1
    finally:
        server.close()


def test_unknown_cost_without_cap_allows_continuation(tmp_path):
    server = FakeResponses([[call("bash", 1, command="true")], [say("done")]])
    try:
        a, _ = agent(tmp_path, server.url, pricing_per_token=None, compaction={"enabled": False})
        assert a.run_turn() == ("done", "done")
        assert len(server.requests) == 2 and a.meta["cost_known"] is False
    finally:
        server.close()


def test_zero_budget_prevents_even_the_first_summary(tmp_path):
    server = FakeResponses([[say("unexpected")]])
    try:
        a, _ = agent(tmp_path, server.url, max_cost_usd=0)
        assert a.run_turn()[0] == "stopped_max_cost"
        assert not server.requests
    finally:
        server.close()


def test_skipped_summary_differentiates_limits():
    from freehand.runtime.agent import _summary_problem

    for reason in ("max_output_tokens", "length", "max_tokens"):
        resp = {"status": "incomplete", "incomplete_details": {"reason": reason}}
        assert _summary_problem(resp, [], "partial", 400) == "the summary was cut off at its limit of 400 output tokens"
    resp = {"status": "incomplete", "stop_reason": "model_context_window_exceeded"}
    assert "did not fit the model's window" in _summary_problem(resp, [], "", 400)


@pytest.mark.parametrize("phase, code", [
    ("summary", "invalid_prompt"), ("continuation", "misalignment_policy_violation"), ("forced", "invalid_prompt"),
])
def test_policy_rejection_during_or_after_compaction_never_resends(tmp_path, phase, code):
    a, mod = agent(tmp_path, compaction={"enabled": phase != "forced"})
    seen = []
    original = copy.deepcopy(a.items)

    def respond():
        seen.append(a._compacting)
        if phase == "forced" and len(seen) == 1:
            raise mod.ModelError(400, "prompt is too long")
        if a._compacting and phase != "summary":
            if phase == "forced":
                a.queue_message("also unaccepted")
            return {"status": "completed", "output": [say("checkpoint")], "usage": {"input_tokens": 100}}
        raise mod.ModelError(400, json.dumps({"error": {"code": code}}))

    a.call_model = respond
    assert a.submit("unaccepted")[0] == "stopped_refusal"
    assert seen == {"summary": [True], "continuation": [True, False], "forced": [False, True, False]}[phase]
    assert transcript(a.h) == original and not a.edited_pending
    assert a.meta.get("conversation_stop") == (code if code == "misalignment_policy_violation" else None)


@pytest.mark.parametrize("forced,inp", [(False, 100), (True, 100), (False, "unknown")])
def test_refused_summary_ends_the_turn_and_accounts_without_replacing_history(tmp_path, forced, inp):
    a, mod = agent(tmp_path, compaction={"enabled": not forced})
    original = copy.deepcopy(a.items)
    a.meta["last_context_tokens"] = 5000
    a.save_meta()
    seen, events = [], []
    a.observer = lambda kind, data: events.append((kind, data))

    def respond():
        seen.append(a._compacting)
        if forced and len(seen) == 1:
            raise mod.ModelError(400, "prompt is too long")
        output = [say("discard"), call("bash", 1, command="touch bad")]
        response = {"status": "completed", "output": output, "usage": {"input_tokens": inp, "output_tokens": 20}}
        if forced:
            response.update(status="incomplete", incomplete_details={"reason": "content_filter"})
        else:
            response["stop_reason"] = "refusal"
        return response

    a.call_model = respond
    status, note = a.submit("current request")
    assert status == "stopped_refusal" and "summarizing" in note
    assert seen == ([False, True] if forced else [True])
    assert transcript(a.h) == [*original, user("current request")]
    assert not a._compacting and not list(a.out_dir.glob("compaction-*.json"))
    assert not a.meta["tool_calls"] and a.meta["model_calls"] == 1 and "conversation_stop" not in a.meta
    assert a.meta["last_context_tokens"] == 5000 and a.meta["output_tokens"] == 20
    if inp == "unknown":
        resumed = mod.Agent(a.h)
        assert resumed.start() and not resumed.meta["cost_known"] and resumed.meta["input_tokens"] == 0
        resumed.cfg["max_cost_usd"] = 10
        assert resumed._budget_stop() and resumed.meta["status"] == "stopped_refusal"
    else:
        assert a.meta["input_tokens"] == inp and a.meta["cost_known"]
    assert [data["error"] for kind, data in events if kind == "compaction_failed"] == [note]
    stop, = (e["provider_stop"] for e in mod._recovery.records(a.recovery.journal, 0) if e["kind"] == "turn_end")
    assert stop["phase"] == "compaction" and stop["scope"] == "request"


@pytest.mark.parametrize("signal,status", [
    ("max_output_tokens", "replied"), ("transient", "replied"), ("credit_balance_exhausted", "error"),
    ("subscription_sharing_usage_limit_exceeded", "stopped_usage_limit"), ("payment_required", "error"),
])
def test_only_terminal_summary_errors_prevent_the_normal_request(tmp_path, signal, status):
    a, mod = agent(tmp_path)
    seen = []

    def respond():
        seen.append(a._compacting)
        if not a._compacting:
            return {"status": "completed", "output": [say("done")]}
        if signal == "transient":
            raise mod.ModelError(503, "busy")
        if signal != "max_output_tokens":
            code = 402 if signal == "payment_required" else 429
            raise mod.ModelError(code, json.dumps({"error": {"code": signal}}))
        return {"status": "incomplete", "incomplete_details": {"reason": signal}, "output": [say("partial")]}

    a.call_model = respond
    result = a.submit("next")
    if status != "replied":
        assert result[0] == status and seen == [True]
    else:
        assert result == ("replied", "done") and seen == [True, False]


def test_logging_errors_cannot_turn_a_refused_summary_into_a_followup(tmp_path, monkeypatch):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    server = FakeResponses([[refusal], [say("unexpected followup")]])
    try:
        a, mod = agent(tmp_path, server.url)
        record = a.journal
        failures = set()

        def journal(kind, **fields):
            if kind in ("model_call", "refusal", "compaction_failed"):
                failures.add(kind)
                raise OSError("synthetic journal failure")
            record(kind, **fields)

        def no_trace(*args, **kwargs):
            failures.add("trace")
            raise OSError("synthetic trace failure")

        monkeypatch.setattr(a, "journal", journal)
        monkeypatch.setattr(a.trace, "response", no_trace)
        assert a.submit("question")[0] == "stopped_refusal"
        assert failures == {"trace", "model_call", "refusal", "compaction_failed"}
        assert mod.Agent(a.h).run() == 1 and len(server.requests) == 1
        assert a.meta["model_calls"] == 1 and a.last_stop["phase"] == "compaction"
    finally:
        server.close()


@pytest.mark.parametrize("last", ["ok", "full", "bad_summary", "rejected"])
def test_context_stop_recovers_from_the_accepted_input(tmp_path, last):
    full = ([anthropic_text("discard me")], "model_context_window_exceeded")
    reject = ("error", 400, {"error": {"type": "invalid_request_error", "message": "messages.1: invalid type"}})
    retry = {"ok": [anthropic_text("ok")], "full": full, "rejected": reject}
    script = [full, full] if last == "bad_summary" else [full, [anthropic_text("summary")], retry[last]]
    server = FakeAnthropic(script)
    try:
        a, mod = agent(tmp_path, server.url, providers.ANTHROPIC, compaction={"enabled": False}, max_turns=4)
        edited = a.items + [{"role": "user", "content": [anthropic_text("later input")]}]
        (a.h / "transcript.json").write_text(json.dumps({"items": edited}))
        status, _ = a.run_turn(interactive=True)
    finally:
        server.close()
    assert status == {"ok": "replied", "rejected": "error"}.get(last, "context_full")
    assert [bool(r.get("tools")) for r in server.requests] == [True, False, True][:len(script)]
    assert "discard me" not in str(server.requests[1:]) and "discard me" not in str(transcript(a.h))
    # An HTTP rejection is a request, but not an accepted, metered model response.
    assert a.meta["model_calls"] == (2 if last == "rejected" else len(script))
    if last in ("rejected", "bad_summary"):
        note = anthropic_text("[harness] loaded your edited transcript.json (3 -> 4 items).")
        expected = edited + [{"role": "user", "content": [note]}]
        assert transcript(a.h) == expected
        resumed = mod.Agent(a.h)
        assert resumed.start() and resumed.items == expected and not resumed.edited_pending
        if last == "rejected":
            def exhausted_again():
                assert not resumed._compacting, "the same summary was already rejected"
                return {"status": "incomplete", "incomplete_details": {"reason": "context_window_exceeded"},
                        "output": [], "usage": {"input_tokens": 100}}
            resumed.call_model = exhausted_again
            assert resumed.run_turn(interactive=True)[0] == "context_full"
