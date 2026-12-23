"""MoviePilot V3 宿主适配层，兼容 app.sdk.* 与历史公开入口。"""
from __future__ import annotations

import importlib
from typing import Any, Optional

from .adapters import RequestSpec


def symbol(modules: tuple[str, ...], name: str):
    """按稳定 SDK、历史公开入口顺序解析符号。"""
    for module in modules:
        try:
            loaded = importlib.import_module(module)
        except ModuleNotFoundError as error:
            if error.name == module or module.startswith(str(error.name) + "."):
                continue
            raise
        if hasattr(loaded, name):
            return getattr(loaded, name)
    raise ImportError(f"MoviePilot 缺少所需接口 {name}")


PluginBase = symbol(("app.sdk.plugin", "app.plugins"), "_PluginBase")
settings = symbol(("app.sdk.config", "app.core.config"), "settings")
logger = symbol(("app.sdk.logging", "app.log"), "logger")
eventmanager = symbol(("app.sdk.events", "app.core.event"), "eventmanager")
EventType = symbol(("app.schemas.types",), "EventType")
MediaSource = symbol(("app.schemas.types",), "MediaSource")
TorrentInfo = symbol(("app.sdk.media", "app.core.context"), "TorrentInfo")
require_admin = symbol(("app.api.dependencies.auth",), "get_current_active_superuser")


class Host:
    """封装 SitesHelper 索引注册、SiteOper 站点表同步与带独立固定代理的 HTTP 请求。"""

    def add_indexer(self, domain: str, indexer: dict) -> None:
        helper = symbol(("app.sdk.network", "app.helper.sites"), "SitesHelper")()
        helper.add_indexer(domain, indexer)

    def sync_site_record(self, domain: str, url: str, name: str, proxy: bool,
                         timeout: int, plugin_name: str, site_key: str) -> tuple[Optional[int], str]:
        """将启用站点写入宿主 SiteOper 站点表，使其出现在站点管理与搜索站点下拉列表中。"""
        site_oper_cls = symbol(("app.db.site_oper",), "SiteOper")
        oper = site_oper_cls()
        site = oper.get_by_domain(domain)
        note_patch = {"managed_by": plugin_name, "site_key": site_key}
        if not site:
            payload = {
                "name": name,
                "domain": domain,
                "url": url,
                "pri": 0,
                "public": 0,
                "proxy": 1 if proxy else 0,
                "rss": "",
                "render": 0,
                "timeout": timeout,
                "is_active": True,
                "note": note_patch,
            }
            oper.add(**payload)
            site = oper.get_by_domain(domain)
            return (int(site.id) if site and getattr(site, "id", None) else None), "created"
        note = getattr(site, "note", None)
        merged_note = {**(note if isinstance(note, dict) else {}), **note_patch}
        changes = {}
        if getattr(site, "name", None) != name:
            changes["name"] = name
        if getattr(site, "url", None) != url:
            changes["url"] = url
        if note != merged_note:
            changes["note"] = merged_note
        if changes:
            oper.update(site.id, changes)
            return int(site.id), "updated"
        return int(site.id), "unchanged"

    def notify_sites_updated(self, plugin_name: str) -> None:
        """通知宿主刷新站点与搜索下拉列表。"""
        eventmanager.send_event(EventType.SiteUpdated, {"plugin_id": plugin_name})

    def execute_request(self, req: RequestSpec, timeout: int = 20, proxy_url: str = "") -> tuple[int, str]:
        """发送单次 HTTP 请求；优先使用插件独立的固定代理，绝不走随机代理池。"""
        request_cls = symbol(("app.sdk.network", "app.utils.http"), "RequestUtils")
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else getattr(settings, "PROXY", None)
        headers = dict(req.headers)
        if "User-Agent" not in headers:
            headers["User-Agent"] = getattr(settings, "USER_AGENT", "MoviePilot/ExternalIndexer")
        kwargs: dict[str, Any] = dict(timeout=timeout, headers=headers)
        if proxies:
            kwargs["proxies"] = proxies
        if req.cookies:
            kwargs["cookies"] = req.cookies
        client = request_cls(**kwargs)
        if req.method.upper() == "POST":
            response = client.post_res(url=req.url, json=req.json_body)
        else:
            response = client.get_res(url=req.url)
        if response is None:
            return 0, ""
        try:
            return int(getattr(response, "status_code", 0) or 0), str(getattr(response, "text", "") or "")
        finally:
            if hasattr(response, "close"):
                response.close()
