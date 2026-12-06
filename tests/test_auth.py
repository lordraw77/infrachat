import json
import time

import pytest
from fastapi.testclient import TestClient


class FakeDirectory:
    """In-memory stand-in for the LDAP directory."""

    def __init__(self, directory):
        self.d = directory
        self.users = {"admin": {"username": "admin", "display_name": "Admin", "email": "", "password": "adminpass1"}}

    def install(self, monkeypatch):
        d = self.d
        monkeypatch.setenv("INFRACHAT_LDAP_URL", "ldap://fake:3890")
        monkeypatch.setattr(d, "authenticate", self.authenticate)
        monkeypatch.setattr(d, "get_user", self.get_user)
        monkeypatch.setattr(d, "list_users", lambda: [self._pub(u) for u in self.users.values()])
        monkeypatch.setattr(d, "create_user", self.create_user)
        monkeypatch.setattr(d, "update_user", self.update_user)
        monkeypatch.setattr(d, "delete_user", lambda n: self.users.pop(d.normalize_username(n)))
        monkeypatch.setattr(d, "set_password", self.set_password)
        monkeypatch.setattr(d, "test_connection", lambda: {"ok": True, "users": len(self.users)})

    @staticmethod
    def _pub(u):
        return {k: v for k, v in u.items() if k != "password"}

    def authenticate(self, name, password):
        u = self.users.get((name or "").lower())
        return self._pub(u) if u and password and u["password"] == password else None

    def get_user(self, name):
        u = self.users.get(self.d.normalize_username(name))
        return self._pub(u) if u else None

    def create_user(self, name, password, display_name="", email=""):
        name = self.d.normalize_username(name)
        self.d.check_password(password, name)
        if name in self.users:
            raise self.d.DirectoryError("this username is already taken", 409)
        self.users[name] = {"username": name, "display_name": display_name or name, "email": email, "password": password}
        return self._pub(self.users[name])

    def update_user(self, name, display_name=None, email=None):
        u = self.users[self.d.normalize_username(name)]
        if display_name is not None:
            u["display_name"] = display_name
        if email is not None:
            u["email"] = email
        return self._pub(u)

    def set_password(self, name, password):
        self.d.check_password(password, name)
        self.users[self.d.normalize_username(name)]["password"] = password


@pytest.fixture()
def auth(sv, monkeypatch):
    fake = FakeDirectory(sv.directory)
    fake.install(monkeypatch)
    sv.LOGIN_FAILS.hits.clear()
    sv.REGISTRATIONS.hits.clear()
    sv.S.owners.clear()
    sv.store.STORE.execute("DELETE FROM sessions")
    return fake


def new_client(sv):
    return TestClient(sv.app)


def register(c, name, password="password1", **extra):
    return c.post("/api/auth/register", json={"username": name, "password": password, **extra})


def audit_actions(sv, **flt):
    return [(i["category"], i["action"], i["status"]) for i in sv.store.STORE.audit_query(flt, 500)["items"]][::-1]


def test_api_needs_a_session(sv, auth):
    c = new_client(sv)
    assert c.get("/api/chats").status_code == 401
    assert c.get("/api/auth/config").json()["auth"] is True        # public
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/").status_code in (200, 503)                    # the page itself is public


def test_register_logs_you_in_and_cookie_is_httponly(sv, auth):
    c = new_client(sv)
    r = register(c, "Alice", display_name="Alice A", email="a@x.io")
    assert r.status_code == 200 and r.json()["user"]["username"] == "alice"
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert c.get("/api/auth/me").json()["user"]["display_name"] == "Alice A"
    assert c.get("/api/chats").status_code == 200


def test_registration_can_be_disabled(sv, auth, monkeypatch):
    monkeypatch.setenv("INFRACHAT_ALLOW_REGISTRATION", "0")
    assert register(new_client(sv), "bob").status_code == 403
    assert new_client(sv).get("/api/auth/config").json()["registration"] is False


def test_registration_validates_input(sv, auth):
    c = new_client(sv)
    assert register(c, "x").status_code == 400
    assert register(c, "Bad Name!").status_code == 400
    assert register(c, "carol", password="short").status_code == 400
    assert register(c, "carol").status_code == 200
    assert register(new_client(sv), "carol").status_code == 409


def test_login_logout_and_failures_are_audited(sv, auth):
    c = new_client(sv)
    assert c.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": ""}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": "adminpass1"}).status_code == 200
    assert c.get("/api/auth/me").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/auth/me").status_code == 401
    acts = audit_actions(sv, user="admin") + audit_actions(sv, q="admin")
    assert ("auth", "login", "failed") in acts and ("auth", "login", "ok") in acts and ("auth", "logout", "ok") in acts


def test_login_is_throttled(sv, auth):
    c = new_client(sv)
    for _ in range(5):
        assert c.post("/api/auth/login", json={"username": "admin", "password": "bad"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": "adminpass1"}).status_code == 429


def test_chats_are_private(sv, auth):
    a, b = new_client(sv), new_client(sv)
    register(a, "alice"), register(b, "bobby")
    sv.claim_chat("chat-a", "alice")
    sv.S.events["chat-a"] = [("user", {"text": "secret plan"})]
    sv.S.sessions["chat-a"] = []
    sv.save_chat("chat-a")
    assert [c["id"] for c in a.get("/api/chats").json()] == ["chat-a"]
    assert b.get("/api/chats").json() == []
    assert b.get("/api/chats/chat-a").status_code == 404
    assert b.delete("/api/chats/chat-a").status_code == 404
    assert b.post("/api/chat", json={"message": "hi", "session": "chat-a"}).status_code in (403, 503)
    assert a.get("/api/chats/chat-a").status_code == 200


def test_legacy_chats_go_to_the_first_user(sv, auth):
    sv.S.events["old"] = [("user", {"text": "from before"})]
    sv.S.sessions["old"] = []
    sv.S.owners.pop("old", None)
    sv.save_chat("old")                               # saved without an owner
    marker = sv.DATA_DIR / ".legacy_chats_adopted"
    marker.unlink(missing_ok=True)
    a, b = new_client(sv), new_client(sv)
    register(a, "first1")
    register(b, "second")
    assert "old" in [c["id"] for c in a.get("/api/chats").json()]
    assert b.get("/api/chats").json() == []


def test_password_change(sv, auth):
    a1, a2 = new_client(sv), new_client(sv)
    register(a1, "dave", "firstpass1")
    a2.post("/api/auth/login", json={"username": "dave", "password": "firstpass1"})
    assert a1.post("/api/auth/password", json={"current": "wrong", "new": "secondpass1"}).status_code in (400, 403)
    r = a1.post("/api/auth/password", json={"current": "firstpass1", "new": "secondpass1"})
    assert r.status_code == 200 and r.json()["other_sessions_closed"] == 1
    assert a1.get("/api/auth/me").status_code == 200       # this session stays
    assert a2.get("/api/auth/me").status_code == 401       # the others are closed
    assert auth.users["dave"]["password"] == "secondpass1"


def test_profile_update(sv, auth):
    c = new_client(sv)
    register(c, "erin")
    assert c.put("/api/auth/profile", json={"display_name": "Erin E", "email": "e@x.io"}).status_code == 200
    assert auth.users["erin"]["display_name"] == "Erin E"


def test_user_management(sv, auth):
    c = new_client(sv)
    register(c, "frank")
    r = c.post("/api/users", json={"username": "gina", "password": "ginapass1", "display_name": "Gina"})
    assert r.status_code == 200
    users = {u["username"]: u for u in c.get("/api/users").json()["users"]}
    assert users["frank"]["you"] and users["frank"]["online"] and not users["gina"]["online"]
    assert c.put("/api/users/gina", json={"display_name": "Gina G"}).status_code == 200
    assert c.post("/api/users/gina/password", json={"password": "newginapass"}).status_code == 200
    assert auth.users["gina"]["password"] == "newginapass"
    assert c.delete("/api/users/frank").status_code == 400          # not yourself
    assert c.delete("/api/users/admin").status_code == 400          # not the service account
    assert c.delete("/api/users/gina").status_code == 200 and "gina" not in auth.users


def test_audit_trail_is_detailed_filterable_and_exportable(sv, auth):
    c = new_client(sv)
    register(c, "hank")
    c.post("/api/users", json={"username": "ivy1", "password": "ivypass123"})
    c.put("/api/config/settings", json={"max_tool_rounds": "7"})
    items = c.get("/api/audit", params={"limit": 100}).json()["items"]
    cfgs = [i for i in items if i["category"] == "config" and i["action"] == "change"]
    assert cfgs and cfgs[0]["target"] == "INFRACHAT_MAX_TOOL_ROUNDS" and cfgs[0]["detail"]["new"] == "7"
    assert cfgs[0]["user"] == "hank" and cfgs[0]["ip"] and cfgs[0]["ua"] and cfgs[0]["session"]
    assert c.get("/api/audit", params={"category": "user"}).json()["total"] >= 1
    assert c.get("/api/audit", params={"q": "ivy1"}).json()["total"] >= 1
    assert c.get("/api/audit", params={"user": "nobody"}).json()["total"] == 0
    csv_ = c.get("/api/audit/export").text
    assert csv_.startswith("id,time_utc,user") and "INFRACHAT_MAX_TOOL_ROUNDS" in csv_
    assert isinstance(json.loads(c.get("/api/audit/export", params={"format": "json"}).text), list)
    assert "hank" in c.get("/api/audit/facets").json()["users"]
    assert ("audit", "export", "ok") in audit_actions(sv, category="audit")


def test_audit_never_stores_secrets(sv, auth):
    c = new_client(sv)
    register(c, "jack1", "jackpass123")
    c.put("/api/config/proxmox", json={"host": "pve.lan", "password": "hunter2hunter2", "image": "x/y:1"})
    dump = json.dumps(c.get("/api/audit", params={"limit": 500}).json())
    assert "hunter2hunter2" not in dump and "jackpass123" not in dump


def test_audit_is_append_only(sv, auth):
    sv.store.STORE.audit("system", "probe")
    for sql in ("DELETE FROM audit", "UPDATE audit SET user='x'"):
        with pytest.raises(Exception, match="append-only"):
            sv.store.STORE.execute(sql)


def test_turn_events_are_audited(sv, auth):
    meta = {"user": "kate1", "ip": "1.2.3.4", "ua": "t", "sid": "abc"}
    pending: dict = {}
    for ev, data in [("user", {"text": "restart vm 100"}), ("route", {"domains": ["proxmox"], "via": "heuristic"}),
                     ("tool_call", {"id": "1", "name": "vm_reboot", "args": {"vmid": 100, "password": "p"}}),
                     ("tool_result", {"id": "1", "name": "vm_reboot", "sec": 0.5, "result": "ok", "error": False}),
                     ("answer", {"text": "done"})]:
        sv._audit_turn_event(meta, "chat-z", ev, data, pending)
    rows = sv.store.STORE.audit_query({"chat": "chat-z"}, 50)["items"][::-1]
    assert [(r["category"], r["action"]) for r in rows] == [
        ("chat", "message"), ("chat", "route"), ("tool", "vm_reboot"), ("chat", "answer")]
    tool = rows[2]
    assert tool["detail"]["args"] == {"vmid": 100, "password": "••••••••"} and tool["duration_ms"] == 500
    assert all(r["user"] == "kate1" and r["chat"] == "chat-z" for r in rows)


def test_auth_settings_are_checked_before_they_stick(sv, auth, monkeypatch):
    c = new_client(sv)
    register(c, "liam1")
    def boom():
        raise sv.directory.DirectoryError("cannot reach it", 503)
    monkeypatch.setattr(sv.directory, "test_connection", boom)
    r = c.put("/api/config/auth", json={"url": "ldap://nowhere:1"})
    assert r.status_code == 400 and "not saved" in r.json()["error"]
    assert sv.os.environ["INFRACHAT_LDAP_URL"] == "ldap://fake:3890"      # rolled back
    assert c.put("/api/config/auth", json={"enabled": False}).status_code == 400   # needs confirmation
    assert c.put("/api/config/auth", json={"enabled": False, "confirm_disable": True}).status_code == 200
    assert new_client(sv).get("/api/chats").status_code == 200            # auth is off now


def test_concurrent_turns_but_exclusive_configuration(sv):
    g = sv.Gate()
    assert g.enter() and g.enter()                # two users chatting at once
    assert g.acquire() is False                   # configuration waits for them
    g.leave(); g.leave()
    assert g.acquire() is True
    assert g.enter() is False                     # and chats wait for the configuration
    g.release()
    assert g.enter()


def test_session_cookie_slides_with_use(sv, auth, monkeypatch):
    c = new_client(sv)
    register(c, "mona1")
    tok = c.cookies.get(sv.COOKIE)
    sv.store.STORE.execute("UPDATE sessions SET last_seen=last_seen-100")      # idle for a while
    r = c.get("/api/chats")
    assert r.status_code == 200 and tok in r.headers.get("set-cookie", "") and "Max-Age=43200" in r.headers["set-cookie"]


def test_session_length_is_configurable(sv, auth):
    c = new_client(sv)
    register(c, "nina1")
    assert c.put("/api/config/auth", json={"session_minutes": "120"}).status_code == 200
    assert sv.session_ttl() == 7200
    assert c.put("/api/config/auth", json={"session_minutes": "0"}).status_code == 400
    assert c.get("/api/config").json()["auth"]["session_minutes"] == 120
