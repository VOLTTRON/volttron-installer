from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nicegui import Client, app, ui

from volttron_installer import db, ssh_remote
from volttron_installer.deploy_platforms import ansible_deploy, deploy_platform_ui, preflight
from volttron_installer.manage_instances import agent_management, instances, logs_page

pytestmark = [pytest.mark.asyncio, pytest.mark.nicegui_main_file(None)]


@pytest.fixture(autouse=True)
def isolate_page_registration(monkeypatch):
    # NiceGUI's user fixture clears page registrations. Preserve registrations
    # made by other tests importing the real application, regardless of order.
    monkeypatch.setattr(app.router, "routes", app.routes.copy())
    monkeypatch.setattr(app, "urls", app.urls.copy())
    monkeypatch.setattr(Client, "page_routes", Client.page_routes.copy())


@pytest.fixture
def instance_store(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_DIR", str(tmp_path / "instances"))


@pytest.fixture
def deploy_form(monkeypatch, tmp_path, instance_store):
    deploy = AsyncMock(return_value=ansible_deploy.AnsibleDeploymentResult(
        inventory_path=tmp_path / "inventory.yml",
        config_root=tmp_path / "config",
        host_alias="installer-test",
        web_credentials={},
    ))
    monkeypatch.setattr(ansible_deploy, "deploy_with_ansible", deploy)
    monkeypatch.setattr(deploy_platform_ui, "subprocess", SimpleNamespace(
        DEVNULL=deploy_platform_ui.subprocess.DEVNULL,
        run=lambda *args, **kwargs: SimpleNamespace(returncode=0),
    ))
    monkeypatch.setattr(instances, "check_volttron_rest_status", AsyncMock(return_value={
        "status": "running",
    }))
    ui.page("/deploy")(lambda: deploy_platform_ui.render())
    ui.page("/instances")(lambda: instances.render())
    return deploy


async def open_standalone_form(user):
    await user.open("/deploy")
    user.find(kind=ui.input, content="Instance Name").clear().type("installer-test")
    user.find(ui.switch).click()  # The form's Web Interface switch.


async def test_standalone_deploy_does_not_advertise_unconfigured_vip(user, deploy_form):
    await open_standalone_form(user)
    await user.should_not_see(kind=ui.input, content="VIP Address")
    user.find("Save & Deploy").click()
    await user.should_see("TCP VIP not configured")

    deploy_form.assert_awaited_once()
    request = deploy_form.await_args.kwargs
    assert request["web_enabled"] is False
    assert {"vip", "vip_address", "external_address"}.isdisjoint(request)
    [record] = db.get_instances()
    assert record["name"] == "installer-test"
    assert record["web_enabled"] is False
    assert {"vip", "vip_address", "external_address"}.isdisjoint(record)


async def test_failed_deploy_is_visible_and_does_not_save(user, deploy_form):
    deploy_form.side_effect = ansible_deploy.AnsibleDeployError("test playbook failed")
    await open_standalone_form(user)
    user.find("Save & Deploy").click()

    await user.should_see("Installation failed: test playbook failed")
    deploy_form.assert_awaited_once()
    assert not db.get_instances()


async def open_remote_form(user):
    await open_standalone_form(user)
    [target] = [toggle for toggle in user.find(ui.toggle).elements if "Remote" in toggle.options]
    target.set_value("Remote")
    await user.should_see(kind=ui.input, content="Host")
    user.find(kind=ui.input, content="Host").type("requested.example.test")
    user.find(kind=ui.input, content="Username").type("operator")
    user.find(kind=ui.input, content="Temporary SSH/Sudo Password").type("one-time-test-password")


async def test_remote_deploy_uses_verified_target_and_does_not_store_password(user, deploy_form, monkeypatch):
    pin = object()

    async def prepare(target, ssh_password, sudo_password, _status):
        assert target["host"] == "requested.example.test"
        assert ssh_password == sudo_password == "one-time-test-password"
        target.update(
            host="verified.example.test",
            ssh_port=2222,
            ssh_key_path="/example/generated-ssh-key",
            ssh_host_key_pin=pin,
        )

    monkeypatch.setattr(preflight, "prepare_remote", prepare)
    await open_remote_form(user)
    user.find("Save & Deploy").click()
    await user.should_see("TCP VIP not configured")

    deploy_form.assert_awaited_once()
    request = deploy_form.await_args.kwargs
    assert not request["is_local"]
    assert (request["host"], request["ssh_port"], request["ssh_key_path"]) == (
        "verified.example.test", 2222, "/example/generated-ssh-key",
    )
    assert request["host_key_pin"] is pin
    assert not request["become_password"]
    [record] = db.get_instances()
    assert record["host"] == request["host"]
    assert record["ssh_port"] == request["ssh_port"]
    assert record["ssh_key_path"] == request["ssh_key_path"]
    assert "one-time-test-password" not in repr(record)
    assert "ssh_host_key_pin" not in record


async def test_remote_preflight_failure_does_not_deploy_or_save(user, deploy_form, monkeypatch):
    prepare = AsyncMock(side_effect=ssh_remote.SSHHostKeyError("test host key rejected"))
    monkeypatch.setattr(preflight, "prepare_remote", prepare)
    await open_remote_form(user)
    user.find("Save & Deploy").click()

    await user.should_see("Installation failed: test host key rejected")
    prepare.assert_awaited_once()
    deploy_form.assert_not_awaited()
    assert not db.get_instances()


@pytest.mark.parametrize("read_error", [False, True], ids=["log-visible", "read-error-visible"])
async def test_logs_show_platform_output_or_read_error(user, monkeypatch, instance_store, read_error):
    db.save_instance({"name": "installer-test", "web_bind_address": "https://platform.example.test"})
    monkeypatch.setattr(agent_management, "list_log_info", AsyncMock(return_value={
        "logs": [{"id": "volttron.log.1"}, {"id": "volttron.log"}],
    }))
    tail = AsyncMock(return_value={"lines": ["INFO Installer test agent started"]})
    if read_error:
        tail.side_effect = RuntimeError("test log read failed")
    monkeypatch.setattr(agent_management, "read_log_tail", tail)
    @ui.page("/logs/{instance_name}")
    def logs(instance_name: str):
        logs_page.render(instance_name)

    await user.open("/logs/installer-test")
    await user.should_see("Read Error: test log read failed" if read_error else "INFO Installer test agent started")
    assert tail.await_args_list[0].args[1] == "volttron.log"
