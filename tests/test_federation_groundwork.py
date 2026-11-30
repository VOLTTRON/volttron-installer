import asyncio
import configparser
import json
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml
import zmq

from volttron_installer import ssh_remote
from volttron_installer.deploy_platforms import ansible_deploy, bus_adapter, target_identity
from volttron_installer.deploy_platforms.platform_config import (
    build_platform_config,
    render_ini,
    write_private_config,
)


EXPECTED = {
    "instance-name": "campus-a",
    "auth-enabled": "True",
    "server-messagebus-id": "vip.server",
    "agent-monitor-frequency": "600",
}


@pytest.mark.parametrize("web_enabled", [True, False])
def test_direct_standalone_config_omits_federation(tmp_path, web_enabled):
    sections = build_platform_config(
        "campus-a", web_enabled=web_enabled, web_bind_address="http://localhost:8443",
        web_secret="dummy-secret",
    )
    destination = tmp_path / "config"
    destination.write_text("old")
    write_private_config(destination, render_ini(sections))
    config = configparser.ConfigParser(interpolation=None)
    config.read(destination)
    assert dict(config["volttron"]) == EXPECTED
    assert config.sections() == (["volttron", "web"] if web_enabled else ["volttron"])
    if web_enabled:
        assert dict(config["web"]) == {
            "bind-web-address": "http://localhost:8443", "web-secret-key": "dummy-secret",
        }
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("web_enabled,tls", [(False, False), (True, False), (True, True)])
def test_ansible_payload_separates_ini_sections_from_web_setup(web_enabled, tls):
    payload = ansible_deploy._platform_config(
        instance_name="campus-a", web_enabled=web_enabled, web_bind_address="http://localhost:8443",
        web_secret="dummy-secret", web_admin_user="user", web_admin_password="password",
        web_ssl_cert="/cert" if tls else "", web_ssl_key="/key" if tls else "",
    )
    sections = payload["config"]
    assert set(sections) == ({"volttron", "web"} if web_enabled else {"volttron"})
    assert {k: str(v) for k, v in sections["volttron"].items()} == EXPECTED | {"messagebus": "zmq"}
    assert payload["agents"] == {}
    expected_setup = {"enabled": web_enabled}
    if web_enabled:
        expected_setup.update({
            "admin-user": "user", "admin-password": "password", "admin-groups": ["admin", "vui"],
        })
        expected_web = {
            "bind-web-address": "https://localhost:8443" if tls else "http://localhost:8443",
            "web-secret-key": "dummy-secret",
        }
        if tls:
            expected_web.update({"web-ssl-cert": "/cert", "web-ssl-key": "/key"})
        assert sections["web"] == expected_web
    assert payload["web_setup"] == expected_setup


def test_ansible_rejects_collection_without_sectioned_installer(monkeypatch):
    monkeypatch.setattr(ansible_deploy, "_find_executable", lambda name: name)
    runner = AsyncMock(side_effect=[
        ("", ""), ("", ""), ansible_deploy.AnsibleDeployError("playbook not found"),
    ])
    monkeypatch.setattr(ansible_deploy, "_run_command", runner)
    with pytest.raises(ansible_deploy.AnsibleDeployError, match="updated volttron-ansible checkout"):
        asyncio.run(ansible_deploy.ensure_ansible_ready())
    assert runner.call_args.args[0] == [
        "ansible-playbook", "--syntax-check", ansible_deploy.ANSIBLE_INSTALL_PLAYBOOK,
    ]


def test_peer_address_and_record():
    assert bus_adapter.validate_external_address(None, connect=False) is None
    assert bus_adapter.validate_external_address("tcp://server:22916") is None
    assert bus_adapter.validate_external_address("tcp://[::1]:22916", spans_hosts=False) is None
    for address in (
        None, "http://a:80", "tcp://a:0", "tcp://a:65536", "tcp://a:22/",
        "tcp://127.0.0.1:22", "tcp://[::ffff:127.0.0.1]:22", "tcp://0.0.0.0:22",
    ):
        assert bus_adapter.validate_external_address(address)
    assert bus_adapter.render_peer_record({"name": "peer", "public_credential": "key"}, connect=False) == {
        "id": "peer", "connect": False, "credential_type": "zmq-curve",
        "public_credentials": "key", "group": "default",
    }


def test_public_key_parser_rejects_secrets_and_normalizes_format():
    import base64
    from zmq.utils import z85

    public, secret = (key.decode() for key in zmq.curve_keypair())
    canonical = base64.urlsafe_b64encode(z85.decode(public)).decode().rstrip("=")
    assert bus_adapter.parse_public_key(f"publickey: {public}\n") == public
    assert bus_adapter.same_public_key(public, canonical)
    for output in (f"{public}\nsecretkey: {secret}", "ERROR: not running", "#" * 40):
        with pytest.raises(bus_adapter.PlatformIdentityError) as failure:
            bus_adapter.parse_public_key(output)
        assert secret not in str(failure.value)


def test_native_key_provision_and_reuse(tmp_path):
    pytest.importorskip("volttron.auth.zap.credentials_creator")
    instance = {"is_local": True, "venv": sys.prefix, "volttron_home": str(tmp_path)}
    credential = asyncio.run(bus_adapter.provision_identity(instance))
    path = tmp_path / "credentials_store" / "platform.json"
    original = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(original)["publickey"] == credential
    assert asyncio.run(bus_adapter.provision_identity(instance)) == credential
    assert path.read_bytes() == original

    invalid = b'{"secretkey": "must-not-leak"}'
    path.write_bytes(invalid)
    with pytest.raises(bus_adapter.PlatformIdentityError) as failure:
        asyncio.run(bus_adapter.provision_identity(instance))
    assert path.read_bytes() == invalid
    result = subprocess.run(
        [sys.executable, target_identity.__file__, str(tmp_path)], capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert b"must-not-leak" not in result.stdout + result.stderr
    assert "must-not-leak" not in str(failure.value)


@pytest.fixture
def deployment():
    return {
        "instance_name": "test", "is_local": True, "host": "localhost", "username": "",
        "ssh_port": 22, "ssh_key_path": "", "ignore_host_keys": False,
        "volttron_home": "~/.test", "volttron_venv": "~/test.venv",
        "web_enabled": False, "web_bind_address": "http://127.0.0.1:8443",
        "extra_packages": [],
    }


@pytest.mark.parametrize("state", ["match", "different", "unavailable", "skip", "malformed"])
def test_deploy_identity_lifecycle(monkeypatch, tmp_path, deployment, state):
    if state == "skip":
        deployment.update(is_local=False, host="remote", username="operator", ignore_host_keys=True)
    monkeypatch.setattr(ansible_deploy, "ANSIBLE_ROOT", tmp_path)
    monkeypatch.setattr(ansible_deploy, "ensure_ansible_ready", AsyncMock())
    monkeypatch.setattr(ansible_deploy, "_should_bootstrap_python", lambda **_: False)
    events = []
    expected = zmq.curve_keypair()[0].decode()

    async def playbook(inventory, name, alias, **kwargs):
        events.append(Path(name).name)

    async def provision(target):
        events.append("provision")
        assert target["volttron_home"] == deployment["volttron_home"]
        if state == "malformed":
            raise bus_adapter.PlatformIdentityError("Bad key")
        return expected

    async def read(target):
        events.append("read")
        if state == "unavailable":
            raise bus_adapter.PlatformIdentityError("No servercred")
        return expected if state == "match" else zmq.curve_keypair()[0].decode()

    monkeypatch.setattr(ansible_deploy, "_run_playbook", playbook)
    monkeypatch.setattr(bus_adapter, "provision_identity", provision)
    monkeypatch.setattr(bus_adapter, "read_public_credential", read)
    if state == "malformed":
        with pytest.raises(bus_adapter.PlatformIdentityError):
            asyncio.run(ansible_deploy.deploy_with_ansible(**deployment))
        assert "volttron.deployment.run_platforms" not in events
        return
    result = asyncio.run(ansible_deploy.deploy_with_ansible(**deployment))
    if state == "skip":
        assert "read" not in events and "provision" not in events
    else:
        assert events[-4:] == ["validate_platform_venv.yml", "provision", "volttron.deployment.run_platforms", "read"]
    assert result.public_credential == (expected if state == "match" else None)
    assert bool(result.identity_warning) == (state != "match")


def test_unverified_remote_does_not_run_ansible(monkeypatch, deployment):
    deployment.update(is_local=False, host="remote", username="operator")
    monkeypatch.setattr(ssh_remote, "verify_host_key", AsyncMock(side_effect=ssh_remote.SSHHostKeyError("Unknown host")))
    ensure = AsyncMock()
    monkeypatch.setattr(ansible_deploy, "ensure_ansible_ready", ensure)
    with pytest.raises(ssh_remote.SSHHostKeyError):
        asyncio.run(ansible_deploy.deploy_with_ansible(**deployment))
    ensure.assert_not_called()


@pytest.mark.parametrize("key_status", ["unknown", "changed", "trusted"])
def test_verify_before_ssh_authentication(tmp_path, monkeypatch, key_status):
    import paramiko

    lookup = "[target]:2222"
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    trusted = paramiko.RSAKey.generate(1024)
    offered = paramiko.RSAKey.generate(1024) if key_status == "changed" else trusted
    if key_status != "unknown":
        (ssh_dir / "known_hosts").write_text(f"{lookup} ssh-rsa {trusted.get_base64()}\n")
    monkeypatch.setattr(ssh_remote.Path, "home", lambda: tmp_path)
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=None)
    transport = Mock()
    transport.__enter__ = Mock(return_value=transport)
    transport.__exit__ = Mock(return_value=None)
    transport.get_security_options().key_types = ("ssh-ed25519", "rsa-sha2-512")
    transport.get_remote_server_key.return_value = offered
    create = Mock(return_value=connection)
    monkeypatch.setattr(ssh_remote.socket, "create_connection", create)
    monkeypatch.setattr(paramiko, "Transport", lambda _: transport)
    instance = {"host": "target", "ssh_port": 2222, "ssh_username": "operator"}
    if key_status == "trusted":
        pin = asyncio.run(ssh_remote.verify_host_key(instance))
        assert pin.known_hosts_line() == f"{lookup} ssh-rsa {trusted.get_base64()}\n"
        assert transport.get_security_options().key_types == ("rsa-sha2-512",)
    else:
        with pytest.raises(ssh_remote.SSHHostKeyError, match=key_status.title() if key_status == "unknown" else "changed"):
            asyncio.run(ssh_remote.verify_host_key(instance))
        if key_status == "unknown":
            create.assert_not_called()
    transport.auth_password.assert_not_called()


def test_ansible_pin_requires_strict_checking(monkeypatch, tmp_path, deployment):
    import paramiko

    monkeypatch.setattr(ansible_deploy, "ANSIBLE_ROOT", tmp_path / "path with spaces")
    deployment.update(is_local=False, host="target", username="operator", ssh_port=2222)
    args = {k: v for k, v in deployment.items() if k != "extra_packages"}
    pin = ssh_remote.SSHHostKeyPin("[target]:2222", paramiko.RSAKey.generate(1024))
    inventory, _, alias, _ = ansible_deploy.prepare_ansible_files(**args, host_key_pin=pin)
    host = yaml.safe_load(inventory.read_text())["all"]["hosts"][alias]
    ssh_args = shlex.split(host["ansible_ssh_common_args"])
    assert "StrictHostKeyChecking=yes" in ssh_args
    assert "ControlPath=none" in host["ansible_ssh_args"]
    assert f'UserKnownHostsFile="{inventory.parent / "known_hosts"}"' in ssh_args
    assert (inventory.parent / "known_hosts").read_text() == pin.known_hosts_line()

    runner = AsyncMock(return_value=("", ""))
    monkeypatch.setattr(ansible_deploy, "_run_command", runner)
    monkeypatch.setenv("ANSIBLE_HOST_KEY_CHECKING", "False")
    asyncio.run(ansible_deploy._run_playbook(inventory, "play", alias))
    assert runner.call_args.kwargs["env"]["ANSIBLE_HOST_KEY_CHECKING"] == "True"


@pytest.mark.parametrize("ignore_host_keys", [False, True])
def test_paramiko_preflight_uses_known_hosts_unless_explicitly_disabled(monkeypatch, ignore_host_keys):
    import paramiko

    client = Mock()
    client.load_system_host_keys.side_effect = lambda: setattr(
        client.connect, "side_effect", paramiko.BadHostKeyException("target", None, None),
    )
    monkeypatch.setattr(paramiko, "SSHClient", lambda: client)
    credentials = ssh_remote.SSHCredentials("target", "operator", ignore_host_keys=ignore_host_keys)
    if ignore_host_keys:
        assert ssh_remote._connect(credentials) is client
        client.load_system_host_keys.assert_not_called()
        assert isinstance(client.set_missing_host_key_policy.call_args.args[0], paramiko.AutoAddPolicy)
    else:
        with pytest.raises(ssh_remote.SSHHostKeyError, match="changed"):
            ssh_remote._connect(credentials)
        client.load_system_host_keys.assert_called_once()
        assert isinstance(client.set_missing_host_key_policy.call_args.args[0], paramiko.RejectPolicy)
    client.connect.assert_called_once()


def test_ansible_lab_opt_out_does_not_consult_or_update_known_hosts(deployment):
    args = {
        **deployment, "is_local": False, "host": "target", "username": "operator",
        "ignore_host_keys": True, "http_proxy": "", "https_proxy": "",
        "python_interpreter": "python3", "web_secret": "", "host_alias": "target",
    }
    args.pop("instance_name")
    args.pop("extra_packages")
    host = ansible_deploy._inventory_host_vars(**args)
    options = host["ansible_ssh_common_args"]
    for option in (
        "StrictHostKeyChecking=no", "UserKnownHostsFile=/dev/null",
        "GlobalKnownHostsFile=none", "KnownHostsCommand=none",
        "UpdateHostKeys=no", "VerifyHostKeyDNS=no",
    ):
        assert f"-o {option}" in options


def test_remote_config_stages_private_before_replacing(monkeypatch):
    client = MagicMock()
    sftp = client.open_sftp.return_value.__enter__.return_value
    staged = sftp.file.return_value.__enter__.return_value
    events = []
    sftp.chmod.side_effect = lambda path, mode: events.append(("chmod", path, mode))
    staged.write.side_effect = lambda text: events.append(("write", text))
    sftp.posix_rename.side_effect = lambda source, dest: events.append(("rename", source, dest))
    sftp.remove.side_effect = FileNotFoundError
    monkeypatch.setattr(ssh_remote, "_connect", lambda _: client)

    ssh_remote._write_private_text_atomic_sync({"host": "test"}, "/home/target/config", "config")

    directory = sftp.mkdir.call_args.args[0]
    assert sftp.mkdir.call_args.kwargs["mode"] == 0o700
    assert events == [
        ("chmod", f"{directory}/config", 0o600),
        ("write", "config"),
        ("rename", f"{directory}/config", "/home/target/config"),
    ]
    sftp.rmdir.assert_called_once_with(directory)


def test_servercred_command_uses_platform_home(monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    key = zmq.curve_keypair()[0].decode()
    vctl = bindir / "vctl"
    vctl.write_text(
        '#!/bin/sh\n'
        'test "$*" = "auth servercred" || exit 1\n'
        f'test "$VOLTTRON_HOME" = {shlex.quote(str(tmp_path))} || exit 1\n'
        f'printf "%s\\n" {shlex.quote(key)}\n'
    )
    vctl.chmod(0o700)
    instance = {"is_local": True, "venv": str(tmp_path), "volttron_home": str(tmp_path)}
    assert asyncio.run(bus_adapter.read_public_credential(instance)) == key
