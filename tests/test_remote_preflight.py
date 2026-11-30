import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from volttron_installer import ssh_remote
from volttron_installer.deploy_platforms import preflight


def test_remote_target_normalizes_inputs():
    target = preflight.remote_target("  host.example.test  ", " operator ", " 2222 ", " ~/.ssh/test ", False)
    assert target["host"] == "host.example.test"
    assert target["ssh_username"] == "operator"
    assert target["ssh_port"] == 2222
    assert target["ssh_key_path"] == "~/.ssh/test"


@pytest.mark.parametrize("port", ["0", "-1", "65536", "not-a-port"])
def test_invalid_port_is_not_silently_replaced(port):
    with pytest.raises(ValueError, match="SSH port"):
        preflight.remote_target("host.example.test", "operator", port, "", False)


@pytest.mark.parametrize("name", ["../wrong", "a/b", "a b", "a.service", "-foo", ""])
def test_invalid_instance_names_are_rejected(name):
    with pytest.raises(ValueError, match="instance name"):
        preflight.validate_instance_name(name)


def test_host_key_failure_never_attempts_auth_or_mutation(monkeypatch):
    verify = AsyncMock(side_effect=ssh_remote.SSHHostKeyError("untrusted"))
    access = AsyncMock()
    install = AsyncMock()
    monkeypatch.setattr(ssh_remote, "verify_host_key", verify)
    monkeypatch.setattr(preflight, "check_key_access", access)
    monkeypatch.setattr(ssh_remote, "install_public_key", install)
    target = preflight.remote_target("host.example.test", "operator", 22, "", False)

    with pytest.raises(ssh_remote.SSHHostKeyError, match="untrusted"):
        asyncio.run(preflight.prepare_remote(target, "test", "test", Mock()))
    verify.assert_awaited_once()
    access.assert_not_awaited()
    install.assert_not_awaited()


def test_password_bootstrap_keeps_pin_and_reuses_generated_key(monkeypatch, tmp_path):
    key = tmp_path / "new-key"
    pin = object()
    sudo = AsyncMock(side_effect=[False, True])
    install_key = AsyncMock()
    configure_sudo = AsyncMock()

    def create_key(requested):
        assert requested == str(key)
        key.touch()
        return str(key), "fake-public-key"

    async def connect(target):
        assert target["ssh_key_path"] == str(key)
        assert target["ssh_host_key_pin"] is pin

    monkeypatch.setattr(ssh_remote, "verify_host_key", AsyncMock(return_value=pin))
    monkeypatch.setattr(ssh_remote, "test_connection", connect)
    monkeypatch.setattr(ssh_remote, "ensure_local_key_pair", create_key)
    monkeypatch.setattr(ssh_remote, "install_public_key", install_key)
    monkeypatch.setattr(ssh_remote, "ensure_passwordless_sudo", configure_sudo)
    monkeypatch.setattr(preflight, "check_sudo", sudo)

    target = preflight.remote_target("host.example.test", "operator", 22, str(key), False)
    asyncio.run(preflight.prepare_remote(target, "ssh-test", "sudo-test", Mock()))

    assert install_key.call_args.args == (
        {**target, "ssh_key_path": "", "ssh_password": "ssh-test"}, "fake-public-key",
    )
    assert configure_sudo.call_args.args == ({**target, "ssh_password": "sudo-test"},)
    assert sudo.await_count == 2
    assert "ssh_password" not in target


def test_sudo_connection_error_does_not_attempt_sudo_bootstrap(monkeypatch):
    target = preflight.remote_target("host.example.test", "operator", 22, "", True)
    pin = AsyncMock()
    change = AsyncMock()
    monkeypatch.setattr(ssh_remote, "verify_host_key", pin)
    monkeypatch.setattr(preflight, "check_key_access", AsyncMock())
    monkeypatch.setattr(ssh_remote, "run", AsyncMock(side_effect=ssh_remote.SSHCommandError("disconnected")))
    monkeypatch.setattr(ssh_remote, "ensure_passwordless_sudo", change)

    with pytest.raises(ssh_remote.SSHCommandError, match="disconnected"):
        asyncio.run(preflight.prepare_remote(target, "test", "test", Mock()))
    pin.assert_not_awaited()
    change.assert_not_awaited()
