"""Manage Platform Driver devices in the platform's live configuration store."""

import asyncio
import csv
import io
import json
import re
from weakref import WeakValueDictionary

from . import config_store

DEVICE_PREFIX = "devices/"
REGISTRY_PREFIX = "config://"
DRIVER_IDENTITIES = {"platform.driver", "platform-driver"}
DRIVER_DEFAULTS = {
    "fake": {},
    "bacnet": {"device_address": "", "device_id": 0},
    "modbus": {"device_address": "", "port": 502, "slave_id": 1},
    "dnp3": {"device_address": "", "port": 20000, "outstation_id": 1, "master_id": 2},
    "homeassistant": {"url": "", "access_token": "", "verify_ssl": True},
}
_write_locks = WeakValueDictionary()


def driver_identities(agents: list[dict]) -> list[str]:
    """Use the actual VIP identity, including custom identities for known driver packages."""
    identities = set()
    for agent in agents:
        identity = agent.get("identity")
        package = re.sub(r"[-_.]+", "-", (agent.get("name") or "").lower())
        if identity and (
            identity in DRIVER_IDENTITIES
            or re.fullmatch(r"(?:volttron-)?platform-driver(?:-\d.*)?", package)
        ):
            identities.add(identity)
    return sorted(identities)


def device_name(topic: str) -> str:
    topic = topic.strip()
    if topic.startswith(DEVICE_PREFIX):
        topic = topic[len(DEVICE_PREFIX):]
    if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", piece) for piece in topic.split("/")):
        raise ValueError("Use a device topic like campus/building/unit with no empty or relative segments.")
    return DEVICE_PREFIX + topic


def starter_config(driver_type: str) -> str:
    return json.dumps({
        "driver_type": driver_type,
        "driver_config": DRIVER_DEFAULTS[driver_type],
        "registry_config": "",
        "interval": 60,
        "timezone": "UTC",
    }, indent=2)


def parse_device(body: str) -> dict:
    def invalid_constant(value):
        raise ValueError(f"{value} is not valid JSON.")

    data = json.loads(body, parse_constant=invalid_constant)
    if not isinstance(data, dict):
        raise ValueError("Device configuration must be a JSON object.")
    remote = data.get("remote_config", data.get("driver_config", {}))
    if not isinstance(remote, dict):
        raise ValueError("Driver settings must be a JSON object.")
    driver_type = remote.get("driver_type", data.get("driver_type"))
    if not isinstance(driver_type, str) or not driver_type.strip():
        raise ValueError("A device configuration must specify a driver type.")
    for field in ("interval", "polling_interval"):
        value = data.get(field)
        if value is not None and (type(value) not in (int, float) or not value > 0 or value == float("inf")):
            raise ValueError(f"{field} must be a positive number of seconds.")
    return data


def _registry_name(name: str) -> str:
    name = name.strip()
    if not name or name.lower() == "config" or name.lower().startswith(DEVICE_PREFIX):
        raise ValueError("A registry must be a separate config-store entry, not a device or the agent config.")
    return name


def _validate_registry_csv(content: str) -> None:
    rows = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
    headers = next(rows, [])
    if not headers or any(not header.strip() for header in headers):
        raise ValueError("Registry CSV needs a header with named columns.")
    count = 0
    for row in rows:
        if not row:
            continue
        if len(row) != len(headers):
            raise ValueError(f"Registry CSV line {rows.line_num} has the wrong number of columns.")
        count += 1
    if not count:
        raise ValueError("Registry CSV must include at least one point.")


def _lock(instance: dict, identity: str) -> asyncio.Lock:
    key = (instance.get("name"), identity)
    lock = _write_locks.get(key)
    if lock is None:
        _write_locks[key] = lock = asyncio.Lock()
    return lock


async def save_device(
    instance: dict,
    identity: str,
    name: str,
    body: str,
    *,
    original: str | None = None,
    new_registry: str = "",
    registry_csv: str = "",
) -> None:
    name = device_name(name)
    device = parse_device(body)
    registry = device.get("registry_config")
    reference = ""
    if new_registry:
        new_registry = _registry_name(new_registry)
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.csv", new_registry, re.IGNORECASE):
            raise ValueError("Use a CSV filename such as unit-points.csv for the new registry.")
        _validate_registry_csv(registry_csv)
        device["registry_config"] = REGISTRY_PREFIX + new_registry
    elif isinstance(registry, str) and registry.startswith(REGISTRY_PREFIX):
        reference = _registry_name(registry[len(REGISTRY_PREFIX):])
    elif not isinstance(registry, list):
        raise ValueError("Set registry_config to a config:// reference, provide an inline registry, or create a new CSV.")

    # Core treats config names as case-insensitive. Serialize our own writes and
    # check the current state before editing; config-store RPC has no CAS.
    async with _lock(instance, identity):
        names = {entry.lower(): entry for entry in await config_store.list_configs(instance, identity)}
        existing = names.get(name.lower())
        if original is None and existing is not None:
            raise ValueError(f"A device named {existing} already exists.")
        if original is not None:
            if existing != name:
                raise ValueError("The device entry changed. Refresh and reopen it.")
            current, _ = await config_store.get_config(instance, identity, name)
            if current != original:
                raise ValueError("The device was edited elsewhere. Refresh and reopen it.")
        if reference:
            if reference.lower() not in names:
                raise ValueError(f"Registry {reference} does not exist.")
            _, content_type = await config_store.get_config(instance, identity, names[reference.lower()])
            if content_type != "text/csv":
                raise ValueError(f"Registry {reference} is not stored as CSV.")
        if new_registry:
            if new_registry.lower() in names:
                raise ValueError(f"A config named {new_registry} already exists. Select it as an existing registry.")
            await config_store.save_config(
                instance, identity, new_registry, registry_csv.lstrip("\ufeff"), "text/csv", overwrite=False,
            )
        try:
            await config_store.save_config(
                instance, identity, name, json.dumps(device, indent=2), "application/json",
                overwrite=original is not None,
            )
        except Exception as exc:
            if new_registry:
                # Separate RPCs are not transactional; the CSV may now be in use.
                raise config_store.ConfigStoreError(
                    f"Registry {new_registry} was saved, but the device write could not be confirmed: {exc}. "
                    "Refresh to check the device and reuse the registry if needed."
                ) from exc
            raise


async def remove_device(instance: dict, identity: str, name: str) -> None:
    name = device_name(name)
    async with _lock(instance, identity):
        names = await config_store.list_configs(instance, identity)
        if name not in names:
            raise ValueError("The device entry no longer exists. Refresh the list.")
        if any(entry.lower().startswith(name.lower() + "/") for entry in names):
            raise ValueError("This topic has child configs. Remove or move them first.")
        body, _ = await config_store.get_config(instance, identity, name)
        parse_device(body)  # Do not delete equipment/group configs from the device editor.
        await config_store.delete_config(instance, identity, name)
