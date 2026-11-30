"""Shared validation and read-only checks for remote deployments."""

import asyncio
import re
from collections.abc import Callable
from pathlib import Path

from volttron_installer import ssh_remote


def validate_instance_name(value: str) -> str:
    name = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", name):
        raise ValueError(
            "Use 1–63 letters, numbers, hyphens or underscores for the instance name; start with a letter or number."
        )
    return name


def remote_target(host: str, username: str, port: str | int, key_path: str, ignore_host_keys: bool) -> dict:
    host = (host or "").strip()
    username = (username or "").strip()
    port_text = str(port if port is not None else "").strip() or "22"
    if not port_text.isascii() or not port_text.isdecimal() or len(port_text) > 5 or not 1 <= int(port_text) <= 65535:
        raise ValueError("SSH port must be between 1 and 65535.")
    port_number = int(port_text)
    ssh_remote.host_key_lookup_name(host, port_number)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", username) or username == "ALL":
        raise ValueError("Enter a plain Linux SSH username.")
    return {
        "is_local": False,
        "host": host,
        "ssh_username": username,
        "ssh_port": port_number,
        "ssh_key_path": (key_path or "").strip(),
        "ssh_ignore_host_keys": ignore_host_keys,
    }


async def pin_host_key(target: dict) -> None:
    if not target["ssh_ignore_host_keys"]:
        target["ssh_host_key_pin"] = await ssh_remote.verify_host_key(target)


async def check_key_access(target: dict) -> str:
    key_path = target.get("ssh_key_path")
    if key_path and not Path(key_path).expanduser().is_file():
        raise ssh_remote.SSHAuthenticationError("The SSH private key was not found on the installer machine.")
    return await ssh_remote.test_connection(target)


async def check_sudo(target: dict) -> bool:
    # Return a marker so a failed sudo check is distinct from a failed SSH connection.
    stdout, _ = await ssh_remote.run(
        target, "if sudo -n true >/dev/null 2>&1; then printf 'ready'; fi", timeout=30
    )
    return stdout.strip() == "ready"


async def prepare_remote(
    target: dict, password: str, sudo_password: str, report: Callable[[str], None],
) -> None:
    """Prepare SSH and sudo only during deployment, never from the connection test."""
    report("Verifying SSH host identity..." if not target["ssh_ignore_host_keys"] else "SSH host verification disabled...")
    await pin_host_key(target)
    report("Testing SSH key access...")
    try:
        await check_key_access(target)
    except ssh_remote.SSHAuthenticationError as exc:
        if not password:
            raise ValueError(f"{exc} Add the public key manually or enter a temporary SSH password.") from exc
        report("Installing SSH key with temporary password...")
        private_key, public_key = await asyncio.to_thread(ssh_remote.ensure_local_key_pair, target["ssh_key_path"])
        await ssh_remote.install_public_key({**target, "ssh_key_path": "", "ssh_password": password}, public_key)
        target["ssh_key_path"] = private_key
        await check_key_access(target)

    report("Checking sudo access...")
    if not await check_sudo(target):
        if not sudo_password:
            raise ValueError("Non-interactive sudo is unavailable. Configure it manually or provide a temporary sudo password.")
        report("Configuring non-interactive sudo...")
        await ssh_remote.ensure_passwordless_sudo({**target, "ssh_password": sudo_password})
        if not await check_sudo(target):
            raise ValueError("Non-interactive sudo is still unavailable after setup.")
