"""Device configuration UI for installer-managed Platform Driver agents."""

import json
from urllib.parse import quote

from nicegui import ui

from volttron_installer import db
from volttron_installer.dark import dark_mode_control
from . import adopt_platform, agent_management, config_store, driver_management as drivers


def render(instance_name: str) -> None:
    dark_mode_control()
    instance = next((i for i in db.get_instances() if i.get("name") == instance_name), None)
    manage_url = f"/manage/{quote(instance_name, safe='')}"

    with ui.column().classes("mx-auto w-full max-w-5xl gap-4 p-8"):
        ui.link("Back to platform and driver libraries", manage_url)
        ui.label("Driver Management").classes("text-3xl font-bold")
        if not instance or adopt_platform.is_adopted(instance):
            ui.label("Driver management requires an installer-managed platform.")
            return
        if not instance.get("web_bind_address") or not (
            instance.get("web_admin_user") and instance.get("web_admin_pass")
        ):
            ui.label("Device configuration requires the VOLTTRON web API and installer web credentials.")
            return
        ui.label(
            "Manage device configurations for a Platform Driver agent. "
            "Install driver libraries from the platform’s Installed Libraries section."
        )
        status = ui.label()
        with ui.row().classes("w-full items-center") as header:
            identity_select = ui.select([], label="Platform Driver agent").classes("w-72")
        controls = ui.row().classes("items-center")
        device_list = ui.column().classes("w-full")

    names = []
    busy = False

    async def load_devices():
        nonlocal names
        device_list.clear()
        names = []
        identity = identity_select.value
        if not identity:
            controls.set_visibility(False)
            return
        controls.set_visibility(True)
        status.set_text("Loading device configs…")
        try:
            loaded = await config_store.list_configs(instance, identity)
        except Exception as exc:
            if identity == identity_select.value:
                status.set_text(f"Could not load device configs: {exc}")
            return
        if identity != identity_select.value:
            return
        names = loaded
        status.set_text("")
        with device_list:
            devices = [entry for entry in names if entry.startswith(drivers.DEVICE_PREFIX)]
            if not devices:
                ui.label("No device configs stored.")
            for name in devices:
                async def edit(entry=name, target=identity):
                    await open_editor(target, entry)

                async def remove(entry=name, target=identity):
                    confirm_remove(target, entry)

                with ui.row().classes("w-full items-center border rounded px-4 py-2"):
                    ui.label(name).classes("grow")
                    ui.button("Edit", icon="edit", on_click=edit).props("flat")
                    ui.button("Remove", icon="delete", on_click=remove).props("flat color=negative")

    async def refresh():
        nonlocal busy
        if busy:
            return
        busy = True
        controls.set_visibility(False)
        identity_select.disable()
        status.set_text("Finding Platform Driver agents…")
        try:
            identities = drivers.driver_identities(await agent_management.list_agents(instance))
            previous = identity_select.value
            identity_select.set_options(identities, value=previous if previous in identities else next(iter(identities), None))
            await load_devices()
            if not identities:
                status.set_text("No Platform Driver agent found. Install volttron-platform-driver from the platform page.")
        except Exception as exc:
            device_list.clear()
            status.set_text(f"Could not load agents: {exc}")
        finally:
            busy = False
            identity_select.enable()

    async def identity_changed():
        if not busy:
            await load_devices()

    async def open_editor(identity, name=None):
        original = None
        if name:
            try:
                original, _ = await config_store.get_config(instance, identity, name)
            except Exception as exc:
                ui.notify(f"Could not load {name}: {exc}", type="negative")
                return
        registries = [
            entry for entry in names
            if not entry.lower().startswith(drivers.DEVICE_PREFIX) and entry.lower() != "config"
        ]
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl gap-3"):
            ui.label(f"Edit {name}" if name else "Add driver device").classes("text-xl font-bold")
            path = ui.input("Device topic", value=name or "", placeholder="campus/building/unit").classes("w-full")
            if name:
                path.disable()
            def set_driver_type(e):
                if not name and e.value:
                    body.set_value(drivers.starter_config(e.value))

            if not name:
                ui.select(list(drivers.DRIVER_DEFAULTS), label="Load driver template", value="fake", on_change=set_driver_type)
            body = ui.textarea(
                "Device configuration (JSON)", value=original or drivers.starter_config("fake")
            ).props("outlined rows=12").classes("w-full font-mono")
            registry = ui.select(
                registries, label="Use existing registry (optional)", with_input=True,
            ).props("clearable").classes("w-full")
            ui.label("Selecting a registry replaces the registry_config reference in the JSON.").classes("text-sm")
            create = ui.checkbox("Create a new CSV registry")
            with ui.column().classes("w-full").bind_visibility_from(create, "value"):
                new_name = ui.input("Registry filename", placeholder="unit-points.csv").classes("w-full")
                csv_content = ui.textarea("Registry CSV").props("outlined rows=5").classes("w-full")
            error = ui.label().classes("text-negative")

            async def save():
                save_button.disable()
                try:
                    raw = body.value or ""
                    if create.value and not (new_name.value or "").strip():
                        raise ValueError("Enter a filename for the new CSV registry.")
                    if registry.value and not create.value:
                        parsed = drivers.parse_device(raw)
                        parsed["registry_config"] = drivers.REGISTRY_PREFIX + registry.value
                        raw = json.dumps(parsed, indent=2)
                    await drivers.save_device(
                        instance, identity, name or path.value or "", raw, original=original,
                        new_registry=(new_name.value or "").strip() if create.value else "",
                        registry_csv=csv_content.value or "",
                    )
                except Exception as exc:
                    error.set_text(str(exc))
                else:
                    dialog.close()
                    ui.notify("Device configuration saved.", type="positive")
                    await load_devices()
                finally:
                    save_button.enable()

            with ui.row().classes("justify-end w-full"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                save_button = ui.button("Save Device", icon="save", on_click=save)
        dialog.open()

    def confirm_remove(identity, name):
        with ui.dialog() as dialog, ui.card():
            ui.label(f"Remove {name}?").classes("text-lg font-bold")
            ui.label("Only the device config will be removed. Shared registry configs are kept.")

            async def remove():
                button.disable()
                try:
                    await drivers.remove_device(instance, identity, name)
                except Exception as exc:
                    ui.notify(f"Could not remove device: {exc}", type="negative")
                else:
                    dialog.close()
                    ui.notify("Device configuration removed.", type="positive")
                    await load_devices()
                finally:
                    button.enable()

            with ui.row():
                ui.button("Cancel", on_click=dialog.close).props("flat")
                button = ui.button("Remove Device", on_click=remove).props("color=negative")
        dialog.open()

    identity_select.on_value_change(identity_changed)
    with header:
        ui.button("Refresh Drivers", icon="refresh", on_click=refresh).props("outline")
    with controls:
        async def add_device():
            if identity_select.value:
                await open_editor(identity_select.value)

        def open_config_store():
            if identity_select.value:
                ui.navigate.to(f"{manage_url}/config-store/{quote(identity_select.value, safe='')}")

        ui.button("Add Device", icon="add", on_click=add_device)
        ui.button("Open Config Store", icon="settings", on_click=open_config_store).props("outline")
    controls.set_visibility(False)
    ui.timer(0, refresh, once=True)
