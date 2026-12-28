"""Withdrawing a queued follow-up must preserve messages with identical text and their images."""
from __future__ import annotations

import base64

from freehand import session
import test_server as api

client = api.client


def test_withdraw_a_deferred_message_by_id_keeps_its_identical_neighbor(client):
    session.set_trust(client.hub.cwd, True)
    sid = client.request("/api/sessions", {})[1]["id"]
    c = client.hub.controller(sid)
    c.busy = True
    first, second = b"first picture", b"second picture"
    try:
        c.send("same", [("first.png", first)], mode="queue")
        c.send("same", [("second.png", second)], mode="queue")
        queued = c.state()["queued_messages"]
        status, data = client.request(f"/api/sessions/{sid}/unqueue", {"queue_id": queued[0]["id"]})
        assert status == 200, data
        assert c.deferred == [("same", [("second.png", second)])]
        assert c.state()["queued_messages"] == [queued[1]]
        assert c.queued == ["same"]
        assert client.request(f"/api/sessions/{sid}/unqueue", {"queue_id": queued[1]["id"]})[0] == 200
        assert c.deferred == [] and c.waiting == [] and c.queued == []
    finally:
        c.busy = False


def test_returned_images_keep_their_names_and_composer_order_even_with_duplicate_text(client, monkeypatch):
    session.set_trust(client.hub.cwd, True)
    c = client.hub.create(client.hub.cwd)
    monkeypatch.setattr(c, "turn", lambda text, images: False)
    c.busy = True
    for i, mode in enumerate(["queue", "steer", "queue", "steer"]):
        c.send("same", [(f"{i}.png", b"\x89PNG\r\n\x1a\n" + bytes([i]))], mode=mode)
    c.agent.queue_message("same")  # Shared output must not be withdrawn, even with the identical text.
    c.work("start", [])
    returned, = [e for e in c.buffer if e["type"] == "returned"]
    assert c.opening_history(True)["returned"] == [returned]
    assert returned["texts"] == ["same"] * 4
    assert [(i["name"], base64.b64decode(i["data"])[-1]) for i in returned["images"]] == [
        (f"{i}.png", i) for i in range(4)]
    assert c.agent.take_pending() == [("same", [])]


def test_shared_output_cannot_consume_a_browser_steer_with_the_same_text(client):
    session.set_trust(client.hub.cwd, True)
    c = client.hub.create(client.hub.cwd)
    c.busy = True
    try:
        c.agent.queue_message("same")
        c.send("same")
        entry, = c.waiting
        c.agent.steered(["same"])
        assert c.waiting == [entry]
        c.agent.queue_message("same")
        c.unqueue("same", entry["id"])
        assert not c.waiting and c.agent.take_queued() == [("same", [], "")]
    finally:
        c.busy = False
