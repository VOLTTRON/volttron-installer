import asyncio
import json
import os
import secrets
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import yaml

from volttron_installer import ssh_remote

from . import bus_adapter, preflight
from .platform_config import build_platform_config, write_private_config


ANSIBLE_COLLECTION_URL = (
    "git+https://github.com/riley206-pnnl/volttron-ansible.git,"
    "be84b7b71f95cc904e0c002893913b956ec01f4d"
)
ANSIBLE_INSTALL_PLAYBOOK = "volttron.deployment.install_sectioned_platform"
ANSIBLE_SOURCE_AUTOMATIC = "Automatic"
ANSIBLE_SOURCE_PATH = "Local Path"
ANSIBLE_SOURCE_GIT = "Git Repository"
# Must match the base path used in db.py so instance records and their
# ansible deployment trees are always colocated regardless of launch cwd.
_DATA_DIR_BASE = os.environ.get(
    'VOLTTRON_INSTALLER_DATA_DIR',
    os.path.join(os.path.expanduser('~'), '.volttron_installer_data'),
)
ANSIBLE_ROOT = Path(_DATA_DIR_BASE) / "ansible_deployments"
AUTO_PYTHON_INTERPRETER = "auto"
BOOTSTRAPPED_PYTHON_PATH = "{{ ansible_env.HOME }}/.local/bin/volttron-python3.10"
SUPPORTED_LOCAL_PYTHON = (3, 10)


@dataclass
class AnsibleDeploymentResult:
    inventory_path: Path
    config_root: Path
    host_alias: str
    web_credentials: dict[str, str]
    public_credential: str | None = None
    identity_warning: str | None = None


class AnsibleDeployError(Exception):
    pass


def _find_executable(name: str) -> str | None:
    executable = shutil.which(name)
    if executable:
        return executable

    # TODO: Move Ansible executable discovery into app startup/configuration so deployment code
    # can receive explicit tool paths instead of searching local virtualenv layouts.
    candidates = [Path(sys.executable).parent / name]
    if os.environ.get("VIRTUAL_ENV"):
        candidates.append(Path(os.environ["VIRTUAL_ENV"]) / "bin" / name)

    for candidate in candidates:
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)

    project_venv_candidate = Path.cwd() / ".venv" / "bin" / name
    if project_venv_candidate.exists() and os.access(project_venv_candidate, os.X_OK):
        return str(project_venv_candidate)

    return None


def _local_volttron_ansible_collection_path() -> str | None:
    candidate = Path(__file__).resolve().parents[4] / "volttron-ansible"
    if (candidate / "galaxy.yml").exists() and (candidate / "playbooks" / "install_platform.yml").exists():
        return str(candidate)
    return None


def _resolve_ansible_collection_source(source_type: str = ANSIBLE_SOURCE_AUTOMATIC, source_value: str = "") -> str:
    """Resolve the Ansible collection source selected by the installer UI."""
    source_type = (source_type or ANSIBLE_SOURCE_AUTOMATIC).strip()
    source_value = (source_value or "").strip()

    # A single source field is the normal UI path. Existing callers may still
    # pass an explicit source type, so retain that behavior as well.
    if source_type == ANSIBLE_SOURCE_AUTOMATIC and source_value:
        expanded_path = Path(_expand(source_value))
        if expanded_path.is_dir() or source_value.startswith((".", "~", "/")):
            source_type = ANSIBLE_SOURCE_PATH
        else:
            source_type = ANSIBLE_SOURCE_GIT

    if source_type == ANSIBLE_SOURCE_PATH:
        if not source_value:
            raise AnsibleDeployError("A local VOLTTRON Ansible path is required.")
        path = Path(_expand(source_value))
        if not (path / "galaxy.yml").is_file() or not (path / "playbooks" / "install_platform.yml").is_file():
            raise AnsibleDeployError(
                f"Invalid VOLTTRON Ansible path: {path}. Expected galaxy.yml and playbooks/install_platform.yml."
            )
        return str(path)

    if source_type == ANSIBLE_SOURCE_GIT:
        if not source_value:
            raise AnsibleDeployError("A VOLTTRON Ansible Git repository is required.")
        return source_value

    if source_type != ANSIBLE_SOURCE_AUTOMATIC:
        raise AnsibleDeployError(f"Unsupported VOLTTRON Ansible source: {source_type}")
    return _local_volttron_ansible_collection_path() or ANSIBLE_COLLECTION_URL


def _expand(path_value: str) -> str:
    return os.path.abspath(os.path.expanduser(path_value))


def _local_python_is_supported() -> bool:
    return sys.version_info[:2] == SUPPORTED_LOCAL_PYTHON


def _should_bootstrap_python(*, is_local: bool, python_interpreter: str) -> bool:
    if (python_interpreter or "").strip().lower() != AUTO_PYTHON_INTERPRETER:
        return False
    return not is_local or not _local_python_is_supported()


def _resolved_python_interpreter(*, is_local: bool, python_interpreter: str) -> str:
    if _should_bootstrap_python(is_local=is_local, python_interpreter=python_interpreter):
        return BOOTSTRAPPED_PYTHON_PATH
    if (python_interpreter or "").strip().lower() == AUTO_PYTHON_INTERPRETER:
        return sys.executable
    return python_interpreter or "python3"


def _ansible_module_python_interpreter(*, is_local: bool) -> str:
    return sys.executable if is_local else "python3"


def _write_sudo_askpass_helper(become_password: str) -> str:
    fd, path = tempfile.mkstemp(prefix="volttron-sudo-askpass-", text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write("#!/bin/sh\n")
        file.write(f"printf '%s\\n' {shlex.quote(become_password)}\n")
    os.chmod(path, 0o700)
    return path


def _normalize_web_address(address: str, host: str, is_local: bool) -> str:
    parsed = urlparse(address)
    if not parsed.hostname or parsed.hostname in {"0.0.0.0", "::"}:
        connect_host = ("::1" if parsed.hostname == "::" else "127.0.0.1") if is_local else host
        netloc = f"[{connect_host}]" if ":" in connect_host else connect_host
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
        return urlunparse(parsed._replace(netloc=netloc))
    return address


async def _run_command(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = 1800,
) -> tuple[str, str]:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.communicate()
        raise AnsibleDeployError(f"Command timed out: {' '.join(args)}") from exc

    stdout_text = stdout.decode(errors="replace") if stdout else ""
    stderr_text = stderr.decode(errors="replace") if stderr else ""
    if process.returncode != 0:
        detail = stderr_text.strip() or stdout_text.strip() or f"exit code {process.returncode}"
        raise AnsibleDeployError(f"{' '.join(args)} failed: {detail}")
    return stdout_text, stderr_text


async def ensure_ansible_ready(
    ansible_source_type: str = ANSIBLE_SOURCE_AUTOMATIC,
    ansible_source: str = "",
) -> None:
    missing = [name for name in ("ansible-playbook", "ansible-galaxy") if _find_executable(name) is None]
    if missing:
        raise AnsibleDeployError(
            "Ansible is required for deployment. Install the app requirements again with "
            "`pip install -r requirements.txt`; missing: " + ", ".join(missing)
        )

    ansible_galaxy = _find_executable("ansible-galaxy")
    if not ansible_galaxy:
        raise AnsibleDeployError("Unable to locate ansible-galaxy.")

    collection_source = _resolve_ansible_collection_source(ansible_source_type, ansible_source)
    await _run_command(
        [
            ansible_galaxy,
            "collection",
            "install",
            "-f",
            collection_source,
        ],
        timeout=900,
    )
    await _run_command(
        [
            ansible_galaxy,
            "collection",
            "install",
            "community.general",
        ],
        timeout=600,
    )
    try:
        await _run_command(
            [_find_executable("ansible-playbook") or "ansible-playbook",
             "--syntax-check", ANSIBLE_INSTALL_PLAYBOOK],
            timeout=60,
        )
    except AnsibleDeployError as exc:
        raise AnsibleDeployError(
            "The selected VOLTTRON Ansible collection does not provide a usable sectioned "
            "platform installer. Select an updated volttron-ansible checkout or Git ref "
            "in Advanced Settings.\n" + str(exc)
        ) from exc


def _write_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _inventory_host_vars(
    *,
    host_alias: str,
    is_local: bool,
    host: str,
    username: str,
    ssh_port: str | int,
    ssh_key_path: str,
    ignore_host_keys: bool,
    volttron_home: str,
    volttron_venv: str,
    http_proxy: str,
    https_proxy: str,
    python_interpreter: str,
    web_enabled: bool,
    web_bind_address: str,
    web_secret: str,
    known_hosts_path: Path | None = None,
) -> dict[str, Any]:
    use_managed_python = _should_bootstrap_python(is_local=is_local, python_interpreter=python_interpreter)
    resolved_python_interpreter = _resolved_python_interpreter(
        is_local=is_local,
        python_interpreter=python_interpreter,
    )
    host_vars: dict[str, Any] = {
        "volttron_home": volttron_home,
        "volttron_venv": volttron_venv,
        # Preserve remote paths so Ansible expands '~' using the remote user's home.
        "volttron_log_file": (
            f"{_expand(volttron_home).rstrip('/')}/volttron.log"
            if is_local
            else f"{volttron_home.rstrip('/')}/volttron.log"
        ),
        "python_interpreter": resolved_python_interpreter,
        "volttron_bootstrap_python": use_managed_python,
        "volttron_python_version": "3.10",
        "http_proxy": http_proxy or "",
        "https_proxy": https_proxy or "",
        "web_enabled": web_enabled,
        "web_bind_address": web_bind_address,
        "web_secret_key": web_secret,
    }

    if is_local:
        host_vars.update(
            {
                "ansible_connection": "local",
                "ansible_host": "localhost",
                "ansible_user": os.getenv("USER") or os.getenv("LOGNAME") or "root",
                "ansible_python_interpreter": _ansible_module_python_interpreter(is_local=is_local),
            }
        )
        return host_vars

    host_vars.update(
        {
            "ansible_host": host,
            "ansible_user": username,
            "ansible_port": int(ssh_port or 22),
            "ansible_connection": "ssh",
            "ansible_python_interpreter": _ansible_module_python_interpreter(is_local=is_local),
        }
    )
    if ssh_key_path:
        host_vars["ansible_ssh_private_key_file"] = _expand(ssh_key_path)
    # Do not reuse a multiplexed connection that may have been opened under a different trust policy.
    host_vars["ansible_ssh_args"] = "-o ControlMaster=no -o ControlPath=none"
    if ignore_host_keys:
        host_vars["ansible_ssh_common_args"] = (
            "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
            "-o GlobalKnownHostsFile=none -o KnownHostsCommand=none "
            "-o UpdateHostKeys=no -o VerifyHostKeyDNS=no"
        )
    elif known_hosts_path is not None:
        # Quote for OpenSSH's config parser as well as Ansible's argv parser.
        path = str(known_hosts_path).replace("%", "%%")
        path_option = shlex.quote(f"UserKnownHostsFile={json.dumps(path, ensure_ascii=False)}")
        host_vars["ansible_ssh_common_args"] = (
            f"-o StrictHostKeyChecking=yes -o {path_option} "
            "-o GlobalKnownHostsFile=none -o KnownHostsCommand=none "
            "-o UpdateHostKeys=no -o VerifyHostKeyDNS=no"
        )
    else:
        host_vars["ansible_ssh_common_args"] = "-o StrictHostKeyChecking=yes"

    return host_vars


def _with_https_scheme(address: str) -> str:
    """Return address with the scheme replaced by https://."""
    parsed = urlparse(address)
    return urlunparse(parsed._replace(scheme="https"))


def _platform_config(
    *,
    instance_name: str,
    web_enabled: bool,
    web_bind_address: str,
    web_secret: str,
    web_admin_user: str,
    web_admin_password: str,
    web_ssl_cert: str = "",
    web_ssl_key: str = "",
) -> dict[str, Any]:
    effective_bind = (
        _with_https_scheme(web_bind_address) if (web_ssl_cert and web_ssl_key) else web_bind_address
    )
    sections = build_platform_config(
        instance_name, web_enabled=web_enabled, web_bind_address=effective_bind, web_secret=web_secret,
    )
    sections["volttron"]["messagebus"] = "zmq"
    web_setup: dict[str, Any] = {"enabled": web_enabled}
    if web_enabled:
        web_setup.update({
            "admin-user": web_admin_user,
            "admin-password": web_admin_password,
            "admin-groups": ["admin", "vui"],
        })
        if web_ssl_cert and web_ssl_key:
            sections["web"]["web-ssl-cert"] = web_ssl_cert
            sections["web"]["web-ssl-key"] = web_ssl_key
    return {"config": sections, "web_setup": web_setup, "agents": {}}


def prepare_ansible_files(
    *,
    instance_name: str,
    is_local: bool,
    host: str,
    username: str,
    ssh_port: str | int,
    ssh_key_path: str,
    ignore_host_keys: bool,
    volttron_home: str,
    volttron_venv: str,
    web_enabled: bool,
    web_bind_address: str,
    web_ssl_cert: str = "",
    web_ssl_key: str = "",
    http_proxy: str = "",
    https_proxy: str = "",
    python_interpreter: str = "python3",
    web_admin_user: str = "",
    web_admin_password: str = "",
    host_key_pin: ssh_remote.SSHHostKeyPin | None = None,
) -> tuple[Path, Path, str, str]:
    host_alias = preflight.validate_instance_name(instance_name)
    deployment_dir = ANSIBLE_ROOT / host_alias
    config_root = deployment_dir / "config"
    host_config_dir = config_root / host_alias
    inventory_path = deployment_dir / "inventory.yml"
    web_secret = secrets.token_urlsafe(32)
    known_hosts_path = None
    if host_key_pin is not None and not is_local and not ignore_host_keys:
        # Each verified run gets a separate inventory and pin so a concurrent
        # run using the same instance name cannot swap either one mid-deploy.
        deployment_dir.mkdir(parents=True, exist_ok=True)
        deployment_dir = Path(tempfile.mkdtemp(prefix="verified-", dir=deployment_dir))
        config_root = deployment_dir / "config"
        host_config_dir = config_root / host_alias
        inventory_path = deployment_dir / "inventory.yml"
        known_hosts_path = (deployment_dir / "known_hosts").resolve()
        write_private_config(known_hosts_path, host_key_pin.known_hosts_line())

    inventory = {
        "all": {
            "hosts": {
                host_alias: _inventory_host_vars(
                    host_alias=host_alias,
                    is_local=is_local,
                    host=host,
                    username=username,
                    ssh_port=ssh_port,
                    ssh_key_path=ssh_key_path,
                    ignore_host_keys=ignore_host_keys,
                    volttron_home=volttron_home,
                    volttron_venv=volttron_venv,
                    http_proxy=http_proxy,
                    https_proxy=https_proxy,
                    python_interpreter=python_interpreter,
                    web_enabled=web_enabled,
                    web_bind_address=web_bind_address,
                    web_secret=web_secret,
                    known_hosts_path=known_hosts_path,
                )
            },
            "vars": {
                "deployment_config_root": str(config_root.resolve()),
            },
        }
    }
    _write_yaml(inventory_path, inventory)
    _write_yaml(
        host_config_dir / f"{host_alias}.yml",
        _platform_config(
            instance_name=instance_name,
            web_enabled=web_enabled,
            web_bind_address=web_bind_address,
            web_secret=web_secret,
            web_admin_user=web_admin_user,
            web_admin_password=web_admin_password,
            web_ssl_cert=web_ssl_cert,
            web_ssl_key=web_ssl_key,
        ),
    )
    _write_yaml(deployment_dir / "install_extra_packages.yml", _extra_packages_playbook())
    _write_yaml(deployment_dir / "bootstrap_python.yml", _bootstrap_python_playbook())
    _write_yaml(deployment_dir / "prepare_ansible_venv.yml", _prepare_ansible_venv_playbook())
    _write_yaml(deployment_dir / "validate_platform_venv.yml", _validate_platform_venv_playbook())
    return inventory_path, config_root, host_alias, web_secret


def _bootstrap_python_playbook() -> list[dict[str, Any]]:
    # TODO: Upstream this into volttron-ansible as a Python runtime/bootstrap role.
    # New Ubuntu releases can ship Python versions ahead of VOLTTRON dependency support,
    # so users should not have to manually install Python 3.10 before deployment.
    return [{
        "name": "bootstrap supported Python for VOLTTRON",
        "hosts": "{{ on_hosts | default('all') }}",
        "gather_facts": True,
        "tasks": [
            {
                "name": "Install Python bootstrap prerequisites on apt systems",
                "ansible.builtin.apt": {
                    "name": [
                        "ca-certificates",
                        "curl",
                        # Ansible's pip module imports packaging in the system Python
                        # before it can create the managed virtual environment.
                        "python3-packaging",
                    ],
                    "state": "present",
                    "update_cache": True,
                },
                "become": True,
                "when": "ansible_os_family == 'Debian'",
            },
            {
                "name": "Install uv for managed Python runtimes",
                "ansible.builtin.shell": (
                    "set -eu\n"
                    "if [ ! -x \"$HOME/.local/bin/uv\" ]; then\n"
                    "  curl -LsSf https://astral.sh/uv/install.sh | sh\n"
                    "fi\n"
                ),
                "args": {
                    "executable": "/bin/bash",
                    "creates": "{{ ansible_env.HOME }}/.local/bin/uv",
                },
                "environment": {
                    "http_proxy": "{{ http_proxy | default('') }}",
                    "https_proxy": "{{ https_proxy | default('') }}",
                },
            },
            {
                "name": "Install supported Python runtime",
                "ansible.builtin.command": (
                    "{{ ansible_env.HOME }}/.local/bin/uv python install "
                    "{{ volttron_python_version | default('3.10') }}"
                ),
                "environment": {
                    "http_proxy": "{{ http_proxy | default('') }}",
                    "https_proxy": "{{ https_proxy | default('') }}",
                },
                "changed_when": False,
            },
            {
                "name": "Find managed Python runtime",
                "ansible.builtin.command": (
                    "{{ ansible_env.HOME }}/.local/bin/uv python find "
                    "{{ volttron_python_version | default('3.10') }}"
                ),
                "register": "volttron_managed_python",
                "changed_when": False,
            },
            {
                "name": "Create stable VOLTTRON Python link",
                "ansible.builtin.file": {
                    "src": "{{ volttron_managed_python.stdout }}",
                    "dest": "{{ python_interpreter }}",
                    "state": "link",
                    "force": True,
                },
            },
            {
                "name": "Verify managed Python version",
                "ansible.builtin.command": "{{ python_interpreter }} --version",
                "register": "volttron_python_version_check",
                "changed_when": False,
            },
            {
                "name": "Show managed Python version",
                "ansible.builtin.debug": {
                    "msg": "{{ volttron_python_version_check.stdout }} at {{ python_interpreter }}",
                },
            },
        ],
    }]


def _prepare_ansible_venv_playbook() -> list[dict[str, Any]]:
    return [{
        "name": "prepare remote Ansible module venv",
        "hosts": "{{ on_hosts | default('all') }}",
        "tasks": [
            {
                "name": "Create Ansible module venv dependencies",
                "ansible.builtin.pip": {
                    "virtualenv": "{{ venv_for_ansible | default(ansible_env.HOME + '/ansible_venv') }}",
                    "virtualenv_command": "{{ python_interpreter | default('python3') }} -m venv",
                    "name": [
                        "packaging",
                        "pexpect",
                    ],
                },
                "environment": {
                    "http_proxy": "{{ http_proxy | default('') }}",
                    "https_proxy": "{{ https_proxy | default('') }}",
                },
            }
        ],
    }]


def _extra_packages_playbook() -> dict[str, Any]:
    return [{
        "name": "install extra modular VOLTTRON packages",
        "hosts": "{{ on_hosts | default('all') }}",
        "tasks": [
            {
                "name": "Install extra packages into VOLTTRON venv",
                "ansible.builtin.pip": {
                    "virtualenv": "{{ volttron_venv }}",
                    "virtualenv_command": "{{ python_interpreter | default('python3') }} -m venv",
                    "name": "{{ extra_volttron_packages }}",
                },
                "environment": {
                    "http_proxy": "{{ http_proxy | default('') }}",
                    "https_proxy": "{{ https_proxy | default('') }}",
                },
                "when": "extra_volttron_packages | default([]) | length > 0",
            }
        ],
    }]


def _validate_platform_venv_playbook() -> list[dict[str, Any]]:
    return [{
        "name": "validate VOLTTRON platform environment",
        "hosts": "{{ on_hosts | default('all') }}",
        "gather_facts": False,
        "tasks": [
            {
                "name": "Verify installed Python package dependencies",
                "ansible.builtin.command": "{{ volttron_venv }}/bin/python -m pip check",
                "changed_when": False,
            },
            {
                "name": "Verify Poetry executable",
                "ansible.builtin.command": "{{ volttron_venv }}/bin/poetry --version",
                "changed_when": False,
            }
        ],
    }]


async def _run_playbook(
    inventory_path: Path,
    playbook: str,
    host_alias: str,
    *,
    extra_vars: dict[str, Any] | None = None,
    become_password: str = "",
    local_sudo_askpass: bool = False,
    timeout: int = 1800,
) -> tuple[str, str]:
    combined_extra_vars = {"on_hosts": host_alias}
    if extra_vars:
        combined_extra_vars.update(extra_vars)
    askpass_path = ""
    if local_sudo_askpass:
        if not become_password:
            raise AnsibleDeployError(
                "Local deployment needs sudo for Ubuntu package setup and systemd service management. "
                "Enter your sudo password in Advanced Settings; it is used only for this deployment and is not saved."
            )
        askpass_path = _write_sudo_askpass_helper(become_password)
        combined_extra_vars["ansible_become_method"] = "sudo"
        combined_extra_vars["ansible_become_flags"] = "-H -A"
    elif become_password:
        combined_extra_vars["ansible_become_pass"] = become_password
        combined_extra_vars["ansible_sudo_pass"] = become_password

    args = [
        _find_executable("ansible-playbook") or "ansible-playbook",
        "-i",
        str(inventory_path),
        playbook,
        "--extra-vars",
        json.dumps(combined_extra_vars),
    ]
    env = os.environ.copy()
    # Do not let pip mistake installer dependencies for packages in the target venv.
    env.pop("PYTHONPATH", None)
    env["ANSIBLE_HOST_KEY_CHECKING"] = "True"
    if askpass_path:
        env["SUDO_ASKPASS"] = askpass_path
    try:
        return await _run_command(args, env=env, timeout=timeout)
    finally:
        if askpass_path:
            try:
                os.remove(askpass_path)
            except FileNotFoundError:
                pass


async def deploy_with_ansible(
    *,
    instance_name: str,
    is_local: bool,
    host: str,
    username: str,
    ssh_port: str | int,
    ssh_key_path: str,
    ignore_host_keys: bool,
    volttron_home: str,
    volttron_venv: str,
    web_enabled: bool,
    web_bind_address: str,
    web_ssl_cert: str = "",
    web_ssl_key: str = "",
    extra_packages: list[str],
    become_password: str = "",
    http_proxy: str = "",
    https_proxy: str = "",
    python_interpreter: str = "python3",
    ansible_source_type: str = ANSIBLE_SOURCE_AUTOMATIC,
    ansible_source: str = "",
    host_key_pin: ssh_remote.SSHHostKeyPin | None = None,
) -> AnsibleDeploymentResult:
    instance_name = preflight.validate_instance_name(instance_name)
    if not is_local:
        target = preflight.remote_target(host, username, ssh_port, ssh_key_path, ignore_host_keys)
        host, username, ssh_port, ssh_key_path = (
            target["host"], target["ssh_username"], target["ssh_port"], target["ssh_key_path"]
        )
    identity_target = {
        "is_local": is_local,
        "host": host,
        "ssh_username": username,
        "ssh_port": ssh_port,
        "ssh_key_path": ssh_key_path,
        "ssh_ignore_host_keys": ignore_host_keys,
        "volttron_home": volttron_home,
        "venv": volttron_venv,
    }
    if not is_local and not ignore_host_keys:
        if host_key_pin is None:
            host_key_pin = await ssh_remote.verify_host_key(identity_target)
        if host_key_pin.lookup_name != ssh_remote.host_key_lookup_name(host, int(ssh_port or 22)):
            raise AnsibleDeployError("Verified SSH host key does not belong to this target.")
        identity_target["ssh_host_key_pin"] = host_key_pin

    await ensure_ansible_ready(ansible_source_type, ansible_source)

    web_credentials: dict[str, str] = {}
    web_admin_user = ""
    web_admin_password = ""
    if web_enabled:
        web_admin_user = "volttron-installer"
        web_admin_password = secrets.token_urlsafe(16)
        effective_bind = (
            _with_https_scheme(web_bind_address)
            if (web_ssl_cert and web_ssl_key)
            else web_bind_address
        )
        web_credentials = {
            "web_admin_user": web_admin_user,
            "web_admin_pass": web_admin_password,
            "web_bind_address": _normalize_web_address(effective_bind, host, is_local),
            "web_listen_address": effective_bind,
        }

    inventory_path, config_root, host_alias, _ = prepare_ansible_files(
        instance_name=instance_name,
        is_local=is_local,
        host=host,
        username=username,
        ssh_port=ssh_port,
        ssh_key_path=ssh_key_path,
        ignore_host_keys=ignore_host_keys,
        volttron_home=volttron_home,
        volttron_venv=volttron_venv,
        web_enabled=web_enabled,
        web_bind_address=web_bind_address,
        web_ssl_cert=web_ssl_cert,
        web_ssl_key=web_ssl_key,
        http_proxy=http_proxy,
        https_proxy=https_proxy,
        python_interpreter=python_interpreter,
        web_admin_user=web_admin_user,
        web_admin_password=web_admin_password,
        host_key_pin=host_key_pin,
    )

    if is_local:
        generated_inventory = yaml.safe_load(inventory_path.read_text(encoding="utf-8"))
        generated_host = generated_inventory["all"]["hosts"][host_alias]
        if generated_host.get("ansible_python_interpreter") != sys.executable:
            raise AnsibleDeployError(
                "Local Ansible inventory was generated with the wrong control Python. "
                f"Expected {sys.executable}, got {generated_host.get('ansible_python_interpreter')}."
            )

    if _should_bootstrap_python(is_local=is_local, python_interpreter=python_interpreter):
        await _run_playbook(
            inventory_path,
            str((inventory_path.parent / "bootstrap_python.yml").resolve()),
            host_alias,
            become_password=become_password,
            local_sudo_askpass=is_local and bool(become_password),
            timeout=900,
        )

    await _run_playbook(
        inventory_path,
        str((inventory_path.parent / "prepare_ansible_venv.yml").resolve()),
        host_alias,
        become_password=become_password,
        local_sudo_askpass=is_local and bool(become_password),
        timeout=600,
    )

    await _run_playbook(
        inventory_path,
        ANSIBLE_INSTALL_PLAYBOOK,
        host_alias,
        become_password=become_password,
        local_sudo_askpass=is_local and bool(become_password),
        timeout=2400,
    )

    if extra_packages:
        await _run_playbook(
            inventory_path,
            str((inventory_path.parent / "install_extra_packages.yml").resolve()),
            host_alias,
            extra_vars={"extra_volttron_packages": extra_packages},
            become_password=become_password,
            local_sudo_askpass=is_local and bool(become_password),
            timeout=1200,
        )

    await _run_playbook(
        inventory_path,
        str((inventory_path.parent / "validate_platform_venv.yml").resolve()),
        host_alias,
        become_password=become_password,
        local_sudo_askpass=is_local and bool(become_password),
        timeout=600,
    )

    expected_key = None
    identity_warning = None
    if not is_local and ignore_host_keys:
        identity_warning = "SSH host verification was disabled; no VOLTTRON public key was saved."
    else:
        expected_key = await bus_adapter.provision_identity(identity_target)

    await _run_playbook(
        inventory_path,
        "volttron.deployment.run_platforms",
        host_alias,
        become_password=become_password,
        local_sudo_askpass=is_local and bool(become_password),
        timeout=600,
    )

    public_credential = None
    if expected_key is not None:
        try:
            reported_key = await bus_adapter.read_public_credential(identity_target)
            if bus_adapter.same_public_key(expected_key, reported_key):
                public_credential = reported_key
        except bus_adapter.PlatformIdentityError:
            pass
        if public_credential is None:
            identity_warning = (
                "Platform started, but its VOLTTRON public key could not be verified. "
                "No public key was saved."
            )

    return AnsibleDeploymentResult(
        inventory_path=inventory_path,
        config_root=config_root,
        host_alias=host_alias,
        web_credentials=web_credentials,
        public_credential=public_credential,
        identity_warning=identity_warning,
    )
