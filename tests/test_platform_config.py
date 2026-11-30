import configparser

import pytest

from volttron_installer.deploy_platforms.platform_config import (
    FederationConfig,
    FederationLookupConfig,
    build_platform_config,
    render_ini,
)


@pytest.mark.parametrize(
    ("address", "federation", "federation_section", "web_enabled"),
    [
        pytest.param(None, None, None, False, id="standalone"),
        pytest.param("tcp://campus-a:22916", None, None, True, id="standalone-with-address"),
        pytest.param(
            "tcp://campus-a:22916",
            FederationConfig(cache=False, cache_limit_gb=1.5, cache_limit_hours=24),
            {"cache": "False", "cache-limit-gb": "1.5", "cache-limit-hours": "24"},
            False,
            id="member-without-lookup",
        ),
        pytest.param(
            "tcp://campus-a:22916",
            FederationConfig(
                cache=True,
                cache_limit_gb=2,
                cache_limit_hours=48,
                lookup=FederationLookupConfig(
                    lookup_url="https://lookup.example.test/registry%20v1",
                    record_credential_file="/target/credentials/lookup.json",
                    ca_bundle="/target/certs/lookup-ca.pem",
                ),
            ),
            {
                "cache": "True",
                "cache-limit-gb": "2",
                "cache-limit-hours": "48",
                "lookup-url": "https://lookup.example.test/registry%20v1",
                "record-credential-file": "/target/credentials/lookup.json",
                "ca-bundle": "/target/certs/lookup-ca.pem",
            },
            True,
            id="member-in-lookup-mode",
        ),
    ],
)
def test_render_platform_config(address, federation, federation_section, web_enabled):
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(render_ini(build_platform_config(
        "campus-a",
        web_enabled=web_enabled,
        web_bind_address="http://localhost:8443",
        web_secret="dummy-secret",
        external_address=address,
        federation=federation,
    )))

    volttron_section = {
        "instance-name": "campus-a",
        "auth-enabled": "True",
        "server-messagebus-id": "vip.server",
        "agent-monitor-frequency": "600",
    }
    if address is not None:
        volttron_section["address"] = address
    expected = {"volttron": volttron_section}
    if federation_section is not None:
        expected["federation"] = federation_section
    if web_enabled:
        expected["web"] = {
            "bind-web-address": "http://localhost:8443",
            "web-secret-key": "dummy-secret",
        }
    assert {section: dict(config[section]) for section in config.sections()} == expected


def test_default_platform_config_is_standalone():
    config = build_platform_config(
        "campus-a", web_enabled=False, web_bind_address="", web_secret="",
    )
    assert set(config) == {"volttron"}
    assert "address" not in config["volttron"]
