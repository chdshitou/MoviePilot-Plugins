"""外站索引扩展：清爽折叠式按站点表单（每站独立折叠行，点击即展开填写，无需反复保存刷新）。"""
from __future__ import annotations

from typing import Iterable, Optional

from .config import SITE_SPECS


def form(enabled_sites: Optional[Iterable[str]] = None):
    """构建表单：顶部基础设置 + 15 站紧凑折叠面板（点击任意站点简称即可就地展开配置）。"""
    defaults: dict = {
        "enabled": False,
        "enabled_sites": [],
        "enrich_cn_info": True,
        "proxy_url": "",
        "timeout": 20,
        "extra_min_interval": 0,
        "tier1_browse_cache_hours": 24,
    }
    for spec in SITE_SPECS:
        for attr in ("api_user", "api_key", "username", "passkey", "rss_key", "cookie", "domain"):
            defaults[f"{spec.key}_{attr}"] = ""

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

    site_items = [dict(title=s.short, value=s.key) for s in SITE_SPECS]

    global_card = section(
        "基础设置与启用站点",
        "先勾选要启用的站点，再点击下方对应站点行展开填写凭据；保存后会自动同步至“站点管理”。",
        [
            field("enabled", "启用插件", "VSwitch", md=3),
            field("enrich_cn_info", "浏览补全中文片名与评分", "VSwitch", md=3,
                  hint="复用 MP 自身 TMDB/豆瓣识别 + 30 天缓存，直接显示在 MP 原生浏览副标题中。"),
            field("timeout", "请求超时（秒）", type="number", md=3, hint="5～60，默认 20。"),
            field("tier1_browse_cache_hours", "大站首页缓存（小时）", type="number", md=3,
                  hint="1～168（最多 7 天），默认 24；PTP/BTN/HDB/BHD 仅手动点开首页时请求。"),
            field("enabled_sites", "选择要启用的站点", "VSelect", site_items,
                  multiple=True, chips=True, md=12,
                  hint="仅选中的站点会同步到站点管理并接管检索；TL 与朱雀请直接使用 MoviePilot 原生适配。"),
            field("proxy_url", "专用固定代理地址（推荐）", md=8,
                  hint="例如 http://127.0.0.1:7890 或 socks5://...；留空使用系统代理。"),
            field("extra_min_interval", "额外请求间隔（秒）", type="number", md=4,
                  hint="在硬安全下限上叠加的保守间隔（0～3600）。"),
        ],
    )

    auth_labels = {
        "api_user": ("ApiUser", "password", "api_user", ""),
        "api_key": ("API Key / Token", "password", "api_key", ""),
        "username": ("Username", "text", "username", ""),
        "passkey": ("Passkey", "password", "passkey", ""),
        "rss_key": ("RSS Key（可选，用于免登下载直链）", "password", "rss_key", ""),
        "cookie": ("Cookie", "password", "cookie", ""),
        "stats_cookie": (
            "统计专用 Cookie（可选）",
            "password",
            "cookie",
            "仅手动点击刷新站点数据时用于读取个人统计，绝不定时轮询；搜索与下载仍 100% 走官方 API。",
        ),
    }

    active_set = set(enabled_sites or ())
    panels = []
    # 已启用的站点排在前面，方便一眼找到；全部站点默认折叠，点击即展开
    ordered_specs = sorted(SITE_SPECS, key=lambda s: (0 if s.key in active_set else 1))
    for spec in ordered_specs:
        cols = []
        base_fields = [a for a in spec.auth_fields if a != "stats_cookie"]
        md_size = 12 if len(base_fields) == 1 else 6
        for auth in spec.auth_fields:
            label_text, input_type, attr_name, hint_text = auth_labels[auth]
            col_md = 12 if auth == "stats_cookie" else md_size
            cols.append(field(f"{spec.key}_{attr_name}", label_text, type=input_type, hint=hint_text, md=col_md))
        title_text = f"{spec.short}（已启用）" if spec.key in active_set else spec.short
        panels.append(dict(
            component="VExpansionPanel",
            content=[
                dict(component="VExpansionPanelTitle", text=title_text),
                dict(component="VExpansionPanelText", content=[
                    dict(component="div", props={"class": "text-caption text-medium-emphasis mb-2"},
                         text=f"{spec.domain} · {spec.note}"),
                    dict(component="VRow", content=cols),
                ]),
            ],
        ))

    sites_card = dict(
        component="VCard",
        props={"variant": "outlined", "class": "mb-4"},
        content=[
            dict(component="VCardItem", content=[
                dict(component="VCardTitle", props={"class": "text-subtitle-1 font-weight-bold"}, text="各站点凭据配置"),
                dict(component="VCardSubtitle", text="点击对应站点简称即可展开填写；已启用站点排在最前。"),
            ]),
            dict(component="VCardText", content=[
                dict(component="VExpansionPanels", props={"variant": "accordion", "multiple": True}, content=panels),
            ]),
        ],
    )

    return [dict(component="VForm", content=[global_card, sites_card])], defaults
