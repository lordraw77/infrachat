import queue
import threading

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(sv):
    return TestClient(sv.app)


@pytest.fixture()
def running(sv):
    """A chat with a request in progress, as the worker thread leaves it."""
    turn = sv.Turn("local", threading.Event())
    sv.S.turns["run1"] = turn
    sv.S.events["run1"] = [("user", {"text": "restart nginx"}), ("route", {"domains": ["linux"]})]
    yield turn
    sv.S.turns.pop("run1", None)


def test_publish_tracks_the_live_text(sv, running):
    q, _ = running.subscribe()
    with running.mu:
        running.publish("token", {"text": "Hel"})
        running.publish("token", {"text": "lo"})
    assert running.live == "Hello"
    assert [q.get_nowait()[1]["text"] for _ in range(2)] == ["Hel", "lo"]
    with running.mu:
        running.publish("answer", {"text": "Hello"})
    assert running.live == ""          # it became a real event


def test_a_late_reader_gets_a_snapshot_and_then_only_new_events(sv, running):
    with running.mu:
        running.publish("token", {"text": "par"})
    q, snap = running.subscribe(lambda: (list(sv.S.events["run1"]), running.live))
    assert snap[1] == "par" and snap[0][0][0] == "user"
    with running.mu:
        running.publish("token", {"text": "tial"})
    assert q.get_nowait() == ("token", {"text": "tial"})   # nothing from before the snapshot is repeated
    running.finish()
    assert q.get_nowait() is None
    with pytest.raises(queue.Empty):
        q.get_nowait()


def test_unsubscribe_when_the_browser_goes_away(sv, running):
    q, _ = running.subscribe()
    running.unsubscribe(q)
    with running.mu:
        running.publish("token", {"text": "x"})
    assert q.empty()


def test_a_running_chat_can_be_opened_and_is_listed(client, running):
    r = client.get("/api/chats/run1").json()
    assert r["running"] is True and r["events"][0][0] == "user"
    listed = {c["id"]: c for c in client.get("/api/chats").json()}
    assert listed["run1"]["running"] is True and listed["run1"]["title"] == "restart nginx"


def test_attach_needs_a_running_request(client, running, sv):
    assert client.get("/api/chats/nothing-here/attach").status_code == 404
    assert client.get("/api/chats/bad id!/attach").status_code == 400


def test_attach_streams_snapshot_then_the_rest(client, running, sv):
    def finish():
        import time
        time.sleep(0.4)
        with running.mu:
            running.publish("answer", {"text": "done"})
        running.finish()
    threading.Thread(target=finish).start()
    r = client.get("/api/chats/run1/attach")
    assert r.status_code == 200
    body = r.text
    assert body.index("event: snapshot") < body.index("event: answer")
    assert "restart nginx" in body


def test_other_users_cannot_attach(sv, monkeypatch, running):
    monkeypatch.setenv("INFRACHAT_LDAP_URL", "ldap://fake:3890")
    running.user = "alice"
    c = TestClient(sv.app)
    sv.store.STORE.create_session("tok-bob", "bobby", 3600, "1.1.1.1", "t")
    c.cookies.set(sv.COOKIE, "tok-bob")
    assert c.get("/api/chats/run1/attach").status_code == 404
    assert c.get("/api/chats/run1").status_code == 404
    assert "run1" not in [x["id"] for x in c.get("/api/chats").json()]
