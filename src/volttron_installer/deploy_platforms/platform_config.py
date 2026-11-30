"""Render the installed platform's config without enabling federation."""

import configparser
import io
import os
import tempfile
from pathlib import Path


def build_platform_config(
    instance_name: str, *, web_enabled: bool, web_bind_address: str, web_secret: str,
) -> dict[str, dict]:
    sections: dict[str, dict] = {
        "volttron": {
            "instance-name": instance_name,
            "auth-enabled": True,
            "server-messagebus-id": "vip.server",
            "agent-monitor-frequency": 600,
            "enable-federation": False,
            "enable-federation-cache": True,
        },
    }
    if web_enabled:
        sections["web"] = {
            "bind-web-address": web_bind_address,
            "web-secret-key": web_secret,
        }
    return sections


def render_ini(sections: dict[str, dict]) -> str:
    config = configparser.ConfigParser(interpolation=None)
    config.read_dict(sections)
    output = io.StringIO()
    config.write(output)
    return output.getvalue()


def write_private_config(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as staged:
        temporary_path = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)
