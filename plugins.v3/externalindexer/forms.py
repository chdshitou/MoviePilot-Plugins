"""外站索引扩展：分块 VCard 配置表单（按安全等级分层展示）。"""
from __future__ import annotations

from .config import SITE_SPECS


def form():
    """构建分块 VCard 配置表单：全局与固定代理、Tier 1 大站、Tier 2 API 站、Tier 3 HTML 站。"""
    defaults: dict = {
        "enabled": False,
        "enabled_sites": [],
        "proxy_url": "",
        "timeout": 20,
        "extra_min_interval": 0,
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

    tier_labels = {"tier1_api": "Tier1 官方API", "tier2_api": "Tier2 官方API", "tier3_html": "Tier3 Cookie"}
    site_items = [
        dict(title=f"{s.short} · {s.name}（{tier_labels[s.tier]} · {s.categories}）", value=s.key)
        for s in SITE_SPECS
    ]

    global_card = section(
        "全局开关、固定代理与启用站点",
        "站号安全第一：所有站点强制串行限频、遇 429/403/CF 盾自动熔断、默认禁止后台扫首页。建议配置固定出口代理。",
        [
            field("enabled", "启用插件", "VSwitch", md=4),
            field("timeout", "请求超时（秒）", type="number", md=4, hint="5～60，默认 20。"),
            field("extra_min_interval", "额外请求间隔（秒）", type="number", md=4,
                  hint="在硬安全下限上叠加的保守间隔（0～60），只会更安全。"),
            field("proxy_url", "专用固定代理地址（推荐）", md=12,
                  hint="例如 http://127.0.0.1:7890 或 socks5://...；留空使用系统代理。切勿对 PTP/BTN 使用自动切节点的机场。"),
            field("enabled_sites", "启用接入的站点", "VSelect", site_items,
                  multiple=True, chips=True, md=12,
                  hint="仅选中的站点会注册到系统索引器并接管检索；TL 与朱雀请直接使用 MoviePilot 原生适配。"),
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

    def tier_fields(tier: str) -> list[dict]:
        cols: list[dict] = []
        for spec in SITE_SPECS:
            if spec.tier != tier:
                continue
            for auth in spec.auth_fields:
                label_text, input_type = auth_labels[auth]
                cols.append(field(
                    f"{spec.key}_{auth}",
                    f"{spec.short} · {label_text}",
                    type=input_type,
                    hint=spec.note if auth == spec.auth_fields[0] else "",
                    md=6,
                ))
        return cols

    tier1_card = section(
        "Tier 1 · 珍贵大站凭据（PTP / BTN / HDB / BHD）",
        "100% 走官方 API，绝不抓 HTML、绝不扫首页；每站硬限 ≤60 次/小时、串行间隔 ≥5 秒。",
        tier_fields("tier1_api"),
    )
    tier2_card = section(
        "Tier 2 · 官方 API 站凭据（BLU / ACM / FL / ANT / AR / RED）",
        "走 Unit3D / FileList / Gazelle 官方 JSON 接口；RED 额外遵循 ≤4 次/10 秒短窗限频。",
        tier_fields("tier2_api"),
    )
    tier3_card = section(
        "Tier 3 · Cookie HTML 站凭据（HD-F / HD-Space / HD-T / IPT / BlueBird）",
        "保守低频检索（≤40 次/小时、间隔 ≥5 秒），遇 403 或 Cloudflare 盾自动熔断冷却。",
        tier_fields("tier3_html"),
    )

    return [dict(component="VForm", content=[global_card, tier1_card, tier2_card, tier3_card])], defaults
