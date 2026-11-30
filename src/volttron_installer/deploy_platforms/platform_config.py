"""Render platform config, with a compatibility path for current standalone installs."""

import configparser
import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FederationLookupConfig:
    lookup_url: str
    record_credential_file: str
    ca_bundle: str


@dataclass(frozen=True)
class FederationConfig:
    cache: bool
    cache_limit_gb: float
    cache_limit_hours: float
    lookup: FederationLookupConfig | None = None


def build_platform_config(
    instance_name: str, *, web_enabled: bool, web_bind_address: str, web_secret: str,
    external_address: str | None = None, federation: FederationConfig | None = None,
) -> dict[str, dict]:
    """Build the sectioned config described in issue #149 without writing it."""
    sections: dict[str, dict] = {
        "volttron": {
            "instance-name": instance_name,
            "auth-enabled": True,
            "server-messagebus-id": "vip.server",
            "agent-monitor-frequency": 600,
        },
    }
    if external_address:
        sections["volttron"]["address"] = external_address
    if federation is not None:
        settings: dict[str, bool | float | str] = {
            "cache": federation.cache,
            "cache-limit-gb": federation.cache_limit_gb,
            "cache-limit-hours": federation.cache_limit_hours,
        }
        if federation.lookup is not None:
            settings.update({
                "lookup-url": federation.lookup.lookup_url,
                "record-credential-file": federation.lookup.record_credential_file,
                "ca-bundle": federation.lookup.ca_bundle,
            })
        sections["federation"] = settings
    if web_enabled:
        sections["web"] = {
            "bind-web-address": web_bind_address,
            "web-secret-key": web_secret,
        }
    return sections


def build_standalone_deploy_config(
    instance_name: str, *, web_enabled: bool, web_bind_address: str, web_secret: str,
) -> dict[str, dict]:
    """Keep today's deployment format until the new config is validated on supported targets."""
    sections = build_platform_config(
        instance_name, web_enabled=web_enabled, web_bind_address=web_bind_address,
        web_secret=web_secret,
    )
    sections["volttron"].update({
        "enable-federation": False,
        "enable-federation-cache": True,
    })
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
