"""LDAP directory access: authentication, user listing and user management.

Works with any LDAP server for authentication, listing, creating users and changing passwords.
Editing and deleting users uses plain LDAP operations, except with the bundled lldap server
(INFRACHAT_LDAP_FLAVOR=lldap, the default) which only supports those through its GraphQL API.
Settings are read from the environment on every call, so the configuration page applies at once."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Optional

from ldap3 import MODIFY_REPLACE, NONE, Connection, Server
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128


class DirectoryError(Exception):
    """A problem to show to the user (bad input, unknown user, directory unreachable...)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def enabled() -> bool:
    """Authentication is on when an LDAP URL is configured, unless INFRACHAT_AUTH=off."""
    return bool(_env("INFRACHAT_LDAP_URL")) and _env("INFRACHAT_AUTH", "ldap").lower() not in ("off", "0", "false", "no")


def service_username() -> str:
    """The account InfraChat uses to talk to the directory (shown in the user list, protected)."""
    return bind_dn().split(",")[0].split("=", 1)[-1].lower()


def base_dn() -> str:
    return _env("INFRACHAT_LDAP_BASE_DN", "dc=infrachat,dc=local")


def users_dn() -> str:
    return _env("INFRACHAT_LDAP_USERS_DN", f"ou=people,{base_dn()}")


def bind_dn() -> str:
    return _env("INFRACHAT_LDAP_BIND_DN", f"uid=admin,{users_dn()}")


def flavor() -> str:
    return "generic" if _env("INFRACHAT_LDAP_FLAVOR", "lldap").lower() == "generic" else "lldap"


def user_dn(username: str) -> str:
    return f"uid={username},{users_dn()}"


def normalize_username(raw: str) -> str:
    name = (raw or "").strip().lower()
    if not USERNAME_RE.match(name):
        raise DirectoryError("username must be 2-32 characters: letters, digits, dot, dash or underscore, "
                             "starting with a letter or a digit")
    return name


def check_password(password: str, username: str = "") -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise DirectoryError(f"password must be at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise DirectoryError(f"password must be at most {MAX_PASSWORD} characters")
    if username and password.lower() == username.lower():
        raise DirectoryError("password cannot be the same as the username")


def _clean_text(value: Optional[str], field: str, limit: int = 100) -> str:
    v = (value or "").strip()
    if len(v) > limit or any(ord(c) < 32 for c in v):
        raise DirectoryError(f"invalid {field}")
    return v


def _check_email(email: str) -> str:
    email = _clean_text(email, "email", 200)
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise DirectoryError("invalid email address")
    return email


def _server() -> Server:
    url = _env("INFRACHAT_LDAP_URL")
    return Server(url, get_info=NONE, connect_timeout=5, use_ssl=url.lower().startswith("ldaps://"))


def _connection(user: Optional[str] = None, password: Optional[str] = None) -> Connection:
    return Connection(_server(), user=user, password=password, receive_timeout=10, raise_exceptions=False)


def _admin() -> Connection:
    conn = _connection(bind_dn(), _env("INFRACHAT_LDAP_BIND_PASSWORD"))
    try:
        ok = conn.bind()
    except LDAPException as exc:
        raise DirectoryError(f"directory unavailable: {exc}", 503) from exc
    if not ok:
        raise DirectoryError("directory rejected the service account (check the bind DN and password)", 503)
    return conn


def _to_user(entry: dict) -> dict:
    def one(key: str) -> str:
        v = entry.get(key) or entry.get(key.lower()) or ""
        return str(v[0] if isinstance(v, list) and v else v)
    return {"username": one("uid").lower(), "display_name": one("cn") or one("displayName") or one("uid"),
            "email": one("mail"), "created": one("createTimestamp")}


_ATTRS = ["uid", "cn", "displayName", "mail", "createTimestamp"]


def _search(conn: Connection, flt: str) -> list[dict]:
    if not conn.search(users_dn(), flt, attributes=_ATTRS):
        return []
    return [_to_user(dict(e["attributes"])) for e in conn.response if e.get("type") == "searchResEntry"]


def list_users() -> list[dict]:
    conn = _admin()
    try:
        return sorted(_search(conn, "(objectClass=person)"), key=lambda u: u["username"])
    finally:
        conn.unbind()


def get_user(username: str) -> Optional[dict]:
    username = normalize_username(username)
    conn = _admin()
    try:
        found = _search(conn, f"(uid={escape_filter_chars(username)})")
        return found[0] if found else None
    finally:
        conn.unbind()


def authenticate(username: str, password: str) -> Optional[dict]:
    """The user's record if the credentials are valid, None if they are not.
    Raises DirectoryError when the directory itself cannot be used."""
    try:
        name = normalize_username(username)
    except DirectoryError:
        return None
    if not password or len(password) > 1024:  # an empty password would be an *anonymous* bind: always refuse
        return None
    user = get_user(name)
    if user is None:
        return None
    conn = _connection(user_dn(name), password)
    try:
        return user if conn.bind() else None
    except LDAPException as exc:
        raise DirectoryError(f"directory unavailable: {exc}", 503) from exc
    finally:
        conn.unbind()


def create_user(username: str, password: str, display_name: str = "", email: str = "") -> dict:
    username = normalize_username(username)
    check_password(password, username)
    display_name = _clean_text(display_name, "display name") or username
    email = _check_email(email)
    conn = _admin()
    try:
        if _search(conn, f"(uid={escape_filter_chars(username)})"):
            raise DirectoryError("this username is already taken", 409)
        attrs = {"uid": username, "cn": display_name, "sn": display_name.split()[-1] if display_name else username,
                 "givenName": display_name.split()[0] if display_name else username}
        if email:
            attrs["mail"] = email
        if not conn.add(user_dn(username), ["inetOrgPerson"], attrs):
            raise DirectoryError(f"directory refused to create the user: {conn.result.get('description')} "
                                 f"{conn.result.get('message', '')}".strip(), 400)
        _set_password(conn, username, password)
        return {"username": username, "display_name": display_name, "email": email}
    finally:
        conn.unbind()


def _set_password(conn: Connection, username: str, password: str) -> None:
    if not conn.extend.standard.modify_password(user_dn(username), None, password):
        raise DirectoryError(f"directory refused to set the password: {conn.result.get('description')} "
                             f"{conn.result.get('message', '')}".strip(), 400)


def set_password(username: str, password: str) -> None:
    username = normalize_username(username)
    check_password(password, username)
    conn = _admin()
    try:
        if not _search(conn, f"(uid={escape_filter_chars(username)})"):
            raise DirectoryError("user not found", 404)
        _set_password(conn, username, password)
    finally:
        conn.unbind()


def change_password(username: str, old: str, new: str) -> None:
    if authenticate(username, old) is None:
        raise DirectoryError("the current password is wrong", 403)
    set_password(username, new)


# ── lldap GraphQL (edit / delete) ────────────────────────────────────────────────────
def _graphql(query: str, variables: dict) -> dict:
    root = _env("INFRACHAT_LLDAP_URL", "http://lldap:17170").rstrip("/")
    admin_user = service_username()

    def post(path: str, body: dict, token: str = "") -> dict:
        req = urllib.request.Request(root + path, json.dumps(body).encode(), {
            "Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    try:
        token = post("/auth/simple/login", {"username": admin_user, "password": _env("INFRACHAT_LDAP_BIND_PASSWORD")})["token"]
        out = post("/api/graphql", {"query": query, "variables": variables}, token)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        raise DirectoryError(f"lldap API unavailable: {exc}", 503) from exc
    if out.get("errors"):
        raise DirectoryError("lldap: " + "; ".join(e.get("message", "error") for e in out["errors"]), 400)
    return out.get("data") or {}


def update_user(username: str, display_name: Optional[str] = None, email: Optional[str] = None) -> dict:
    username = normalize_username(username)
    current = get_user(username)
    if current is None:
        raise DirectoryError("user not found", 404)
    name = _clean_text(display_name, "display name") if display_name is not None else current["display_name"]
    mail = _check_email(email) if email is not None else current["email"]
    name = name or username
    if flavor() == "lldap":
        _graphql("mutation($u: UpdateUserInput!){updateUser(user:$u){ok}}",
                 {"u": {"id": username, "displayName": name, **({"email": mail} if mail else {})}})
    else:
        conn = _admin()
        try:
            ch = {"cn": [(MODIFY_REPLACE, [name])]}
            if mail:
                ch["mail"] = [(MODIFY_REPLACE, [mail])]
            if not conn.modify(user_dn(username), ch):
                raise DirectoryError(f"directory refused the change: {conn.result.get('description')}", 400)
        finally:
            conn.unbind()
    return {"username": username, "display_name": name, "email": mail}


def delete_user(username: str) -> None:
    username = normalize_username(username)
    if get_user(username) is None:
        raise DirectoryError("user not found", 404)
    if flavor() == "lldap":
        _graphql("mutation($id: String!){deleteUser(userId:$id){ok}}", {"id": username})
    else:
        conn = _admin()
        try:
            if not conn.delete(user_dn(username)):
                raise DirectoryError(f"directory refused the deletion: {conn.result.get('description')}", 400)
        finally:
            conn.unbind()


def test_connection() -> dict:
    conn = _admin()
    try:
        n = len(_search(conn, "(objectClass=person)"))
    finally:
        conn.unbind()
    return {"ok": True, "users": n, "flavor": flavor(), "users_dn": users_dn()}
