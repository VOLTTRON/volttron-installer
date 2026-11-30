from urllib.parse import quote

from nicegui import ui

from volttron_installer import db, ssh_remote
from volttron_installer.dark import dark_mode_control
from volttron_installer.manage_instances import adopt_platform
from volttron_installer.manage_instances.instance_display import tcp_vip_label
from volttron_installer.theme import bento_card


def render():
    dark_mode_control()
    with ui.column().classes("w-full items-center py-10 px-4"):
        with bento_card(extra_classes="w-full max-w-2xl"):
            ui.button("Instances", icon="arrow_back", on_click=lambda: ui.navigate.to("/instances")).props("flat")
            ui.label("Import Existing Platform").classes("text-2xl font-bold")
            ui.label(
                "Import a running modular ZeroMQ platform. The installer reads its public key "
                "and selected config settings without changing the target."
            )
            local = ui.switch("Local platform", value=True)
            home = ui.input("VOLTTRON_HOME", placeholder="~/.volttron").classes("w-full")
            venv = ui.input("Platform virtual environment", placeholder="~/volttron.venv").classes("w-full")
            with ui.column().classes("w-full").bind_visibility_from(local, "value", backward=lambda value: not value):
                ui.label("Remote imports require a verified host key in the installer account’s known_hosts.")
                host = ui.input("SSH host").classes("w-full")
                username = ui.input("SSH username").classes("w-full")
                port = ui.input("SSH port", value="22")
                key = ui.input("SSH key path (optional)").classes("w-full")

            async def import_existing():
                submit.disable()
                try:
                    instance = await adopt_platform.adopt({
                        "is_local": local.value, "volttron_home": home.value, "venv": venv.value,
                        "host": host.value, "ssh_username": username.value, "ssh_port": port.value,
                        "ssh_key_path": key.value,
                    })
                    ui.notify("Platform imported.", type="positive")
                    ui.navigate.to(f"/manage/{quote(instance['name'], safe='')}")
                except (adopt_platform.AdoptionError, ssh_remote.SSHHostKeyError) as exc:
                    ui.notify(str(exc), type="negative")
                finally:
                    submit.enable()

            submit = ui.button("Import platform", icon="input", on_click=import_existing)


def render_details(instance: dict):
    with ui.column().classes("w-full items-center py-10 px-4"):
        with bento_card(extra_classes="w-full max-w-2xl"):
            ui.button("Instances", icon="arrow_back", on_click=lambda: ui.navigate.to("/instances")).props("flat")
            ui.label(instance["name"]).classes("text-2xl font-bold")
            ui.label("Imported platform · read-only")
            ui.label(f"Host: {instance['host']}")
            ui.label(f"VOLTTRON_HOME: {instance['volttron_home']}")
            ui.label(tcp_vip_label(instance))
            config_status = ui.label("Config: not checked since import")
            key_status = ui.label("Public key: not checked since import")

            async def refresh():
                refresh_button.disable()
                try:
                    config_changed, key_changed = await adopt_platform.check_drift(instance)
                    config_status.set_text("Config: changed since import" if config_changed else "Config: matches import")
                    key_status.set_text("Public key: changed since import" if key_changed else "Public key: matches import")
                except (adopt_platform.AdoptionError, ssh_remote.SSHHostKeyError) as exc:
                    config_status.set_text("Config: check incomplete")
                    key_status.set_text("Public key: check incomplete")
                    ui.notify(str(exc), type="negative")
                finally:
                    refresh_button.enable()

            refresh_button = ui.button("Check for changes", icon="refresh", on_click=refresh)
            with ui.dialog() as dialog, ui.card():
                ui.label("Forget this import? The platform and its files will not be changed.")

                def forget():
                    if instance in db.get_instances():
                        db.delete_instance(instance["name"])
                    ui.navigate.to("/instances")

                with ui.row():
                    ui.button("Cancel", on_click=dialog.close).props("flat")
                    ui.button("Forget import", on_click=forget).props('color="negative"')
            ui.button("Forget import", on_click=dialog.open).props("flat")
