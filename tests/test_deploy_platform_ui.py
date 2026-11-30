from volttron_installer.deploy_platforms import deploy_platform_ui


def test_copy_defaults_does_not_inherit_legacy_deployment_type(monkeypatch):
    legacy = {'name': 'legacy', 'type': 'Monolithic', 'is_local': False, 'host': 'example.test'}
    monkeypatch.setattr(deploy_platform_ui.db, 'get_instances', lambda: [legacy])

    defaults, source = deploy_platform_ui._copy_defaults('legacy')

    assert 'type' not in defaults
    assert defaults['host'] == 'example.test'
    assert source['type'] == 'Monolithic'


def test_standalone_deployment_does_not_suggest_or_copy_vip_address(monkeypatch):
    legacy = {'name': 'legacy', 'vip': 'tcp://127.0.0.1:not-a-port'}
    monkeypatch.setattr(deploy_platform_ui.db, 'get_instances', lambda: [legacy])

    new_defaults, _ = deploy_platform_ui._copy_defaults(None)
    copied_defaults, source = deploy_platform_ui._copy_defaults('legacy')

    assert 'vip' not in new_defaults
    assert 'vip' not in copied_defaults
    assert source['vip'] == 'tcp://127.0.0.1:not-a-port'
