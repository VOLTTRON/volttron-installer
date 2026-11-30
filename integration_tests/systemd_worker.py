"""Worker process for the opt-in local systemd deployment smoke test."""

import asyncio
import configparser
import json
import re
import subprocess
import sys
from pathlib import Path

from volttron_installer.deploy_platforms import ansible_deploy, bus_adapter
from volttron_installer.manage_instances import agent_management


async def deploy(instance):
    name = instance["name"]
    home = Path(instance["volttron_home"])
    service = instance["systemd_service"]
    result = await ansible_deploy.deploy_with_ansible(
        instance_name=name, is_local=True, host="localhost", username="", ssh_port=22,
        ssh_key_path="", ignore_host_keys=False, volttron_home=str(home),
        volttron_venv=instance["venv"], web_enabled=False, web_bind_address="",
        extra_packages=[], python_interpreter="auto",
        ansible_source_type=ansible_deploy.ANSIBLE_SOURCE_GIT,
        ansible_source=ansible_deploy.ANSIBLE_COLLECTION_URL,
    )

    subprocess.run(["systemctl", "is-active", "--quiet", service], timeout=15, check=True)
    reported_key = await bus_adapter.read_public_credential(instance)
    assert result.public_credential and not result.identity_warning, "Installer did not verify the platform key"
    expected_key = json.loads((home / "credentials_store" / "platform.json").read_text())["publickey"]
    assert bus_adapter.same_public_key(expected_key, reported_key), "Running key differs from the provisioned key"
    assert bus_adapter.same_public_key(expected_key, result.public_credential), "Installer captured a different key"

    config = configparser.ConfigParser(interpolation=None)
    with (home / "config").open() as stream:
        config.read_file(stream)
    assert config.get("volttron", "instance-name") == name
    assert not config.get("volttron", "address", fallback="").strip(), "Unexpected TCP VIP in config"
    assert not config.has_section("federation"), "Unexpected federation section"
    assert not config.getboolean("volttron", "enable-federation", fallback=False)

    main_pid = int(subprocess.check_output(
        ["systemctl", "show", "--property=MainPID", "--value", service], text=True, timeout=15,
    ))
    assert main_pid > 0, "Service has no running main process"
    listeners = subprocess.check_output(["sudo", "-n", "ss", "-H", "-ltnp"], text=True, timeout=15)
    assert not re.search(rf"\bpid={main_pid}\b", listeners), "Standalone platform is listening on TCP"


if __name__ == "__main__":
    name, directory, action = sys.argv[1:]
    assert re.fullmatch(r"smoke-[0-9a-f]{12}", name)
    root = Path(directory)
    instance = {
        "name": name,
        "is_local": True,
        "deployment_method": "ansible",
        "systemd_service": f"volttron-{name}.service",
        "volttron_home": str(root / "platform"),
        "venv": str(root / "venv"),
    }
    if action == "deploy":
        asyncio.run(deploy(instance))
    elif action == "cleanup":
        asyncio.run(agent_management.remove_platform_service(instance))
    else:
        raise ValueError(f"Unknown worker action: {action}")
