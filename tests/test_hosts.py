"""Per-host history built from the audit trail (1.13)."""
import json

import pytest
from fastapi.testclient import TestClient

import hosts


@pytest.fixture
def servers(monkeypatch):
    for i, (label, host, vmid) in enumerate([("vmpydev05", "10.0.0.5", "105"), ("vmpyprod01", "10.0.0.6", "")], 1):
        monkeypatch.setenv(f"UXMCP_SERVER_{i}_HOST", host)
        monkeypatch.setenv(f"UXMCP_SERVER_{i}_LABEL", label)
        if vmid:
            monkeypatch.setenv(f"UXMCP_SERVER_{i}_VMID", vmid)
    monkeypatch.delenv("UXMCP_SERVER_3_HOST", raising=False)


def test_hosts_of_a_call(servers):
    assert hosts.hosts_of({"server_id": 1}) == ["vmpydev05"]
    assert hosts.hosts_of({"server_ids": ["1", "2", "9"]}) == ["vmpydev05", "vmpyprod01", "server 9"]
    assert hosts.hosts_of({"node": "node1", "vmid": 105}) == ["node1", "vmpydev05"]
    assert hosts.hosts_of({"node": "node1", "vmid": 300}) == ["node1", "vmid 300"]


@pytest.mark.parametrize("tool,args,change", [
    ("execute_command", {"command": "rpm -qa | grep maven; mvn -v"}, False),
    ("execute_command", {"command": "df -h && free -m"}, False),
    ("execute_command", {"command": "dnf install -y maven"}, True),
    ("execute_command", {"command": "sudo systemctl restart nginx"}, True),
    ("execute_command", {"command": "echo 'x' > /etc/motd"}, True),
    ("execute_command", {"command": "ls 2>&1"}, False),
    ("execute_command", {"command": "sed -i 's/a/b/' /etc/x.conf"}, True),
    ("list_vms", {}, False), ("vm_reboot", {}, True), ("write_file", {}, True), ("tail_log", {}, False),
])
def test_change_detection(tool, args, change):
    assert hosts.is_change(tool, args) is change


def test_history_api_and_model_tool(sv, servers):
    st = sv.store.STORE
    calls = [({"server_id": 1, "command": "mvn -v"}, "check maven"),
             ({"server_id": 1, "command": "dnf install -y maven"}, "install maven"),
             ({"server_id": 2, "command": "lvextend -L+10G /dev/vg/root"}, "extend disk")]
    for args, why in calls:   # as recorded by the chat (`hosts` resolved at call time)
        st.audit("tool", "execute_command", user="alice", chat="c1", target="execute_command",
                 detail={"purpose": why, "args": args, "result": "ok", "hosts": hosts.hosts_of(args)})
    st.audit("tool", "execute_command", user="bob", detail={"args": {"server_id": 1, "command": "uptime"}})   # old entry
    c = TestClient(sv.app)
    h = c.get("/api/hosts/history?host=vmpydev05").json()
    assert [i["command"] for i in h["items"]] == ["uptime", "dnf install -y maven", "mvn -v"]
    assert [i["command"] for i in c.get("/api/hosts/history?host=10.0.0.5&changes=1").json()["items"]] == ["dnf install -y maven"]
    page = c.get("/api/hosts/history?host=vmpydev05&limit=2").json()
    assert len(page["items"]) == 2 and c.get(f"/api/hosts/history?host=vmpydev05&before={page['next']}").json()["items"][0]["command"] == "mvn -v"
    known = {x["name"]: x for x in c.get("/api/hosts").json()["hosts"]}
    assert known["vmpydev05"]["calls"] == 3 and known["vmpydev05"]["changes"] == 1 and known["vmpyprod01"]["changes"] == 1
    assert c.get("/api/hosts/history").status_code == 400
    out = json.loads(hosts.call_tool(st, {"host": "vmpyprod01"}))
    assert [x["command"] for x in out["calls"]] == ["lvextend -L+10G /dev/vg/root"] and out["calls"][0]["user"] == "alice"


@pytest.mark.parametrize("cmd,change", [("dnf list installed | grep java", False), ("apt list --installed", False),
                                        ("rpm -Uvh x.rpm", True), ("apt-get -y install curl", True),
                                        ("pip3 show requests", False), ("dpkg -l | grep nginx", False),
                                        ("apt update && apt list --upgradable 2>/dev/null", False),
                                        ("DEBIAN_FRONTEND=noninteractive apt upgrade -y -qq 2>&1 | tail -5", True),
                                        ("dnf update -y", True),
                                        ("pct list 2>/dev/null | awk 'NR>1 {print $1}'", False),
                                        ("cat x >/dev/null", False), ("echo 1 >> /etc/sysctl.conf", True)])
def test_package_managers(cmd, change):
    assert hosts.is_change("execute_command", {"command": cmd}) is change
