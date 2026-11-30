import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from volttron_installer.deploy_platforms import bus_adapter, target_identity


def test_native_key_provision_and_reuse(tmp_path):
    executable = os.environ.get("VOLTTRON_TEST_TARGET_PYTHON")
    if not executable:
        pytest.fail("Set VOLTTRON_TEST_TARGET_PYTHON to a VOLTTRON virtualenv's bin/python")
    python = Path(executable).expanduser().absolute()
    if not python.is_file() or not os.access(python, os.X_OK):
        pytest.fail("VOLTTRON_TEST_TARGET_PYTHON must name an executable Python in the target environment")

    env = {**os.environ, "HOME": str(tmp_path), "VOLTTRON_HOME": str(tmp_path)}
    env.pop("PYTHONPATH", None)

    def run(operation, *args):
        try:
            return subprocess.run(
                [str(python), *args], cwd=tmp_path, env=env,
                capture_output=True, timeout=30, check=False,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(f"Target Python timed out after 30 seconds during {operation}", pytrace=False)

    prerequisite = run(
        "the modular auth import", "-c",
        "from volttron.auth.zap.credentials_creator import VolttronCredentialsCreator",
    )
    if prerequisite.returncode != 0:
        pytest.fail("Target Python must import the modular VOLTTRON ZMQ credential creator")

    def provision():
        return run("native key provisioning", target_identity.__file__, str(tmp_path))

    first = provision()
    assert first.returncode == 0, "Native key provisioning failed in the target environment"
    credential = bus_adapter.parse_public_key(first.stdout.decode())
    path = tmp_path / "credentials_store" / "platform.json"
    original = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(original)["publickey"] == credential

    second = provision()
    assert second.returncode == 0, "Native key reuse failed"
    assert bus_adapter.parse_public_key(second.stdout.decode()) == credential
    assert path.read_bytes() == original

    invalid = b'{"secretkey": "must-not-leak"}'
    path.write_bytes(invalid)
    failed = provision()
    assert failed.returncode != 0
    assert b"must-not-leak" not in failed.stdout + failed.stderr
    assert path.read_bytes() == invalid
