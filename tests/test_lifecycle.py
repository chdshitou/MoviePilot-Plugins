"""调度配置、故障隔离及宿主早期契约验证。"""
import ast
from pathlib import Path

import pytest

from hotresourcedigest.forms import form


def test_form_defaults_round_trip():
    from hotresourcedigest.core import Config
    components, defaults = form([dict(id=1, name="示例站点")])
    cfg = Config.parse(defaults)
    assert cfg.scope == "combined" and cfg.preferences == ["activity"]
    assert components[0]["component"] == "VForm"


def test_disabled_or_invalid_config_registers_no_jobs(plugin):
    assert len(plugin.get_service()) == 2
    plugin.init_plugin(dict(enabled=True, sites=[], cron="bad"))
    assert not plugin.get_state() and not plugin.get_service()
    plugin.init_plugin(dict(enabled=False, sites=[1]))
    assert not plugin.get_service()


def test_interval_uses_host_scheduler_and_config_replaces_jobs(plugin):
    plugin.init_plugin(dict(enabled=True, sites=[1], schedule_mode="interval", interval_hours=6, cron=""))
    services = plugin.get_service()
    assert len(services) == 2 and services[1]["trigger"] == "interval"
    assert services[1]["kwargs"]["hours"] == 6
    plugin.init_plugin(dict(enabled=True, sites=[1], schedule_mode="interval", interval_hours=12))
    assert len(plugin.get_service()) == 2
    assert plugin.get_service()[1]["kwargs"]["hours"] == 12


def test_management_page_does_not_execute_any_action(plugin):
    response = plugin.api_manage()
    assert "预览榜单" in response.body.decode()
    assert not plugin.messages and not plugin.host.calls


def test_preview_auto_subscribe_default_is_off(plugin):
    assert not plugin.cfg.auto_subscribe
    assert plugin.cfg.scope == "combined"
    assert plugin.cfg.movie_limit == plugin.cfg.tv_limit == 10


def test_missing_metrics_can_be_set_using_site_selectors():
    from hotresourcedigest.core import Config
    cfg = Config.parse(dict(missing_grabs_sites=[12], missing_seeders_sites=[2]))
    assert cfg.metrics_disabled == {"12": ["grabs"], "2": ["seeders"]}


@pytest.mark.parametrize("directory,relative", [
    ("/private/tmp/moviepilot-v3.0.0-reference", "app/plugins/__init__.py"),
    ("/private/tmp/moviepilot-v3-reference", "app/sdk/plugin/base.py")])
def test_actual_upstream_abstract_contract(plugin, directory, relative):
    path = Path(directory) / relative
    if not path.exists():
        pytest.skip("可选的上游源码快照尚未下载")
    tree = ast.parse(path.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "_PluginBase")
    required = [node.name for node in cls.body if isinstance(node, ast.FunctionDef) and any(
        isinstance(decorator, ast.Name) and decorator.id == "abstractmethod" for decorator in node.decorator_list)]
    assert required
    assert all(callable(getattr(plugin, name, None)) for name in required)
