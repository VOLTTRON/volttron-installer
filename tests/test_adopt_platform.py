import asyncio
import json
import stat
from unittest.mock import AsyncMock

import pytest
import zmq

from volttron_installer import db, ssh_remote
from volttron_installer.deploy_platforms import bus_adapter
from volttron_installer.manage_instances import adopt_platform


CONFIG = """[volttron]
instance-name = campus-a
address = tcp://campus-a:22916
auth-enabled = true

[web]
web-secret-key = must-not-copy

[federation]
cache = true
lookup-url = https://lookup.example.test/registry
record-credential-file = secret-path-not-copied
"""


def test_import_and_check_drift_without_modifying_target(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_DIR", str(tmp_path / "db"))
    home = tmp_path / "platform"
    home.mkdir()
    config = home / "config"
    config.write_text(CONFIG)
    public = zmq.curve_keypair()[0].decode()
    other_public = zmq.curve_keypair()[0].decode()
    reader = AsyncMock(side_effect=[public, public, other_public])
    monkeypatch.setattr(bus_adapter, "read_public_credential", reader)

    async def run():
        record = await adopt_platform.adopt({"volttron_home": str(home), "venv": str(tmp_path / "venv")})
        assert config.read_text() == CONFIG
        assert await adopt_platform.check_drift(record) == (False, False)
        config.write_text(CONFIG.replace("cache = true", "cache = false"))
        assert await adopt_platform.check_drift(record) == (True, True)
        return record

    record = asyncio.run(run())
    destination = tmp_path / "db" / "campus-a.json"
    saved = destination.read_text()
    assert json.loads(saved) == record
    assert record["public_credential"] == public
    assert record["external_address"] == "tcp://campus-a:22916"
    assert record["adopted_config"]["federation"]["record-credential-file-configured"]
    assert "must-not-copy" not in saved and "secret-path-not-copied" not in saved
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_import_does_not_replace_existing_instance(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_DIR", str(tmp_path / "db"))
    existing = {"name": "campus-a", "deployment_method": "ansible"}
    db.save_instance(existing)
    monkeypatch.setattr(adopt_platform, "_read_snapshot", AsyncMock(return_value=(
        {"volttron": {"instance-name": "campus-a"}}, zmq.curve_keypair()[0].decode(),
    )))
    with pytest.raises(adopt_platform.AdoptionError, match="already recorded"):
        asyncio.run(adopt_platform.adopt({"volttron_home": "/home/target", "venv": "/home/venv"}))
    assert db.get_instances() == [existing]


@pytest.mark.parametrize("trusted", [True, False])
def test_remote_import_requires_a_verified_pin(tmp_path, monkeypatch, trusted):
    monkeypatch.setattr(db, "DB_DIR", str(tmp_path / "db"))
    pin = object()
    verify = AsyncMock(return_value=pin) if trusted else AsyncMock(
        side_effect=ssh_remote.SSHHostKeyError("Unknown SSH host key"),
    )
    read = AsyncMock(return_value=CONFIG)
    credential = AsyncMock(return_value=zmq.curve_keypair()[0].decode())
    monkeypatch.setattr(ssh_remote, "verify_host_key", verify)
    monkeypatch.setattr(ssh_remote, "read_text", read)
    monkeypatch.setattr(bus_adapter, "read_public_credential", credential)
    target = {
        "is_local": False, "host": "target", "ssh_username": "operator", "ssh_port": "2222",
        "volttron_home": "~/.volttron", "venv": "~/venv", "ssh_ignore_host_keys": True,
    }
    if not trusted:
        with pytest.raises(ssh_remote.SSHHostKeyError):
            asyncio.run(adopt_platform.adopt(target))
        read.assert_not_called()
        credential.assert_not_called()
        assert not db.get_instances()
    else:
        record = asyncio.run(adopt_platform.adopt(target))
        assert read.call_args.args[1] == "~/.volttron/config"
        assert read.call_args.args[0]["ssh_host_key_pin"] is pin
        assert credential.call_args.args[0]["ssh_host_key_pin"] is pin
        assert "ssh_host_key_pin" not in record
        assert "ssh_ignore_host_keys" not in verify.call_args.args[0]
        assert "ssh_ignore_host_keys" not in record


def test_snapshot_does_not_keep_sensitive_address_or_lookup():
    config = CONFIG.replace(
        "tcp://campus-a:22916", "tcp://campus-a:22916?secretkey=do-not-save",
    ).replace(
        "https://lookup.example.test/registry", "https://user:password@lookup.example.test/registry",
    )
    snapshot = adopt_platform._config_snapshot(config)
    assert "address" not in snapshot["volttron"]
    assert "lookup-url" not in snapshot["federation"]


def test_invalid_config_error_does_not_echo_file_contents():
    with pytest.raises(adopt_platform.AdoptionError, match="valid VOLTTRON config") as failure:
        adopt_platform._config_snapshot("private-key=do-not-print")
    assert "do-not-print" not in str(failure.value)


def test_imports_cannot_use_installer_managed_routes(monkeypatch):
    from fastapi import HTTPException
    from volttron_installer import app

    monkeypatch.setattr(db, "get_instances", lambda: [
        {"name": "imported", "deployment_method": "adopted"},
        {"name": "deployed", "deployment_method": "ansible"},
    ])
    assert any(route.path == "/instances/import" for route in app.app.routes)
    app._require_installer_managed("deployed")
    with pytest.raises(HTTPException) as failure:
        app._require_installer_managed("imported")
    assert failure.value.status_code == 404
