import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from volttron_installer.manage_instances import driver_management as drivers

INSTANCE = {"name": "test"}
IDENTITY = "custom.driver"
DEVICE = "devices/site/building/unit"
BODY = '{"driver_type": "fake", "driver_config": {}, "interval": 60, "registry_config": "config://points.csv"}'


def test_selects_installed_platform_driver_by_actual_identity():
    assert drivers.driver_identities([
        {"name": "volttron_platform_driver-2.0.0rc6", "identity": IDENTITY},
        {"name": "legacy", "identity": "platform.driver"},
        {"name": "volttron-lib-fake-driver", "identity": "fake"},
    ]) == [IDENTITY, "platform.driver"]


@pytest.mark.parametrize("name", ["", "../other", "floor//unit", "floor/..", "/unit"])
def test_rejects_malformed_device_topics(name):
    with pytest.raises(ValueError, match="device topic"):
        drivers.device_name(name)


def test_create_saves_registry_before_device(monkeypatch):
    write = AsyncMock()
    monkeypatch.setattr(drivers.config_store, "list_configs", AsyncMock(return_value=[]))
    monkeypatch.setattr(drivers.config_store, "save_config", write)

    asyncio.run(drivers.save_device(
        INSTANCE, IDENTITY, DEVICE, BODY, new_registry="new.csv", registry_csv="Point Name\nSample\n",
    ))

    first, second = write.await_args_list
    assert first.args[:3] == (INSTANCE, IDENTITY, "new.csv")
    assert first.args[4] == "text/csv"
    assert second.args[:3] == (INSTANCE, IDENTITY, DEVICE)
    assert json.loads(second.args[3])["registry_config"] == "config://new.csv"


def test_create_cannot_overwrite_registry_or_device(monkeypatch):
    write = AsyncMock()
    list_configs = AsyncMock(side_effect=[["POINTS.csv"], [DEVICE.upper()]])
    monkeypatch.setattr(drivers.config_store, "list_configs", list_configs)
    monkeypatch.setattr(drivers.config_store, "save_config", write)
    with pytest.raises(ValueError, match="already exists"):
        asyncio.run(drivers.save_device(
            INSTANCE, IDENTITY, DEVICE, BODY, new_registry="points.csv", registry_csv="Point Name\nSample\n",
        ))
    with pytest.raises(ValueError, match="already exists"):
        asyncio.run(drivers.save_device(INSTANCE, IDENTITY, DEVICE, BODY))
    write.assert_not_awaited()


def test_edit_preserves_modern_fields_and_refuses_stale_edits(monkeypatch):
    write = AsyncMock()
    original = '{"remote_config": {"driver_type": "fake"}, "polling_interval": 60, "registry_config": "config://points.csv"}'
    revised = original.replace("60", "30")
    monkeypatch.setattr(drivers.config_store, "list_configs", AsyncMock(return_value=[DEVICE, "points.csv"]))
    monkeypatch.setattr(drivers.config_store, "get_config", AsyncMock(side_effect=[
        (original, "application/json"), ("Point Name\nSample\n", "text/csv"), (revised, "application/json"),
    ]))
    monkeypatch.setattr(drivers.config_store, "save_config", write)

    asyncio.run(drivers.save_device(INSTANCE, IDENTITY, DEVICE, revised, original=original))
    assert json.loads(write.await_args.args[3]) == json.loads(revised)
    assert write.await_args.kwargs == {"overwrite": True}
    with pytest.raises(ValueError, match="edited elsewhere"):
        asyncio.run(drivers.save_device(INSTANCE, IDENTITY, DEVICE, revised, original=original))
    assert write.await_count == 1


def test_delete_retains_shared_registry(monkeypatch):
    delete = AsyncMock()
    monkeypatch.setattr(drivers.config_store, "list_configs", AsyncMock(return_value=[DEVICE, "points.csv"]))
    monkeypatch.setattr(drivers.config_store, "get_config", AsyncMock(return_value=(BODY, "application/json")))
    monkeypatch.setattr(drivers.config_store, "delete_config", delete)
    asyncio.run(drivers.remove_device(INSTANCE, IDENTITY, DEVICE))
    delete.assert_awaited_once_with(INSTANCE, IDENTITY, DEVICE)


def test_driver_route_rejects_imported_platform(monkeypatch):
    from fastapi import HTTPException
    from volttron_installer import app

    monkeypatch.setattr(app.db, "get_instances", lambda: [{"name": "test", "deployment_method": "adopted"}])
    assert any(route.path == "/manage/{instance_name}/drivers" for route in app.app.routes)
    with pytest.raises(HTTPException) as failure:
        app.drivers("test")
    assert failure.value.status_code == 404
