"""Installer-facing identity and peer operations for the supported message bus."""

import asyncio
import base64
import binascii
import ipaddress
import os
import shlex
import struct
from pathlib import Path
from urllib.parse import urlsplit

from zmq.utils import z85

from volttron_installer import ssh_remote


class PlatformIdentityError(Exception):
    """An identity operation failed without exposing its raw output."""


def _key_bytes(value: str) -> bytes:
    raw = value.encode("ascii")
    if len(raw) == 40:
        return z85.decode(raw)
    if len(raw) in (43, 44):
        decoded = base64.b64decode(raw.ljust(44, b"="), altchars=b"-_", validate=True)
        if len(decoded) == 32:
            return decoded
    raise ValueError("Not a CURVE public key")


def parse_public_key(stdout: str) -> str:
    # servercred prints a single key for current builds. Also accept its
    # labeled publickey format, but never accept secret fields or mixed output.
    value = stdout.strip()
    if value.startswith("publickey:"):
        value = value.removeprefix("publickey:").strip()
    try:
        _key_bytes(value)
    except (ValueError, KeyError, binascii.Error, struct.error):
        raise PlatformIdentityError("The platform did not return a valid public key.") from None
    return value


def same_public_key(expected: str, actual: str) -> bool:
    return _key_bytes(expected) == _key_bytes(actual)


async def _run_target(
    instance: dict, program: str, args: list[str], *, use_platform_home: bool = False,
) -> str:
    try:
        if ssh_remote.is_remote_instance(instance):
            home = await ssh_remote.expand_path(instance, instance["volttron_home"])
            venv = await ssh_remote.expand_path(instance, instance["venv"])
            argv = ["env", "-u", "PYTHONPATH", f"VOLTTRON_HOME={home}", f"{venv}/bin/{program}", *args]
            if not use_platform_home:
                argv.append(home)
            stdout, _ = await ssh_remote.run(instance, shlex.join(argv), timeout=30)
            return stdout

        home = os.path.abspath(os.path.expanduser(instance["volttron_home"]))
        venv = Path(instance["venv"]).expanduser().absolute()
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env["VOLTTRON_HOME"] = home
        if not use_platform_home:
            args = [*args, home]
        proc = await asyncio.create_subprocess_exec(
            str(venv / "bin" / program), *args, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
            await proc.communicate()
            raise
        if proc.returncode != 0:
            raise RuntimeError("Target identity command failed")
        return stdout.decode("utf-8")
    except Exception:
        raise PlatformIdentityError(
            "Could not read the running platform public key."
            if use_platform_home else
            "Could not prepare the platform key. Check the existing key file and target packages."
        ) from None


async def provision_identity(instance: dict) -> str:
    source = Path(__file__).with_name("target_identity.py").read_text(encoding="utf-8")
    return parse_public_key(await _run_target(instance, "python", ["-c", source]))


async def read_public_credential(instance: dict) -> str:
    return parse_public_key(await _run_target(
        instance, "vctl", ["auth", "servercred"], use_platform_home=True,
    ))


def validate_external_address(
    address: str | None, *, connect: bool = True, spans_hosts: bool = True,
) -> str | None:
    if not address and not connect:
        return None
    try:
        parsed = urlsplit(address or "")
        host = parsed.hostname
        port = parsed.port
        if (
            parsed.scheme != "tcp" or not host or not port or parsed.username is not None
            or parsed.path or parsed.query or parsed.fragment or "*" in host
            or "?" in (address or "") or "#" in (address or "")
            or any(char.isspace() for char in (address or ""))
        ):
            raise ValueError
    except ValueError:
        return "Use a TCP address in the form tcp://host:port."
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip and ip.is_unspecified:
        return "Use an address other platforms can connect to, not a wildcard bind address."
    if spans_hosts and (
        host.rstrip(".") == "localhost" or (ip and (ip.is_loopback or (
            isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped and ip.ipv4_mapped.is_loopback
        )))
    ):
        return "Use a non-loopback address when peers are on different hosts."
    return None


def render_peer_record(instance: dict, group: str | None = None, *, connect: bool = True) -> dict:
    record = {
        "id": instance["name"],
        "connect": connect,
        "credential_type": "zmq-curve",
        "public_credentials": instance["public_credential"],
        "group": group or "default",
    }
    if instance.get("external_address"):
        record["address"] = instance["external_address"]
    return record
