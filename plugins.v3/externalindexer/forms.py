"""外站索引扩展：按所需凭据类型分组的分块 VCard 配置表单。"""
from __future__ import annotations

from .config import SITE_MAP, SITE_SPECS

API_KEY_SITES = ("ptp", "btn", "bhd", "blu", "acm", "ant", "red")
USER_PASSKEY_SITES = ("hdb", "fl")
COOKIE_SITES = ("ar", "hdf", "hdspace", "hdt", "ipt", "bluebird")


def form():
    """构建分块 VCard 配置表单：全局与全选、API Key 类、Username+Passkey 类、Cookie 类。"""
    defaults: dict = {
        "enabled": False,
        "select_all_sites": False,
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

    auth_badge = {}
    for k in API_KEY_SITES:
        auth_badge[k] = "API Key"
    for k in USER_PASSKEY_SITES:
        auth_badge[k] = "用户名+Passkey"
    for k in COOKIE_SITES:
        auth_badge[k] = "Cookie"

    site_items = [
        dict(title=f"{s.short} · {s.name}（{auth_badge[s.key]} · {s.categories}）", value=s.key)
        for s in SITE_SPECS
    ]

    global_card = section(
        "基础设置、全选站点与固定代理",
        "所有站点均强制串行限频、遇 429/403/CF 盾自动熔断、默认禁止后台扫首页；保存后凭据与流控会自动同步到“站点管理”。",
        [
            field("enabled", "启用插件", "VSwitch", md=3),
            field("select_all_sites", "全选全部 15 个站点", "VSwitch", md=3,
                  hint="开启后自动启用全部 15 个站点，无需逐个勾选。"),
            field("timeout", "请求超时（秒）", type="number", md=3, hint="5～60，默认 20。"),
            field("extra_min_interval", "额外请求间隔（秒）", type="number", md=3,
                  hint="在硬安全下限上叠加的保守间隔（0～60）。"),
            field("enabled_sites", "指定启用的站点（未开启全选时生效）", "VSelect", site_items,
                  multiple=True, chips=True, md=12,
                  hint="仅选中的站点会同步到站点管理并接管搜索；TL 与朱雀请直接使用 MoviePilot 原生适配。"),
            field("proxy_url", "专用固定代理地址（推荐）", md=12,
                  hint="例如 http://127.0.0.1:7890 或 socks5://...；留空使用系统代理。切勿对 PTP/BTN 使用自动切节点的机场。"),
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

    def group_fields(keys: tuple[str, ...]) -> list[dict]:
        cols: list[dict] = []
        for key in keys:
            spec = SITE_MAP[key]
            fields_for_site = spec.auth_fields
            # 单字段站点（如纯 Cookie 或纯 API Key）一行占 6 列，双字段站点成对并排更整齐
            for idx, auth in enumerate(fields_for_site):
                label_text, input_type = auth_labels[auth]
                cols.append(field(
                    f"{spec.key}_{auth}",
                    f"{spec.short}（{spec.name}）· {label_text}",
                    type=input_type,
                    hint=spec.note if idx == 0 else "",
                    md=6,
                ))
        return cols

    api_key_card = section(
        "API Key / Token 类站点（免 Cookie）",
        "涵盖 PTP / BTN / BHD / BLU / ACM / ANT / RED：填写官方 API Key / Token 即可，绝不抓取网页。",
        group_fields(API_KEY_SITES),
    )

    passkey_card = section(
        "Username + Passkey 类站点（免 Cookie）",
        "涵盖 HDB / FL：填写站点用户名与 Passkey，直接调用官方 JSON API。",
        group_fields(USER_PASSKEY_SITES),
    )

    cookie_card = section(
        "Cookie 类站点",
        "涵盖 AR / HD-F / HD-Space / HD-T / IPT / BlueBird：填写浏览器 Cookie，保存后会自动同步至“站点管理”。",
        group_fields(COOKIE_SITES),
    )

    return [dict(component="VForm", content=[global_card, api_key_card, passkey_card, cookie_card])], defaults
