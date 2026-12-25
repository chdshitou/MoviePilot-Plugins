# MoviePilot 插件仓库

chdshitou 的 MoviePilot 个人插件仓库，用于持续开发、发布和维护插件。目前只提供 MoviePilot V3 插件。

## 前端安装

在 MoviePilot 的插件仓库设置中追加此地址，保留已有仓库：

```text
https://github.com/chdshitou/MoviePilot-Plugins
```

刷新插件市场，选择需要的插件并安装。普通安装不需要增加 Docker 挂载或环境变量；更新同样通过插件市场完成。

## 插件列表

| 插件 | ID | 版本 | 功能 | 使用说明 |
| --- | --- | --- | --- | --- |
| 资源榜单 | `HotResourceDigest` | 0.2.1 | 从系统缓存汇总电影、电视剧作品榜，支持多维权重策略预设、2.35:1 暗黑海报横幅、极简图文推送与订阅 | [说明](plugins.v3/hotresourcedigest/README.md) |
| 外站索引扩展 | `ExternalIndexer` | 0.2.15 | 以站号安全第一为原则原生适配 15 个外站，官方 API 优先、跨站并发与单站串行限频熔断，支持按需手动用户统计与原生浏览中文补全 | [说明](plugins.v3/externalindexer/README.md) |
| 特效字幕监控 Pro | `EffectSubtitleWatchPro` | 0.1.3 | 基于 `zkmydgth/EffectSubtitleWatch`（GPL-3.0）二次开发：按作品聚合，≤3 部发独立海报剧情图文卡片，>3 部自动拼图汇总 | [说明](plugins.v3/effectsubtitlewatchpro/README.md) |

以上插件处于持续迭代阶段。建议先完成基础配置与按需搜索/预览验证，再开启自动化。兼容性源码检查不能替代真实宿主和各通知渠道的联调，详见 [验证记录](docs/verification.md)。

## 仓库结构

```text
package.v3.json                 # V3 插件索引
plugins.v3/<插件 ID 小写>/      # 每个插件独立目录
tests/                         # 隔离测试
scripts/                       # 索引检查、打包和开发工具
docs/                          # 安装、验证及发布规范
```

后续插件继续加入同一索引，每个插件独立维护版本号与发行标签，不需要为每个插件创建新仓库。

## 开发与发布

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest
.venv/bin/python scripts/validate_catalog.py
.venv/bin/python scripts/package.py
```

打包脚本根据索引为各插件生成独立安装资产及完整源码归档，输出到 `dist/`。本地环境、运行数据库和通知凭据不会打包。

新增和发布插件的具体规则见 [发布规范](docs/publishing.md)；“资源榜单”的安装测试步骤见 [安装测试指南](docs/install-test.md)。

## 许可

[GPL-3.0](LICENSE)。本仓库不是 MoviePilot 官方插件仓库。
