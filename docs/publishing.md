# 插件开发与发布规范

## 新增插件

1. 为插件选择独立且稳定的英文 ID，Python 类名与索引键一致。
2. 代码放入 `plugins.v3/<ID小写>/`，通过 `__init__.py` 导出插件类。
3. 在 `package.v3.json` 中新增索引项，填写显示名称、版本、说明、作者、兼容范围、历史及 README 地址。
4. 各插件使用宿主分配的数据目录，不能把运行数据库、API Key、Cookie 或通知配置提交进仓库。
5. 增加独立隔离测试，再运行完整测试与索引校验。

## 版本与发行资产

每个插件独立使用如下规范：

- 标签：`<PluginID>_v<版本>`，例如 `HotResourceDigest_v0.1.0`。
- 安装资产：`<pluginid小写>_v<版本>.zip`，例如 `hotresourcedigest_v0.1.0.zip`。
- ZIP 根目录必须直接包含 `__init__.py` 等插件文件，不能再嵌套一层目录。
- 启用 `release: true` 的插件必须在对应发行中提供上述资产；安装器可按主程序设置选择发行包或逐文件安装。
- 发布新版本时，同步修改插件类的 `plugin_version`、索引 `version`、`history` 与使用说明。

## 发布检查

```sh
.venv/bin/python -m pytest
.venv/bin/python scripts/validate_catalog.py
.venv/bin/python scripts/package.py
git diff --check
```

确认变更后提交并推送到 `main`，创建对应插件标签和 GitHub Release，上传生成的安装资产。不要复用其他插件的标签，不上传整个 Python 虚拟环境。

真实宿主或通知渠道未联调的范围，必须在 README 和版本说明中如实记录。
