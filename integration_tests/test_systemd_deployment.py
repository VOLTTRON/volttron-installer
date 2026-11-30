import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest


def _run(args, *, timeout, env=None):
    # Kill the entire subprocess group on timeout, including Ansible children.
    with subprocess.Popen(
        args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            pytest.fail(f"{Path(args[0]).name} exceeded its {timeout}s time limit", pytrace=False)
        return subprocess.CompletedProcess(args, process.returncode, output)


def test_local_ansible_deploy_starts_standalone_platform(tmp_path):
    if os.environ.get("VOLTTRON_TEST_DISPOSABLE_VM") != "1":
        pytest.fail("Run only inside a fresh disposable Ubuntu VM with VOLTTRON_TEST_DISPOSABLE_VM=1")
    if sys.platform != "linux" or os.geteuid() == 0:
        pytest.fail("Run as a non-root operator on the disposable Ubuntu systemd VM")
    if os.freedesktop_os_release().get("ID") != "ubuntu" or Path("/proc/1/comm").read_text().strip() != "systemd":
        pytest.fail("The live deployment requires Ubuntu with systemd as PID 1")
    missing = [tool for tool in ("ansible-playbook", "ansible-galaxy", "sudo", "ss") if not shutil.which(tool)]
    if missing:
        pytest.fail(f"Missing required executable(s): {', '.join(missing)}")
    if _run(["sudo", "-n", "true"], timeout=10).returncode:
        pytest.fail("The disposable VM operator needs non-interactive sudo")

    name = f"smoke-{uuid4().hex[:12]}"
    collections = str(tmp_path / "collections")
    env = {
        **os.environ,
        "VOLTTRON_INSTALLER_DATA_DIR": str(tmp_path / "installer"),
        "ANSIBLE_COLLECTIONS_PATH": collections,
        "ANSIBLE_COLLECTIONS_PATHS": collections,
        "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "false",
    }
    worker = [sys.executable, "-m", "integration_tests.systemd_worker", name, str(tmp_path)]
    try:
        result = _run([*worker, "deploy"], timeout=1800, env=env)
        assert result.returncode == 0, result.stdout
    finally:
        cleanup = _run([*worker, "cleanup"], timeout=90, env=env)
        assert cleanup.returncode == 0, cleanup.stdout
