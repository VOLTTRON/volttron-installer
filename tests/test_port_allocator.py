import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from volttron_installer import ssh_remote
from volttron_installer.deploy_platforms import port_allocator as ports


def test_local_web_search_prefers_listen_port_and_skips_bad_records(monkeypatch):
    monkeypatch.setattr(ports.db, "get_instances", lambda: [
        {"web_bind_address": "http://public.example.test:8080", "web_listen_address": "http://[::]:8443"},
        {"web_bind_address": "http://localhost:invalid"},
    ])
    probe = Mock(side_effect=[True, False])
    monkeypatch.setattr(ports, "_is_port_bound", probe)

    address, messages = ports.allocate_web_bind_address("http://[::]:8443", "localhost", can_probe_socket=True)

    assert address == "http://[::]:8445"
    assert [call.args for call in probe.call_args_list] == [("::", 8444), ("::", 8445)]
    assert len(messages) == 3


def test_remote_web_search_does_not_probe_port_65536(monkeypatch):
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(ports.db, "get_instances", lambda: [])

    with pytest.raises(ValueError, match="Choose a different port"):
        asyncio.run(ports.allocate_remote_web_bind_address("http://0.0.0.0:65535", "example.test", probe))

    probe.assert_awaited_once_with("0.0.0.0", 65535)


def test_remote_web_search_is_bounded(monkeypatch):
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(ports.db, "get_instances", lambda: [])

    with pytest.raises(ValueError, match="Choose a different port"):
        asyncio.run(ports.allocate_remote_web_bind_address("http://0.0.0.0:8443", "example.test", probe))

    assert probe.await_count == ports.MAX_CANDIDATES


def test_remote_ssh_failure_is_not_a_free_port(monkeypatch):
    failure = ssh_remote.SSHHostKeyError("Host identity changed.")
    monkeypatch.setattr(ssh_remote, "run", AsyncMock(side_effect=failure))
    with pytest.raises(ssh_remote.SSHHostKeyError, match="identity changed"):
        asyncio.run(ssh_remote.is_tcp_port_bound({}, "::", 8443))


@pytest.mark.parametrize("output, expected", [("listening\n", True), ("not-listening\n", False)])
def test_remote_ipv6_probe_distinguishes_listening_from_refused(monkeypatch, output, expected):
    run = AsyncMock(return_value=(output, ""))
    monkeypatch.setattr(ssh_remote, "run", run)

    assert asyncio.run(ssh_remote.is_tcp_port_bound({}, "::", 8443)) is expected
    assert run.await_args.args[1].endswith(" ::1 8443")


@pytest.mark.parametrize(("target", "local", "expected"), [
    ("server.example.test", False, "http://server.example.test:8443"),
    ("2001:db8::5", False, "http://[2001:db8::5]:8443"),
    ("localhost", True, "http://[::1]:8443"),
])
def test_ipv6_wildcard_listen_url_uses_a_reachable_management_address(target, local, expected):
    from volttron_installer.deploy_platforms.ansible_deploy import _normalize_web_address

    assert _normalize_web_address("http://[::]:8443", target, local) == expected
