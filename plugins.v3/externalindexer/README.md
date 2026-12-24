# MoviePilot V3 外站索引扩展（ExternalIndexer）

以**「站号安全第一」**为原则设计的 MoviePilot V3 外站索引器扩展插件，原生接管 15 个外站（官方 API 优先，无需依赖 Jackett / Prowlarr，字段完整映射到 MP V3 `TorrentInfo`）。

当前版本：`0.2.12`。发布仓库：https://github.com/chdshitou/MoviePilot-Plugins 。

## 支持站点（15 站）

- **Tier 1 · 珍贵大站（100% 官方 API，严禁 Cookie 与扫首页）**：`PTP`、`BTN`、`HDB`、`BHD`
- **Tier 2 · 官方 API / Gazelle JSON 站**：`BLU`、`ACM`、`FL`、`ANT`、`AR`、`RED`
- **Tier 3 · Cookie HTML 站（低频保守检索）**：`HD-F`、`HD-Space`、`HD-T`、`IPT`、`BlueBird`

> `TL` 与 `Zhuque` 已由 MoviePilot 原生支持，本插件不重复接管以免冲突。

## 五重安全护栏

1. **大站绝不抓 HTML**：PTP / BTN / HDB / BHD / BLU / ACM / FL / RED 全部严格走官方 API Key / JSON-RPC，不传 Cookie、不抓用户页。
2. **默认拦截 `refresh_torrents`**：托管站点一律禁止后台定时扫首页或刷流轮询，只在主动搜片或精准订阅检索时触发单次请求。
3. **IMDb / TMDB ID 精准直搜**：优先使用 ID 单次命中，减少请求次数并提升识别率。
4. **按站串行锁 + 滑动窗口限频 + 自动熔断**：每站独立串行（大站 ≥5s 间隔、≤60 次/小时；RED 额外 ≤4 次/10s），遇 `429 / 403 / 5xx / Cloudflare` 盾立即熔断冷却 30～60 分钟，绝不盲目重试。
5. **独立固定代理 + 凭据脱敏**：支持为外站单独指定固定出口代理，避免走自动切换节点的机场；所有日志与错误自动脱敏。
