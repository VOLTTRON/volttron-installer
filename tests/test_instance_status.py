import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from volttron_installer.manage_instances import status_check
from volttron_installer.manage_instances.instance_display import tcp_vip_label


def test_tcp_vip_label_distinguishes_missing_legacy_and_imported_addresses():
    address = "tcp://127.0.0.1:22917"
    assert tcp_vip_label({}) == "TCP VIP not configured"
    assert tcp_vip_label({"vip": address}) == f"{address} (legacy record; not verified)"
    assert tcp_vip_label({"external_address": address}) == f"{address} (recorded config; not verified)"


@pytest.mark.parametrize(
    ("is_local", "process_found", "expected"),
    [(True, True, "running"), (True, False, "stopped"),
     (False, True, "running"), (False, False, "unknown")],
)
def test_status_without_web_uses_process_not_saved_vip(monkeypatch, is_local, process_found, expected):
    instance = {
        "is_local": is_local,
        "volttron_home": "/example/volttron",
        "vip": "tcp://127.0.0.1:22917",
    }
    local_check = Mock(return_value=process_found)
    remote_check = AsyncMock(return_value=process_found)
    monkeypatch.setattr(status_check, "is_local_volttron_process_running", local_check)
    monkeypatch.setattr(status_check, "is_remote_volttron_process_running", remote_check)

    result = asyncio.run(status_check.check_volttron_rest_status(instance))

    assert result["status"] == expected
    if is_local:
        local_check.assert_called_once_with(instance["volttron_home"])
        remote_check.assert_not_awaited()
    else:
        local_check.assert_not_called()
        remote_check.assert_awaited_once_with(instance)
