"""发布前验证索引、插件目录、显示名称与版本的一致性。"""
import ast
import json
import re
from pathlib import Path


def validate(root: Path):
    """静态检查各插件，不导入宿主或执行插件代码。"""
    catalog = json.loads((root / "package.v3.json").read_text())
    assert catalog, "插件索引为空"
    for plugin_id, metadata in catalog.items():
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", plugin_id), f"插件 ID 无效：{plugin_id}"
        directory = root / "plugins.v3" / plugin_id.lower()
        assert (directory / "__init__.py").is_file(), f"缺少入口：{plugin_id}"
        assert (directory / "README.md").is_file(), f"缺少说明：{plugin_id}"
        classes = [node for path in directory.glob("*.py") for node in ast.parse(path.read_text()).body
                   if isinstance(node, ast.ClassDef) and node.name == plugin_id]
        assert len(classes) == 1, f"插件类不唯一或不存在：{plugin_id}"
        values = {target.id: ast.literal_eval(node.value) for node in classes[0].body if isinstance(node, ast.Assign)
                  for target in node.targets if isinstance(target, ast.Name) and target.id in ("plugin_name", "plugin_version", "plugin_author")}
        assert values["plugin_name"] == metadata["name"], f"名称不一致：{plugin_id}"
        assert values["plugin_version"] == metadata["version"], f"版本不一致：{plugin_id}"
        assert values["plugin_author"] == metadata["author"], f"作者不一致：{plugin_id}"
        assert f"v{metadata['version']}" in metadata["history"], f"缺少版本说明：{plugin_id}"
        assert metadata["plugin_readme"].endswith(f"/{plugin_id.lower()}/README.md"), "说明链接不匹配"
        print(f"{plugin_id} / {metadata['name']} / {metadata['version']}：索引检查通过")


if __name__ == "__main__":
    validate(Path(__file__).resolve().parents[1])
