"""宿主 Vuetify 配置表单；不另建设置系统。"""
from dataclasses import asdict

from .core import Config


def form(sites: list[dict]):
    """构建站点、定时、排名、展示和订阅配置。"""
    defaults = asdict(Config())
    for key, weight in defaults.pop("weights").items():
        defaults[f"weight_{key}"] = weight
    for key, order in defaults.pop("orders").items():
        defaults[f"order_{key}"] = ",".join(order)
    defaults["metrics_disabled"] = "{}"
    defaults["callback_users"] = ""
    components = []

    def field(model, label, component="VTextField", items=None, hint="", **props):
        """添加具有统一间距的宿主表单项。"""
        options = dict(model=model, label=label, **props)
        if items is not None:
            options["items"] = items
        if hint:
            options.update(hint=hint, **{"persistent-hint": True})
        components.append(dict(component="VCol", props={"cols": 12, "md": 6},
                               content=[dict(component=component, props=options)]))

    field("enabled", "启用插件", "VSwitch")
    field("sites", "参与榜单的站点", "VSelect", [dict(title=s["name"], value=s["id"]) for s in sites],
          hint="至少选择一个站点；不选择不会默认处理全部站点。", multiple=True, chips=True)
    field("scope", "榜单范围", "VSelect", [dict(title="综合榜", value="combined"), dict(title="分站榜", value="site")])
    field("cache_source", "缓存来源", "VSelect", [dict(title=t, value=v) for t, v in
          (("跟随系统", "auto"), ("爬虫缓存", "spider"), ("RSS 缓存", "rss"), ("两种缓存", "both"))])
    for key, label in (("movie_limit", "电影榜数量"), ("tv_limit", "电视剧榜数量")):
        field(key, label, type="number", hint="建议不超过 20 条；消息按页推送。")
    field("window_hours", "统计窗口（小时）", type="number")
    field("sample_minutes", "读取缓存间隔（分钟）", type="number")
    field("retention_days", "快照保留天数", type="number", hint="自动保证不短于统计窗口；最多 30 天。")
    field("schedule_mode", "推送方式", "VSelect", [dict(title="指定时间 / Cron", value="cron"), dict(title="固定间隔", value="interval")])
    field("cron", "Cron 表达式", hint="每天 20:00：0 20 * * *；每周一 09:00：0 9 * * mon。使用宿主时区。")
    field("interval_hours", "推送间隔（小时）", type="number")
    field("page_size", "每条卡片展示作品数", type="number", hint="1～8，默认 5（与 2.35:1 海报横幅最佳匹配）。")
    field("max_messages", "单次推送最多消息条数", type="number", hint="1～10，默认 2（电影/剧集各 1 条）；设为 1 时合并为单条总榜。")
    field("changed_only", "榜单及展示版本未变化时不推送", "VSwitch")
    field("hide_existing", "过滤已入库或已订阅作品", "VSwitch", hint="开启后自动跳过媒体库中已存在或已订阅的作品。")
    for key, label in (("peers", "下载中人数"), ("seeders", "做种人数"), ("grabs", "累计完成次数"), ("freshness", "发布时间")):
        field(f"weight_{key}", f"活跃度权重：{label}", type="number")
    field("half_life", "新鲜度减半时间（小时）", type="number")
    field("year_decay", "启用发行年份衰减", "VSwitch", hint="抑制多年前老片因单站洗版霸榜；高分经典 4K 洗版保留加权。")
    field("cross_site_boost", "跨站共识加分", type="number", hint="0～100，默认 15；多站同时发布的作品优先上榜。")
    field("rating_weight", "外部评分权重", type="number", hint="0～100，默认 20；结合豆瓣/TMDB 评分提升高口碑作品排名。")
    field("min_rating", "最低评分过滤", type="number", hint="0～10，默认 0（不过滤）；例如设 6.0 过滤低分片。")
    field("min_sites", "最低跨站数", type="number", hint="1～20，默认 1；设 2 可过滤仅在单个站点发布的冷门资源。")
    field("preferences", "版本优选顺序", "VSelect", [dict(title=t, value=v) for t, v in (
        ("活跃度（榜单得分）", "activity"), ("质量", "quality"), ("分辨率", "resolution"),
        ("特效", "effect"), ("字幕", "subtitle"), ("制作组", "group"), ("站点", "site"),
        ("做种人数", "seeders"), ("下载中人数", "peers"))],
        hint="按选择先后顺序优选；可移除后重新选择以调整顺序。", multiple=True, chips=True)
    for key, label in (("quality", "质量"), ("resolution", "分辨率"), ("effect", "特效"),
                       ("subtitle", "字幕"), ("group", "制作组"), ("site", "站点名称或 ID")):
        field(f"order_{key}", f"{label}优先顺序", hint="逗号分隔，从左到右优先；空值不设置该参数的偏好。")
    field("include", "必须包含任一关键词", hint="逗号分隔；空值不过滤。")
    field("exclude", "排除关键词", hint="逗号分隔。")
    for metric, label in (("seeders", "做种人数"), ("peers", "下载中人数"), ("grabs", "累计完成次数")):
        field(f"missing_{metric}_sites", f"不提供{label}的站点", "VSelect",
              [dict(title=s["name"], value=s["id"]) for s in sites],
              hint="只选择已确认不提供该指标的站点；RSS 默认不采用人数指标。", multiple=True, chips=True)
        defaults[f"missing_{metric}_sites"] = []
    field("auto_subscribe", "自动订阅", "VSwitch", hint="可能触发系统搜索和下载；站点、质量等沿用系统订阅设置。")
    field("auto_movie", "自动订阅电影", "VSwitch")
    field("auto_tv", "自动订阅电视剧", "VSwitch")
    field("auto_top", "各榜前 N 名可自动订阅", type="number")
    field("auto_limit", "每批最多新增订阅数", type="number")
    field("public_url", "MoviePilot 访问地址", hint="例如 https://mp.example.com；空值使用系统地址。图片及网页链接需接收端可访问。")
    field("link_days", "榜单链接有效天数", type="number")
    field("callback_users", "消息内操作用户白名单", "VTextarea", hint="每行一个 渠道:用户ID，例如 Telegram:123456。空值使用网页按钮并登录订阅。")
    field("font_path", "海报中文字体路径", hint="空值自动查找镜像中的中文字体。")
    return [dict(component="VForm", content=[dict(component="VRow", content=components)])], defaults
