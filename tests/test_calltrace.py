"""The call trace: every request rebuilt byte for byte, every attempt's outcome, and what each context edit cut."""
from __future__ import annotations

import json
import shlex
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from fakes import load_runtime, make_session, say, send_json, send_sse, stream_events
from freehand.runtime import calltrace
from test_runtime import serve


def reply(k, output):
    return {"id": f"resp{k}", "status": "completed", "model": "fake",
            "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + output,
            "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                      "output_tokens_details": {"reasoning_tokens": 5}}}


def test_requests_are_rebuilt_exactly_failures_kept_and_edits_name_what_they_cut(tmp_path):
    sent: list[bytes] = []
    # the interpreter and the file by their paths with forward slashes: what Git Bash on Windows also reads
    edit = (shlex.quote(Path(sys.executable).as_posix()) + " -c \"import json,sys; p=sys.argv[1]; "
            "d=json.load(open(p)); d['items']=d['items'][:1]; json.dump(d, open(p, 'w'))\" ")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            sent.append(self.rfile.read(int(self.headers["Content-Length"])))
            k = len(sent)
            if k == 1:
                return send_json(self, 503, {"error": {"message": "overloaded, try again"}})
            if k in (2, 3):                                    # look around, then cut the transcript to its first item
                cmd = "echo hello" if k == 2 else edit + shlex.quote((h / "transcript.json").as_posix())
                out = [{"type": "function_call", "id": f"fc{k}", "call_id": f"c{k}", "name": "bash",
                        "arguments": json.dumps({"command": cmd})}]
            else:
                out = [say("done " + "很长" * 3000)]
            send_sse(self, stream_events(reply(k, out)))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert not [p for p in h.rglob("*.jsonl") if p.name in ("blobs.jsonl", "requests.jsonl")]   # not where the model looks
    r = calltrace.Reader(calltrace.trace_dir(h))
    assert sorted(r.requests) == [1, 2, 3, 4] and len(sent) == 4
    for n in r.requests:                                       # exactly the bytes that went over the wire
        assert r.check(n) and json.dumps(r.body(n)).encode() == sent[n - 1]
    first = r.responses[1][0]
    assert not first["ok"] and first["status"] == 503 and "overloaded" in first["error"]
    assert r.requests[2]["keep"] == r.requests[2]["items"] and r.requests[2]["add"] == []   # the retry: same list
    assert r.output(4)[1]["content"][0]["text"] == "done " + "很长" * 3000      # nothing cut
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    (ed,) = r.edits
    assert ed["after"] == r.requests[4]["list"][:1] and not ed["added"]
    assert [r.blobs[h]["type"] for h in ed["removed"]] == ["reasoning", "function_call", "function_call_output"]
    assert "[harness] turn 1" in str(r.body(3)["input"][-1])  # current meter is not part of the edit
    assert all(x in r.blobs for x in ed["removed"])                                         # what was cut is kept
    cut = next(e for e in journal if e["kind"] == "transcript_edit")                        # and where it sat
    assert ed["before"] == ed["after"] + ed["removed"] and len(ed["before"]) == cut["items_before"]
    assert next(e for e in journal if e["kind"] == "model_call")["request"] == 2


def test_catching_up_after_an_unlocked_edit_keeps_an_interleaved_request(tmp_path, monkeypatch):
    writer, editor = calltrace.Trace(tmp_path), calltrace.Trace(tmp_path)
    first, second, third = ({"input": [{"content": text}]} for text in ("first", "中間", "last"))
    writer.request(first, "input", 1)
    editor.sync()

    open_path = Path.open
    pending = True

    def interleave(path, mode="r", *args, **kwargs):
        f = open_path(path, mode, *args, **kwargs)
        if path == tmp_path / "requests.jsonl" and mode.startswith("a") and pending:
            write = f.write

            def write_after_request(data):
                # switch_api can record an edit without holding the turn's session lock.
                nonlocal pending
                pending = False
                writer.request(second, "input", 2)
                return write(data)

            f.write = write_after_request
        return f

    monkeypatch.setattr(Path, "open", interleave)
    editor.edit(1, "between turns", first["input"], [])
    editor.sync()
    editor.request(third, "input", 3)

    reader = calltrace.Reader(tmp_path)
    assert list(reader.requests) == [1, 2, 3]
    assert [reader.body(n) for n in reader.requests] == [first, second, third]


def test_the_trace_command_lists_rebuilds_and_verifies(tmp_path, monkeypatch, capsys):
    from freehand import cli, session
    from freehand.runtime.agent import Agent
    from fakes import FakeResponses, call
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        a.submit("say hi")
    finally:
        srv.close()
    assert cli.main(["trace", d.name]) == 0
    out = capsys.readouterr().out
    assert "2 requests (0 failed)" in out and "ok · 1,000 in" in out
    assert calltrace.trace_dir(d) == session.sessions_dir().parent / "trace" / d.name and not (d / "log" / "trace").exists()
    assert cli.main(["trace", d.name, "--verify"]) == 0 and "2 of 2 requests rebuild exactly" in capsys.readouterr().out
    assert cli.main(["trace", d.name, "--request", "2"]) == 0
    assert json.loads(capsys.readouterr().out) == srv.requests[1]


def test_removing_a_session_removes_its_trace(tmp_path):
    from freehand import cli, session
    d = session.create(tmp_path, interactive=True)
    calltrace.Trace(calltrace.trace_dir(d)).put({"x": 1})
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists() and not calltrace.trace_dir(d).exists()


def test_removing_a_session_that_is_running_elsewhere_is_refused(tmp_path, capsys):
    from freehand import cli, session
    from freehand.runtime.agent import Agent
    d = session.create(tmp_path, interactive=True)
    trace = calltrace.trace_dir(d)
    calltrace.Trace(trace).put({"x": 1})
    with Agent(d)._session_lock():
        assert cli.main(["sessions", "rm", d.name, "-y"]) == 1
        assert "working in that session" in capsys.readouterr().err
        assert d.is_dir() and trace.is_dir()
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists() and not trace.exists()


def test_removing_a_session_without_confirmation_keeps_it(tmp_path, monkeypatch, capsys):
    import io
    from freehand import cli, session
    d = session.create(tmp_path, interactive=True)
    monkeypatch.setattr("sys.stdin", io.StringIO())
    assert cli.main(["sessions", "rm", d.name]) == 1
    assert "nothing was deleted" in capsys.readouterr().err
    assert d.is_dir()


@pytest.mark.parametrize("cut", ["inside the JSON", "inside a character", "then joined by an older version"])
def test_a_trace_cut_by_a_crash_is_continued_and_still_rebuilt(tmp_path, cut):
    body = {"model": "m", "input": [{"role": "user", "content": "你好，世界"}]}
    calltrace.Trace(tmp_path).request(body, "input", 1)
    blobs, requests = tmp_path / "blobs.jsonl", tmp_path / "requests.jsonl"
    lines = blobs.read_bytes().splitlines(keepends=True)
    item = next(line for line in lines if "你".encode() in line)
    at = item.index("你".encode()) + 1 if cut == "inside a character" else item.index(b'"v":') + 6
    rest = [line for line in lines if line is not item]
    if cut == "then joined by an older version":       # which appended the next record onto the cut line
        rest, tail = rest[:-1], item[:at] + rest[-1]
    else:
        tail = item[:at]
    blobs.write_bytes(b"".join(rest) + tail)            # the write a crash cut
    requests.write_bytes(requests.read_bytes() + b'{"n":2,"kind":"respo')
    damaged = blobs.read_bytes(), requests.read_bytes()

    resumed = calltrace.Trace(tmp_path)                 # a resumed session continues the record
    assert (blobs.read_bytes(), requests.read_bytes()) == damaged    # opening a session writes nothing
    n = resumed.request(body, "input", 2)
    resumed.response(n, True, output=[])
    reader = calltrace.Reader(tmp_path)
    assert reader.body(n) == body and reader.check(n)
    assert [rec["kind"] for rec in reader.responses[n]] == ["response"]


def test_takeover_after_another_writer_tore_a_record(tmp_path):
    live = calltrace.Trace(tmp_path)
    body = {"input": [{"content": "before"}]}
    live.request(body, "input", 1)
    second = calltrace.Trace(tmp_path)
    second.request({"input": [{"content": "other"}]}, "input", 2)
    for path in (live.requests, live.blobs):
        with path.open("ab") as f:
            f.write(b'{"value":"\xf0')
    live.sync()
    n = live.request({"input": [{"content": "after"}]}, "input", 3)
    reader = calltrace.Reader(tmp_path)
    assert n == 3 and all(reader.check(i) for i in (1, 2, 3))
    assert reader.body(1) == body


@pytest.mark.parametrize(
    ("before", "after", "removed", "added"),
    [("abaca", "a", "baca", ""), ("a", "abaca", "", "baca"), ("aba", "aab", "", "")],
    ids=["remove-duplicates", "add-duplicates", "reorder"],
)
def test_edit_records_net_item_occurrences_in_order(tmp_path, before, after, removed, added):
    trace = calltrace.Trace(tmp_path)
    trace.edit(1, "between turns", [{"role": "user", "content": x} for x in before],
               [{"role": "user", "content": x} for x in after])
    reader = calltrace.Reader(tmp_path)
    (edit,) = reader.edits
    for field, expected in (("removed", removed), ("added", added), ("before", before), ("after", after)):
        assert [reader.blobs[h]["content"] for h in edit[field]] == list(expected)
