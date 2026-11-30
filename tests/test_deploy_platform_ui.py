from volttron_installer.deploy_platforms import deploy_platform_ui


def test_copy_defaults_does_not_inherit_legacy_deployment_type(monkeypatch):
    legacy = {'name': 'legacy', 'type': 'Monolithic', 'is_local': False, 'host': 'example.test'}
    monkeypatch.setattr(deploy_platform_ui.db, 'get_instances', lambda: [legacy])

    defaults, source = deploy_platform_ui._copy_defaults('legacy')

    assert 'type' not in defaults
    assert defaults['host'] == 'example.test'
    assert source['type'] == 'Monolithic'
