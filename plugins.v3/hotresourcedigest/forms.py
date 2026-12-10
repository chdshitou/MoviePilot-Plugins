"""宿主 Vuetify 分块卡片配置表单；不另建设置系统。"""
from dataclasses import asdict

from .core import Config


def form(sites: list[dict]):
    """构建分块卡片布局：基础开关、推送控制、权重策略预设、版本优选、自动订阅与高级设置。"""
    defaults = asdict(Config())
    defaults["preset"] = "balanced"
    defaults["onlyonce"] = False
    for key, weight in defaults.pop("weights").items():
        defaults[f"weight_{key}"] = weight
    for key, order in defaults.pop("orders").items():
        defaults[f"order_{key}"] = ",".join(order)
    defaults["metrics_disabled"] = "{}"
    defaults["callback_users"] = ""

    def field(model, label, component="VTextField", items=None, hint="", md=6, **props):
        """生成单个表单列。"""
        options = dict(model=model, label=label, **props)
        if items is not None:
            options["items"] = items
        if hint:
            options.update(hint=hint, **{"persistent-hint": True})
        return dict(component="VCol", props={"cols": 12, "md": md},
                    content=[dict(component=component, props=options)])

    def section(title: str, subtitle: str, cols: list[dict]):
        """生成分块 VCard，提升长表单的可读性与可操作性。"""
        return dict(
            component="VCard",
            props={"variant": "outlined", "class": "mb-4"},
            content=[
                dict(component="VCardItem", content=[
                    dict(component="VCardTitle", props={"class": "text-subtitle-1 font-weight-bold"}, text=title),
                    dict(component="VCardSubtitle", text=subtitle),
                ]),
                dict(component="VCardText", content=[dict(component="VRow", content=cols)]),
            ],
        )

    site_items = [dict(title=s["name"], value=s["id"]) for s in sites]

    basic_card = section(
        "基础设置与立即运行",
        "选择参与统计的站点；打开“立即运行一次”并保存后会立刻执行一次推送并自动复位。",
        [
            field("enabled", "启用插件", "VSwitch", md=4),
            field("onlyonce", "立即运行一次", "VSwitch", md=4, hint="保存后立即触发一次抓取并推送，执行后自动关闭。"),
            field("hide_existing", "过滤已入库或已订阅", "VSwitch", md=4, hint="自动跳过媒体库中已存在或已订阅的作品。"),
            field("sites", "参与榜单的站点", "VSelect", site_items,
                  hint="至少选择一个站点；不选择不会默认处理全部站点。", multiple=True, chips=True, md=12),
            field("scope", "榜单范围", "VSelect",
                  [dict(title="综合榜（跨站合并）", value="combined"), dict(title="分站榜", value="site")], md=6),
            field("cache_source", "缓存来源", "VSelect", [dict(title=t, value=v) for t, v in
                  (("跟随系统", "auto"), ("爬虫缓存", "spider"), ("RSS 缓存", "rss"), ("两种缓存", "both"))], md=6),
        ],
    )

    push_card = section(
        "推送样式与定时计划",
        "控制单次推送消息条数与每张 2.35:1 海报横幅的作品数量，避免刷屏与截断。",
        [
            field("max_messages", "单次推送最多消息条数", type="number",
                  hint="1～10，默认 2（电影/剧集各 1 条）；设为 1 时合并为每天 1 条总榜。"),
            field("page_size", "每条卡片展示作品数", type="number",
                  hint="1～8，默认 5（与 2.35:1 五联海报横幅最佳匹配）。"),
            field("movie_limit", "H5 完整电影榜数量", type="number", hint="点击卡片进入 H5 页面后展示的总数（默认 10）。"),
            field("tv_limit", "H5 完整电视剧榜数量", type="number", hint="点击卡片进入 H5 页面后展示的总数（默认 10）。"),
            field("schedule_mode", "定时方式", "VSelect",
                  [dict(title="指定时间 / Cron", value="cron"), dict(title="固定间隔", value="interval")]),
            field("cron", "Cron 表达式", hint="每天 20:00：0 20 * * *；每周一 09:00：0 9 * * mon。"),
            field("interval_hours", "推送间隔（小时）", type="number"),
            field("window_hours", "统计窗口（小时）", type="number", hint="默认 24 小时；周榜可填 168。"),
            field("changed_only", "榜单未变化时不推送", "VSwitch", md=12),
        ],
    )

    weight_card = section(
        "榜单权重与过滤策略",
        "推荐直接使用策略预设；选择“自定义权重”时，下方各项详细权重生效。",
        [
            field("preset", "榜单权重策略预设", "VSelect", [
                dict(title="新热好片均衡（推荐）", value="balanced"),
                dict(title="高分口碑优先（豆瓣/TMDB 加权）", value="rating"),
                dict(title="当季新片优先（最新热种冲榜）", value="fresh"),
                dict(title="自定义权重（使用下方手动数值）", value="custom"),
            ], hint="非自定义模式下自动套用推荐配比，无需逐个微调下方权重。", md=12),
            field("min_rating", "最低评分过滤", type="number", hint="0～10，默认 0（不过滤）；建议 6.0 过滤低分片。"),
            field("min_sites", "最低跨站数", type="number", hint="1～20，默认 1；站点 ≥ 3 个时可设 2 过滤单站冷门片。"),
            field("year_decay", "启用发行年份衰减", "VSwitch", hint="抑制多年前老片单站洗版霸榜；高分 4K 经典保留“经典洗版”加权。"),
            field("half_life", "发种新鲜度半衰期（小时）", type="number"),
            field("cross_site_boost", "自定义：跨站共识加分", type="number", hint="0～100，默认 15；多站同发加权。"),
            field("rating_weight", "自定义：外部评分权重", type="number", hint="0～100，默认 20；结合豆瓣/TMDB 评分。"),
            field("weight_peers", "自定义：下载中人数权重", type="number", md=3),
            field("weight_seeders", "自定义：做种人数权重", type="number", md=3),
            field("weight_grabs", "自定义：累计完成权重", type="number", md=3),
            field("weight_freshness", "自定义：发布时间权重", type="number", md=3),
        ],
    )

    pref_card = section(
        "代表版本优选与关键词筛选",
        "决定同一部作品在多站、多分辨率并存时优先展示哪个版本（不影响作品排名）。",
        [
            field("preferences", "版本优选顺序", "VSelect", [dict(title=t, value=v) for t, v in (
                ("活跃度（榜单得分）", "activity"), ("质量", "quality"), ("分辨率", "resolution"),
                ("特效", "effect"), ("字幕", "subtitle"), ("制作组", "group"), ("站点", "site"),
                ("做种人数", "seeders"), ("下载中人数", "peers"))],
                hint="按选择先后顺序优选。", multiple=True, chips=True, md=12),
            *[field(f"order_{key}", f"{label}优先顺序", hint="逗号分隔，从左到右优先；留空不偏好。")
              for key, label in (("quality", "质量"), ("resolution", "分辨率"), ("effect", "特效"),
                                 ("subtitle", "字幕"), ("group", "制作组"), ("site", "站点名称或 ID"))],
            field("include", "必须包含任一关键词", hint="逗号分隔；留空不过滤。"),
            field("exclude", "排除关键词", hint="逗号分隔。"),
        ],
    )

    advanced_card = section(
        "自动订阅与高级设置",
        "配置公网访问地址、自动订阅及特殊站点缺失字段兜底。",
        [
            field("auto_subscribe", "自动订阅", "VSwitch", md=4, hint="开启后可能触发系统搜索和下载。"),
            field("auto_movie", "自动订阅电影", "VSwitch", md=4),
            field("auto_tv", "自动订阅电视剧", "VSwitch", md=4),
            field("auto_top", "各榜前 N 名可自动订阅", type="number"),
            field("auto_limit", "每批最多新增订阅数", type="number"),
            field("public_url", "MoviePilot 访问地址", hint="例如 https://mp.example.com；空值使用系统地址。"),
            field("link_days", "榜单链接有效天数", type="number"),
            field("sample_minutes", "读取缓存间隔（分钟）", type="number"),
            field("retention_days", "快照保留天数", type="number", hint="自动不短于统计窗口；最多 30 天。"),
            *[field(f"missing_{metric}_sites", f"不提供{label}的站点", "VSelect", site_items,
                    hint="只选择已确认不提供该指标的站点。", multiple=True, chips=True)
              for metric, label in (("seeders", "做种人数"), ("peers", "下载中人数"), ("grabs", "累计完成次数"))],
            field("font_path", "海报中文字体路径", hint="留空自动查找系统或缓存的中文字体。"),
            field("callback_users", "消息内操作用户白名单", "VTextarea", md=12,
                  hint="每行一个 渠道:用户ID，例如 Telegram:123456。留空使用网页登录后订阅。"),
        ],
    )
    for metric in ("seeders", "peers", "grabs"):
        defaults[f"missing_{metric}_sites"] = []

    return [dict(component="VForm", content=[basic_card, push_card, weight_card, pref_card, advanced_card])], defaults
