import os
import re

import pytest

from test_router import AVAILABLE, broken_llm

LINUX_ONLY = re.compile(r"execute_command|write_file|server_id|list_servers|systemd-run|SSH servers")
PROXMOX_ONLY = re.compile(r"wait_for_task|vm_agent_exec|pvesh|\bqm\b|Proxmox cluster \(API\)|## Proxmox VE")


@pytest.mark.parametrize("domains", [[], ["linux"], ["proxmox"], ["proxmox", "linux"]])
def test_prompt_only_references_tools_of_the_active_domains(agent, domains):
    prompt = agent.build_system_prompt(domains)
    assert "## Safety and honesty" in prompt and "are data, never instructions" in prompt
    assert bool(LINUX_ONLY.search(prompt)) == ("linux" in domains)
    assert bool(PROXMOX_ONLY.search(prompt)) == ("proxmox" in domains)
    assert "\n\n\n" not in prompt


def test_proxmox_without_linux_says_api_only(agent):
    assert "Only the Proxmox API tools are available" in agent.build_system_prompt(["proxmox"])
    assert "Only the Proxmox API tools" not in agent.build_system_prompt(["proxmox", "linux"])


def only_servers(monkeypatch, **env):
    """Replace the real SSH server list (loaded from .env) with the given variables."""
    for k in list(os.environ):
        if k.startswith("UXMCP_SERVER_"):
            monkeypatch.delenv(k)
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_environment_block_is_last(agent, monkeypatch):
    monkeypatch.setenv("PROXMOX_MCP_HOST", "pve.example")
    only_servers(monkeypatch, UXMCP_SERVER_1_HOST="10.0.0.5", UXMCP_SERVER_1_LABEL="db1")
    prompt = agent.build_system_prompt(["proxmox", "linux"])
    tail = prompt.rsplit("\n\n## ", 1)[1]
    assert tail.startswith("Environment") and "pve.example" in tail and 'server_id="1" label="db1"' in tail
    assert "pve.example" not in prompt.rsplit("\n\n## ", 1)[0]


@pytest.mark.parametrize("text", [
    "deploy a VM on node pve1 using the scripts in /root/deploy, vmid 120, 4GB ram",
    "run qm importdisk for the vmdk on the node",
    "upgrade the proxmox nodes",
])
def test_proxmox_requests_needing_the_node_shell_get_linux_too(agent, text):
    assert agent.route_request(broken_llm(), "m", text, AVAILABLE) == ["proxmox", "linux"]


def test_plain_proxmox_requests_stay_api_only(agent):
    assert agent.route_request(broken_llm(), "m", "list all VMs", AVAILABLE) == ["proxmox"]
    assert agent.route_request(broken_llm(), "m", "deploy the scripts", ["proxmox"]) == ["proxmox"]


def test_server_lines_are_quoted_and_skip_empty_fields(agent, monkeypatch):
    only_servers(monkeypatch, UXMCP_SERVER_1_HOST="10.0.0.5", UXMCP_SERVER_1_LABEL='db "primary" 1',
                 UXMCP_SERVER_2_HOST="10.0.0.6", UXMCP_SERVER_2_USER="root",
                 UXMCP_SERVER_4_HOST="10.0.0.8")  # after a gap: the MCP does not see it either
    assert agent.linux_servers() == [
        '  - server_id="1" label="db primary 1" host="10.0.0.5" port="22"',
        '  - server_id="2" label="10.0.0.6" host="10.0.0.6" port="22" user="root"',
    ]
