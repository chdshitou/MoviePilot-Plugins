"""外站索引扩展：清爽按站点独立分块表单，仅渲染已启用站点的配置卡片。"""
from __future__ import annotations

from typing import Iterable, Optional

from .config import SITE_MAP, SITE_SPECS


def form(enabled_sites: Optional[Iterable[str]] = None, select_all: bool = False):
    """构建表单：顶部基础设置 + 仅渲染已启用站点的独立卡片（每站一张卡片，自带站点名）。"""
    defaults: dict = {
        "enabled": False,
        "select_all_sites": False,
        "enabled_sites": [],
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

    site_items = [
        dict(title=f"{s.short} · {s.name}（{s.categories}）", value=s.key)
        for s in SITE_SPECS
    ]

    global_card = section(
        "基础设置与启用站点",
        "勾选需要启用的站点并点击“保存”后，下方会自动出现对应站点的独立配置卡片（未启用的站点不展示）。",
        [
            field("enabled", "启用插件", "VSwitch", md=3),
            field("select_all_sites", "全选全部 15 个站点", "VSwitch", md=3,
                  hint="开启并保存后自动展开全部 15 个站点。"),
            field("timeout", "请求超时（秒）", type="number", md=3, hint="5～60，默认 20。"),
            field("tier1_browse_cache_hours", "大站首页缓存（小时）", type="number", md=3,
                  hint="1～168（最多 7 天），默认 24；PTP/BTN/HDB/BHD 仅手动点开首页时请求并缓存。"),
            field("enabled_sites", "选择要启用的站点", "VSelect", site_items,
                  multiple=True, chips=True, md=12,
                  hint="选中后保存即同步到站点管理并展开该站配置；TL 与朱雀请直接使用 MoviePilot 原生适配。"),
            field("proxy_url", "专用固定代理地址（推荐）", md=8,
                  hint="例如 http://127.0.0.1:7890 或 socks5://...；留空使用系统代理。"),
            field("extra_min_interval", "额外请求间隔（秒）", type="number", md=4,
                  hint="在硬安全下限上叠加的保守间隔（0～60）。"),
        ],
    )

    auth_labels = {
        "api_user": ("ApiUser", "password"),
        "api_key": ("API Key / Token", "password"),
        "username": ("Username", "text"),
        "passkey": ("Passkey", "password"),
        "rss_key": ("RSS Key（可选，用于免登下载直链）", "password"),
        "cookie": ("Cookie", "password"),
    }

    active_keys = [s.key for s in SITE_SPECS] if select_all else [
        k for k in (enabled_sites or []) if k in SITE_MAP
    ]

    cards = [global_card]
    if not active_keys:
        cards.append(dict(
            component="VAlert",
            props={"type": "info", "variant": "tonal", "class": "mb-4"},
            text="请先在上方勾选要启用的站点并点击「保存」，重新打开设置页即可为所选站点单独填写凭据。",
        ))
    else:
        for key in active_keys:
            spec = SITE_MAP[key]
            cols = []
            md_size = 12 if len(spec.auth_fields) == 1 else 6
            for auth in spec.auth_fields:
                label_text, input_type = auth_labels[auth]
                cols.append(field(f"{spec.key}_{auth}", label_text, type=input_type, md=md_size))
            cards.append(section(
                f"{spec.short} · {spec.name}",
                f"{spec.domain} · {spec.note}",
                cols,
            ))

    return [dict(component="VForm", content=cards)], defaults
