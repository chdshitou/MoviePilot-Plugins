"""根据 V3 索引为多个插件生成独立 Release 资产与源码归档。"""
import hashlib
import json
import zipfile
from pathlib import Path


def archive(target: Path, files: list[tuple[Path, str]]):
    """生成固定时间戳归档，并只接受明确列出的普通源文件。"""
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path, relative in sorted(files, key=lambda item: item[1]):
            info = zipfile.ZipInfo(relative, date_time=(2026, 11, 30, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, path.read_bytes())


def main():
    """生成 {插件ID小写}_v{版本}.zip；ZIP 根目录即插件代码。"""
    root = Path(__file__).resolve().parents[1]
    output = root / "dist"
    output.mkdir(exist_ok=True)
    catalog = json.loads((root / "package.v3.json").read_text())
    checksums = []
    for plugin_id, metadata in catalog.items():
        directory = root / "plugins.v3" / plugin_id.lower()
        files = [p for p in directory.rglob("*") if p.is_file() and not p.is_symlink()
                 and "__pycache__" not in p.parts and p.suffix in (".py", ".md", ".json", ".png", ".svg")]
        target = output / f"{plugin_id.lower()}_v{metadata['version']}.zip"
        archive(target, [(p, str(p.relative_to(directory))) for p in files] + [(root / "LICENSE", "LICENSE")])
        checksums.append(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}")
        print(target)
    source_files = [(root / name, name) for name in ("README.md", "LICENSE", "package.v3.json", "pyproject.toml", ".gitignore")]
    if (root / "AGENTS.md").is_file():
        source_files.append((root / "AGENTS.md", "AGENTS.md"))
    for directory in ("plugins.v3", "docs", "scripts", "tests", ".github"):
        source_files += [(p, str(p.relative_to(root))) for p in (root / directory).rglob("*")
                         if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts
                         and p.suffix in (".py", ".md", ".json", ".cjs", ".yml", ".png", ".svg")]
    source = output / "MoviePilot-Plugins-source.zip"
    archive(source, source_files)
    checksums.append(f"{hashlib.sha256(source.read_bytes()).hexdigest()}  {source.name}")
    print(source)
    (output / "SHA256SUMS").write_text("\n".join(checksums) + "\n")


if __name__ == "__main__":
    main()
