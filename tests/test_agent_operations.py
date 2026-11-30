import asyncio
from unittest.mock import AsyncMock

import pytest

from volttron_installer.manage_instances import agent_management as agents

AGENT_ID = "12345678-1234-4234-8234-123456789abc"
INSTANCE = {"volttron_home": "/example/volttron"}


@pytest.mark.parametrize("action", ["start", "stop", "remove"])
def test_agent_actions_require_full_uuid(monkeypatch, action):
    run = AsyncMock(return_value=("ok", ""))
    monkeypatch.setattr(agents, "_run_instance_platform_env", run)
    operation = getattr(agents, f"{action}_agent")
    for value in ["12345678", "platform.driver", "*", "--force", ""]:
        with pytest.raises(agents.PlatformCommandError, match="full agent UUID"):
            asyncio.run(operation(INSTANCE, value))
    run.assert_not_awaited()

    assert asyncio.run(operation(INSTANCE, AGENT_ID)) == "ok"
    run.assert_awaited_once_with(INSTANCE, f"vctl {action} --uuid {AGENT_ID}", timeout=60)


def test_remove_reports_uuid_that_disappeared(monkeypatch):
    run = AsyncMock(return_value=("", f"remove: error: agent not found: {AGENT_ID}"))
    monkeypatch.setattr(agents, "_run_instance_platform_env", run)
    with pytest.raises(agents.PlatformCommandError, match="no longer installed"):
        asyncio.run(agents.remove_agent(INSTANCE, AGENT_ID))


def test_remote_list_can_use_ssh_without_vui(monkeypatch):
    remote = {**INSTANCE, "is_local": False, "name": "test", "host": "host.example.test"}
    status = '{"example.agent": {"agent_uuid": "' + AGENT_ID + '", "status": "running"}}'
    run = AsyncMock(return_value=(status, ""))
    monkeypatch.setattr(agents, "_run_instance_platform_env", run)

    [agent] = asyncio.run(agents.list_agents(remote))
    assert agent["uuid"] == AGENT_ID and agent["state"] == "running"
    run.assert_awaited_once_with(remote, "vctl --json status", timeout=5)


def test_cancelled_operation_holds_platform_lock_until_vctl_exits(monkeypatch):
    async def scenario():
        operation_started = asyncio.Event()
        operation_finishes = asyncio.Event()
        commands = []

        async def run(instance, command, timeout):
            commands.append(command)
            if command.startswith("vctl start"):
                operation_started.set()
                await operation_finishes.wait()
            return "{}", ""

        monkeypatch.setattr(agents, "_run_instance_platform_env", run)
        operation = asyncio.create_task(agents.start_agent(INSTANCE, AGENT_ID))
        await operation_started.wait()
        refresh = asyncio.create_task(agents.list_agents({**INSTANCE, "name": "another session"}))
        await asyncio.sleep(0)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        await asyncio.sleep(0)
        assert commands == [f"vctl start --uuid {AGENT_ID}"]

        operation_finishes.set()
        assert await refresh == []
        assert commands == [f"vctl start --uuid {AGENT_ID}", "vctl --json status"]

    asyncio.run(asyncio.wait_for(scenario(), timeout=2))
