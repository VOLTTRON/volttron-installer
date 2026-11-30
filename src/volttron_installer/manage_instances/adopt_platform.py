"""Read an existing modular platform without changing its files or service."""

import asyncio
import configparser
import posixpath
import re
from pathlib import Path
from urllib.parse import urlsplit

from volttron_installer import db, ssh_remote
from volttron_installer.deploy_platforms import bus_adapter


class AdoptionError(Exception):
    """A user-facing failure that does not include raw config or command output."""


def is_adopted(instance: dict) -> bool:
    return instance.get("deployment_method") == "adopted"


def _target(settings: dict) -> dict:
    target = {
        "is_local": bool(settings.get("is_local", True)),
        "volttron_home": (settings.get("volttron_home") or "").strip(),
        "venv": (settings.get("venv") or "").strip(),
    }
    for path in (target["volttron_home"], target["venv"]):
        if not path.startswith(("/", "~/")):
            raise AdoptionError("Enter absolute paths (or paths starting with ~/) for VOLTTRON_HOME and its virtual environment.")
    if target["is_local"]:
        return {**target, "host": "localhost"}
    try:
        port = int(settings.get("ssh_port") or 22)
        if not 1 <= port <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        raise AdoptionError("Enter a valid SSH port.") from None
    host = (settings.get("host") or "").strip()
    username = (settings.get("ssh_username") or "").strip()
    if not host or not username:
        raise AdoptionError("Remote imports require an SSH host and username.")
    return {
        **target, "host": host, "ssh_username": username, "ssh_port": port,
        "ssh_key_path": (settings.get("ssh_key_path") or "").strip(),
    }


def _config_snapshot(text: str) -> dict:
    # Never retain the raw file, INI defaults, web secrets or unknown options.
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
        parser.defaults().clear()
        platform = parser["volttron"]
        if platform.get("messagebus", "zmq").lower() != "zmq":
            raise AdoptionError("Only modular ZeroMQ platforms can be imported.")
        name = platform.get("instance-name", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
            raise AdoptionError("The config must have a valid [volttron] instance-name.")
        volttron: dict[str, str | bool | int] = {"instance-name": name}
        address = platform.get("address")
        if address and bus_adapter.validate_external_address(address, spans_hosts=False) is None:
            volttron["address"] = address
        for option in ("auth-enabled", "enable-federation", "enable-federation-cache"):
            if option in platform:
                volttron[option] = platform.getboolean(option)
        if "agent-monitor-frequency" in platform:
            volttron["agent-monitor-frequency"] = platform.getint("agent-monitor-frequency")
        bus_id = platform.get("server-messagebus-id", "")
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", bus_id):
            volttron["server-messagebus-id"] = bus_id
        snapshot = {"volttron": volttron}
        if parser.has_section("federation"):
            federation = parser["federation"]
            options = {}
            if "cache" in federation:
                options["cache"] = federation.getboolean("cache")
            for option in ("cache-limit-gb", "cache-limit-hours"):
                value = federation.get(option, "")
                if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                    options[option] = value
            if lookup := federation.get("lookup-url"):
                url = urlsplit(lookup)
                if url.scheme == "https" and url.hostname and not any(c in lookup for c in "@?#\n\r\t"):
                    options["lookup-url"] = lookup
            # Track presence only, not paths or any associated record material.
            for option in ("record-credential-file", "ca-bundle"):
                options[option + "-configured"] = bool(federation.get(option))
            snapshot["federation"] = options
        return snapshot
    except (configparser.Error, KeyError, ValueError):
        raise AdoptionError("Could not read a valid VOLTTRON config.") from None


async def _read_snapshot(target: dict) -> tuple[dict, str]:
    if ssh_remote.is_remote_instance(target):
        try:
            pin = await ssh_remote.verify_host_key(target)
        except ssh_remote.SSHHostKeyError:
            raise
        except Exception:
            raise AdoptionError("Could not verify the SSH host. Check the target and known_hosts.") from None
        target = {**target, "ssh_host_key_pin": pin}
    try:
        if ssh_remote.is_remote_instance(target):
            text = await ssh_remote.read_text(target, posixpath.join(target["volttron_home"], "config"))
        else:
            path = Path(target["volttron_home"]).expanduser() / "config"
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except ssh_remote.SSHHostKeyError:
        raise
    except Exception:
        raise AdoptionError("Could not read the platform config. Check VOLTTRON_HOME and read permissions.") from None
    snapshot = _config_snapshot(text)
    try:
        credential = await bus_adapter.read_public_credential(target)
    except bus_adapter.PlatformIdentityError:
        raise AdoptionError("Could not verify the public key. Check the virtual environment and make sure the platform is running.") from None
    return snapshot, credential


async def adopt(settings: dict) -> dict:
    target = _target(settings)
    config, credential = await _read_snapshot(target)
    record = {
        **target,
        "name": config["volttron"]["instance-name"], "type": "Modular",
        "message_bus": "zmq", "credential_type": "zmq-curve", "deployment_method": "adopted",
        "public_credential": credential, "adopted_config": config,
    }
    if address := config["volttron"].get("address"):
        record["external_address"] = address
    try:
        await asyncio.to_thread(db.save_new_instance, record)
    except FileExistsError:
        raise AdoptionError("An instance with this name is already recorded. No record was replaced.") from None
    except OSError:
        raise AdoptionError("Could not save the imported instance.") from None
    return record


async def check_drift(instance: dict) -> tuple[bool, bool]:
    """Compare with the import; a refresh never silently accepts a changed key."""
    config, credential = await _read_snapshot(_target(instance))
    return (
        config != instance["adopted_config"],
        not bus_adapter.same_public_key(instance["public_credential"], credential),
    )
