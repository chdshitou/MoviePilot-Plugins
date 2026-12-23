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
MediaSource = symbol(("app.schemas.types",), "MediaSource")
TorrentInfo = symbol(("app.sdk.media", "app.core.context"), "TorrentInfo")
require_admin = symbol(("app.api.dependencies.auth",), "get_current_active_superuser")


class Host:
    """封装 SitesHelper 索引注册与带独立固定代理的 HTTP 请求。"""

    def add_indexer(self, domain: str, indexer: dict) -> None:
        helper = symbol(("app.sdk.network", "app.helper.sites"), "SitesHelper")()
        helper.add_indexer(domain, indexer)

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
