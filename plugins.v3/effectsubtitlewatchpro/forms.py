"""特效字幕监控 Pro 表单定义（分块卡片布局 + 方案 B 自适应图文推送配置）。"""
from __future__ import annotations

from typing import Any


def form(site_options: list[dict[str, Any]]):
    defaults: dict[str, Any] = {
        "enabled": False,
        "notify": True,
        "run_once": False,
        "interval_minutes": 360,
        "single_card_limit": 3,
        "max_items": 10,
        "base_url": "",
        "sites": [],
        "keywords": "特效",
        "match_scope": "all",
        "exclude_words": "求片,求字幕",
        "baseline_on_first_run": True,
        "notify_new_site": False,
    }

    def field(model: str, label: str, component: str = "VTextField", items=None, hint: str = "", md: int = 6, **props):
        opts = dict(model=model, label=label, **props)
        if items is not None:
            opts["items"] = items
        if hint:
            opts.update(hint=hint, **{"persistent-hint": True})
        return dict(component="VCol", props={"cols": 12, "md": md},
                    content=[dict(component=component, props=opts)])

    def section(title: str, subtitle: str, cols: list[dict]):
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

    push_card = section(
        "基础设置与图文推送（方案 B · 混合自适应）",
        "命中作品 ≤ 阈值时逐部发送独立海报+剧情图文卡片；超过阈值时自动切换为 1 条 2.35:1 多海报拼图汇总消息，防刷屏。",
        [
            field("enabled", "启用插件", "VSwitch", md=3),
            field("notify", "发送图文通知", "VSwitch", md=3),
            field("run_once", "保存后立即运行一次", "VSwitch", md=3, hint="执行完自动复位。"),
            field("baseline_on_first_run", "首次运行仅建基线", "VSwitch", md=3, hint="避免首次全量历史推送。"),
            field("interval_minutes", "检查间隔（分钟）", type="number", md=4, hint="建议 180～720，默认 360（6 小时）。"),
            field("single_card_limit", "单发图文卡片阈值（部）", type="number", md=4,
                  hint="默认 3：≤3 部逐条发独立图文，>3 部自动拼图汇总为 1 条。"),
            field("max_items", "汇总最多展示作品数", type="number", md=4, hint="默认 10，防微信文本过长截断。"),
            field("base_url", "外网访问地址（可选，用于多图拼图封面）", md=12,
                  hint="留空自动读取系统 MOVIEPILOT_URL；若未配置公网地址，汇总模式自动回退使用首部作品 TMDB 剧照。"),
        ],
    )

    scope_items = [
        dict(title="标题 + 副标题 + 标签（推荐）", value="all"),
        dict(title="仅主标题", value="title"),
        dict(title="仅副标题与标签", value="subtitle"),
    ]
    filter_card = section(
        "监控站点与过滤条件",
        "复用宿主站点浏览链路（不下载、不订阅）；同作品多清晰度与多站点自动聚合。",
        [
            field("sites", "监控站点（留空表示全部已启用站点）", "VSelect", site_options,
                  multiple=True, chips=True, md=12),
            field("keywords", "匹配关键词（逗号分隔）", md=6, hint="默认：特效；可添加 特效字幕,ASS 等。"),
            field("match_scope", "匹配范围", "VSelect", scope_items, md=6),
            field("exclude_words", "排除词（逗号分隔）", md=8, hint="命中任意排除词则跳过，默认：求片,求字幕。"),
            field("notify_new_site", "老资源新增站点时也通知", "VSwitch", md=4),
        ],
    )

    credit_alert = dict(
        component="VAlert",
        props={"type": "info", "variant": "tonal", "class": "mb-2"},
        text="基于 zkmydgth/moviepilot-plugins（EffectSubtitleWatch，GPL-3.0）二次开发，升级为按作品聚合与方案 B 混合自适应图文推送。",
    )

    return [dict(component="VForm", content=[push_card, filter_card, credit_alert])], defaults
