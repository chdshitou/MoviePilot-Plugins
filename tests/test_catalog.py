"""检查仓库索引与真实发行安装包，防止发布后缺少插件入口。"""
import importlib.util
import json
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    """载入纯本地发布工具，不触发实际发布。"""
    spec = importlib.util.spec_from_file_location("repo_" + name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_catalog_matches_plugin_metadata():
    load_script("validate_catalog").validate(ROOT)
    metadata = json.loads((ROOT / "package.v3.json").read_text())["HotResourceDigest"]
    assert metadata["name"] == "资源榜单" and metadata["author"] == "chdshitou"


def test_multi_plugin_builder_produces_flat_release_archives(tmp_path, monkeypatch):
    root = tmp_path
    for name in ("README.md", "LICENSE", "pyproject.toml", ".gitignore"):
        (root / name).write_text("local fixture")
    (root / "scripts").mkdir()
    catalog = {"FirstPlugin": {"version": "1.0.0"}, "SecondPlugin": {"version": "2.1.0"}}
    (root / "package.v3.json").write_text(json.dumps(catalog))
    for plugin_id in catalog:
        directory = root / "plugins.v3" / plugin_id.lower()
        directory.mkdir(parents=True)
        (directory / "__init__.py").write_text("# test fixture\n")
        (directory / "README.md").write_text("fixture")
    builder = load_script("package")
    monkeypatch.setattr(builder, "__file__", str(root / "scripts" / "package.py"))
    builder.main()
    for plugin_id, metadata in catalog.items():
        path = root / "dist" / f"{plugin_id.lower()}_v{metadata['version']}.zip"
        with zipfile.ZipFile(path) as bundle:
            assert "__init__.py" in bundle.namelist()
            assert "LICENSE" in bundle.namelist()
            assert bundle.testzip() is None
            assert not any(name.startswith(plugin_id.lower() + "/") for name in bundle.namelist())
