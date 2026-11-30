# 安装与测试

推荐直接通过 MoviePilot 前端安装，不需要修改 Docker 配置。

## 前端安装（推荐）

1. 打开 MoviePilot 的插件仓库设置，在现有地址后追加 `https://github.com/chdshitou/MoviePilot-Plugins`，保留已有仓库。
2. 保存后刷新插件市场，搜索“资源榜单”，点击安装。
3. 打开插件设置，选择站点，先关闭自动订阅并保存。
4. 按下文“配置第一轮测试”“预览与图文测试”操作。

后续从同一仓库发布的新插件，也可以在这个插件市场中安装。若需要更新“资源榜单”，使用前端更新入口。

## 本地仓库调试（仅开发时使用）

以下以 Docker Compose 为例；目录和服务名都是示例，需要按你的部署调整。普通前端安装不需要执行这些挂载步骤。

## 1. 准备本地仓库目录

把 `MoviePilot-Plugins-source.zip` 传到 NAS / Docker 主机，在现有 Compose 文件所在目录执行：

```sh
mkdir -p ./moviepilot-local/hotrank
unzip MoviePilot-Plugins-source.zip -d ./moviepilot-local/hotrank
```

解压后应能看到：

```text
moviepilot-local/hotrank/
├── package.v3.json
├── plugins.v3/
│   └── hotresourcedigest/
│       ├── __init__.py
│       ├── plugin.py
│       └── 其他 Python 文件
└── README.md
```

`PLUGIN_LOCAL_REPO_PATHS` 要指向能直接看到 `package.v3.json` 的目录，不是 `plugins.v3` 或单个插件目录。

## 2. 增加环境变量与挂载

在已有 MoviePilot 服务的 `environment` 与 `volumes` 中追加下列项，保留现有配置、媒体、下载目录及其他设置。

```yaml
services:
  moviepilot:
    environment:
      - PLUGIN_LOCAL_REPO_PATHS=/local-plugins/hotrank
    volumes:
      - ./moviepilot-local/hotrank:/local-plugins/hotrank:ro
```

如果原配置用的是映射形式，则环境变量对应为：

```yaml
environment:
  PLUGIN_LOCAL_REPO_PATHS: /local-plugins/hotrank
```

如果已经设置其他本地插件仓库，用逗号追加当前目录，不移除原路径。容器内路径和宿主机目录要区分清楚。

应用配置；这里假定 Compose 服务名为 `moviepilot`：

```sh
docker compose up -d moviepilot
```

环境变量和挂载变更需要应用 Compose 配置，仅执行 `docker restart` 不会加入新挂载或环境变量。

## 3. 从插件市场安装

打开 MoviePilot 的插件市场，刷新并查找“资源榜单”，确认来源是本地仓库后安装。

如果搜索不到，先检查容器内目录：

```sh
docker compose exec moviepilot ls /local-plugins/hotrank
docker compose exec moviepilot printenv PLUGIN_LOCAL_REPO_PATHS
```

第一条应能看到 `package.v3.json` 和 `plugins.v3`，第二条应输出 `/local-plugins/hotrank`。再查看主程序日志中的本地仓库加载或插件索引错误。

如果出现导入错误，保留完整报错和具体 V3 版本，先定位缺少的接口或依赖；不要直接升级宿主锁定的 Python 包。

## 4. 配置第一轮测试

- 选择 1～2 个已经有资源缓存的站点。
- 保留综合榜，电影和电视剧各设 3 条。
- 统计窗口先设最近 24 小时；为空时可扩大到 168 小时，并确认宿主已完成对应站点资源刷新。
- 设置接收端可以访问的 MoviePilot 地址，例如 `https://mp.example.com`。平台服务器抓取海报拼图时也需要能访问这个地址。
- 保持自动订阅关闭，先不填写消息内操作白名单。
- 在 MoviePilot 系统通知配置中，允许目标渠道接收“插件”类型通知。
- 启用并保存插件。使用每日推送时，可先选一个不会立即触发的时间，先完成手动测试。

## 5. 预览与图文测试

1. 打开插件详情中的“预览与立即推送”。
2. 点击“预览榜单”，按页面提示用 MoviePilot 管理员账号登录。
3. 核对综合电影榜和电视剧榜，确认同片多版本被合并、电视剧季号正确。
4. 检查展示字段为质量、分辨率、特效、字幕、制作组、站点，且没有活跃度得分。
5. 修改版本优选顺序后再预览，确认代表资源按偏好变化。
6. 点击作品详情，检查简介、其他版本和站点资源链接。
7. 回到管理页点击“立即推送”，检查接收端的海报拼图、文字编号及详情/订阅链接。

预览不会发送通知，也不会创建订阅。手动推送可能按配置执行自动订阅，所以第一轮保持自动订阅关闭。

## 6. 手动订阅测试

从通知中选一个尚未订阅、且媒体库中尚未满足的作品，点击“订阅”，登录管理员账号并确认。创建订阅可能触发系统搜索和下载。

检查主程序订阅列表，核对媒体和季号；再次点击同一作品，应该返回“已订阅”，不重复新增。订阅站点、质量和下载器应沿用系统订阅配置。

## 7. 消息回调与自动订阅测试

网页路径正常后，再测试消息内一键操作：

- 渠道需要已配置双向消息接收。
- 在插件操作白名单中填写实际的“渠道名称:用户ID”，例如 `Telegram:123456789`。
- 再推送一期，从消息按钮查看详情和订阅。

最后按需开启自动订阅，建议先设置各榜前 1 名、每次最多新增 1 条，并核对实际新增结果。随后设置正常推送时间和榜单数量。

## 8. 排查时需要的信息

- MoviePilot 的具体 V3 版本。
- Docker Compose 或 NAS 容器界面的部署方式。
- 接收通知的渠道，以及是否配置双向接收。
- 插件日志中相关报错，注意先移除 Cookie、API Key 等凭据。
- 发生问题的阶段：插件未出现、安装失败、榜单为空、图片不可见、详情打不开或订阅失败。

当前开发包通过的是本地隔离测试及上游源码接口检查，真实宿主和各渠道仍需要按上述步骤完成联调。
