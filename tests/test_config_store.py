import asyncio
import io
import json
import zipfile

import httpx
import pytest

from volttron_installer.manage_instances import config_store

INSTANCE = {
    "name": "test",
    "web_bind_address": "https://example.test",
    "web_admin_user": "operator",
    "web_admin_pass": "test-only",
}


def _mock_config_api(monkeypatch, listed):
    calls = []
    client = httpx.AsyncClient

    def handler(request):
        method = request.url.path.split("/")[-1]
        calls.append((method, json.loads(request.content)))
        if method == "authenticate":
            return httpx.Response(200, json={"access_token": "test-only"})
        assert request.headers["Authorization"] == "BEARER test-only"
        if method == "list_configs":
            return httpx.Response(200, json=listed)
        assert method == "set_config"
        return httpx.Response(200, json=None)

    monkeypatch.setattr(
        config_store.httpx, "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )
    return calls


def test_create_refuses_to_overwrite_existing_config_even_under_different_case(monkeypatch):
    calls = _mock_config_api(monkeypatch, ["Points.csv"])

    with pytest.raises(config_store.ConfigStoreError, match="already exists"):
        asyncio.run(config_store.save_config(INSTANCE, "platform.driver", " /POINTS.csv/ ", "updated", "text/csv", False))

    assert [method for method, _ in calls] == ["authenticate", "list_configs"]


def test_explicit_overwrite_keeps_using_the_upsert_rpc(monkeypatch):
    calls = _mock_config_api(monkeypatch, [])

    asyncio.run(config_store.save_config(INSTANCE, "platform.driver", "config", "{}", "application/json", True))

    assert calls[-1] == ("set_config", {"args": ["platform.driver", "config", "{}", "json"]})
    assert [method for method, _ in calls] == ["authenticate", "set_config"]


def test_new_config_fails_closed_on_unexpected_list_response(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"error": "update in progress"})

    with pytest.raises(config_store.ConfigStoreError, match="invalid config list"):
        asyncio.run(config_store.save_config(INSTANCE, "platform.driver", "config", "{}", "application/json", False))

    assert [method for method, _ in calls] == ["authenticate", "list_configs"]


def test_import_loads_registry_before_device_even_from_old_bundle():
    from volttron_installer.manage_instances.config_store_page import _uploaded_config_entries

    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("unit.config", '{"registry_config": "config://points.csv"}')
        archive.writestr("points.csv", "Volttron Point Name\nExample\n")
        archive.writestr("unit_README.txt", "Example bundle")

    entries = _uploaded_config_entries("legacy.zip", bundle.getvalue(), "platform.driver")
    assert [name for name, _, _ in entries] == ["points.csv", "devices/unit"]
