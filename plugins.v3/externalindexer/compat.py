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
try:
    SiteUserData = symbol(("app.schemas.site", "app.schemas"), "SiteUserData")
except ImportError:
    SiteUserData = None
try:
    SiteConnectionResult = symbol(("app.application.site.protocol",), "SiteConnectionResult")
except ImportError:
    SiteConnectionResult = None


def build_site_userdata(**fields: Any) -> Any:
    """构造兼容当前 MoviePilot V3 版本的 SiteUserData 实例（自动过滤未知字段）。"""
    if SiteUserData is None:
        return dict(fields)
    allowed = getattr(SiteUserData, "model_fields", None) or getattr(SiteUserData, "__fields__", None)
    payload = {k: v for k, v in fields.items() if (allowed is None or k in allowed)}
    return SiteUserData(**payload)


def build_site_connection_result(supported: bool, success: bool, message: str, cookie_verified: bool = False) -> Any:
    """构造兼容 MoviePilot V3 SiteChain.test() 的 SiteConnectionResult 对象。"""
    if SiteConnectionResult is None:
        return dict(supported=supported, success=success, message=message, cookie_verified=cookie_verified)
    return SiteConnectionResult(
        supported=supported,
        success=success,
        message=message,
        cookie_verified=cookie_verified,
    )


class Host:
    """封装 SitesHelper 索引注册、SiteOper 站点表同步与带独立固定代理的 HTTP 请求。"""

    def add_indexer(self, domain: str, indexer: dict) -> None:
        helper = symbol(("app.sdk.network", "app.helper.sites"), "SitesHelper")()
        helper.add_indexer(domain, indexer)

    def sync_site_record(self, domain: str, url: str, name: str, proxy: bool,
                         timeout: int, plugin_name: str, site_key: str,
                         cookie: str = "", apikey: str = "", token: str = "",
                         ua: str = "", limit_interval: int = 3600,
                         limit_count: int = 60, limit_seconds: int = 5) -> tuple[Optional[int], str]:
        """将启用站点及凭据/流控参数同步写入宿主 SiteOper，确保站点管理与插件配置完全一致。"""
        site_oper_cls = symbol(("app.db.site_oper",), "SiteOper")
        oper = site_oper_cls()
        site = oper.get_by_domain(domain)
        note_patch = {"managed_by": plugin_name, "site_key": site_key}
        effective_ua = ua or getattr(settings, "USER_AGENT", "") or ""
        if not site:
            payload = {
                "name": name,
                "domain": domain,
                "url": url,
                "pri": 1,
                "public": 0,
                "cookie": cookie or None,
                "ua": effective_ua or None,
                "apikey": apikey or None,
                "token": token or None,
                "proxy": 1 if proxy else 0,
                "rss": "",
                "render": 0,
                "limit_interval": int(limit_interval),
                "limit_count": int(limit_count),
                "limit_seconds": int(limit_seconds),
                "timeout": int(timeout),
                "is_active": True,
                "note": note_patch,
            }
            oper.add(**payload)
            site = oper.get_by_domain(domain)
            return (int(site.id) if site and getattr(site, "id", None) else None), "created"
        note = getattr(site, "note", None)
        merged_note = {**(note if isinstance(note, dict) else {}), **note_patch}
        desired = {
            "name": name,
            "url": url,
            "proxy": 1 if proxy else 0,
            "timeout": int(timeout),
            "limit_interval": int(limit_interval),
            "limit_count": int(limit_count),
            "limit_seconds": int(limit_seconds),
            "is_active": True,
            "note": merged_note,
        }
        # 插件内填写了凭据时同步覆盖到站点管理；未填写时保留站点管理已有值（如 CookieCloud 同步的 Cookie）
        if cookie:
            desired["cookie"] = cookie
        if apikey:
            desired["apikey"] = apikey
        if token:
            desired["token"] = token
        if effective_ua and not getattr(site, "ua", None):
            desired["ua"] = effective_ua
        changes = {k: v for k, v in desired.items() if getattr(site, k, None) != v}
        if changes:
            oper.update(site.id, changes)
            return int(site.id), "updated"
        return int(site.id), "unchanged"

    def notify_sites_updated(self, plugin_name: str) -> None:
        """通知宿主刷新站点与搜索下拉列表。"""
        eventmanager.send_event(EventType.SiteUpdated, {"plugin_id": plugin_name})

    def get_site_cookie(self, domain: str) -> str:
        """回退读取站点管理表中的 Cookie（兼容 CookieCloud 同步）。"""
        try:
            site_oper_cls = symbol(("app.db.site_oper",), "SiteOper")
            site = site_oper_cls().get_by_domain(domain)
            return str(getattr(site, "cookie", "") or "").strip() if site else ""
        except Exception:
            return ""

    def system_indexer_sites(self) -> list[int]:
        """读取宿主系统「搜索站点」（IndexerSites）默认选中范围。"""
        try:
            get_cfg = symbol(("app.application.configuration",), "get_configured_system_config")
            cfg_key = symbol(("app.schemas.types",), "SystemConfigKey")
            configured = get_cfg().get(cfg_key.IndexerSites)
            if not isinstance(configured, (list, tuple, set)):
                return []
            out: list[int] = []
            for item in configured:
                try:
                    out.append(int(item))
                except (TypeError, ValueError):
                    continue
            return out
        except Exception:
            return []

    def lookup_media(self, imdb_id: str = "", tmdb_id: str = "", title: str = "", kind: str = "") -> dict[str, Any]:
        """复用宿主 MediaChain（数据源 A）识别中英文片名、ID、评分与简介，零额外配置且不触发豆瓣反爬。"""
        try:
            chain_cls = symbol(("app.chain.media",), "MediaChain")
            media_type_cls = symbol(("app.schemas.types",), "MediaType")
            chain = chain_cls()
            mtype = media_type_cls.TV if kind == "电视剧" else (media_type_cls.MOVIE if kind == "电影" else None)
            media = None
            if tmdb_id and str(tmdb_id).isdigit():
                media = chain.recognize_media(
                    mtype=mtype,
                    media_source=getattr(MediaSource, "TheMovieDb", None) or getattr(MediaSource, "TMDB", None),
                    media_id=str(tmdb_id),
                )
            if not media and imdb_id:
                media = chain.recognize_media(
                    mtype=mtype,
                    media_source=getattr(MediaSource, "IMDb", None) or getattr(MediaSource, "IMDB", None),
                    media_id=str(imdb_id),
                )
            if not media and title and hasattr(chain, "recognize_by_title"):
                media = chain.recognize_by_title(title)
            if not media and title:
                try:
                    meta_cls = symbol(("app.core.metainfo",), "MetaInfo")
                    media = chain.recognize_media(meta=meta_cls(title), mtype=mtype)
                except Exception:
                    media = None
            if not media:
                return {}
            src = str(getattr(getattr(media, "source", None), "value", getattr(media, "source", "")) or "").lower()
            en_title = ""
            for attr in ("en_title", "original_title", "original_name"):
                val = str(getattr(media, attr, "") or "").strip()
                if val and not any("\u4e00" <= ch <= "\u9fff" for ch in val):
                    en_title = val
                    break
            return dict(
                cn_title=str(getattr(media, "title", "") or ""),
                en_title=en_title,
                imdb_id=str(getattr(media, "imdb_id", "") or ""),
                tmdb_id=str(getattr(media, "tmdb_id", "") or ""),
                tvdb_id=str(getattr(media, "tvdb_id", "") or ""),
                year=str(getattr(media, "year", "") or ""),
                rating=getattr(media, "vote_average", None),
                rating_source="douban" if "douban" in src else "tmdb",
                overview=str(getattr(media, "overview", "") or ""),
            )
        except Exception:
            return {}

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
            status = int(getattr(response, "status_code", 0) or 0)
            raw_content = getattr(response, "content", None)
            if isinstance(raw_content, (bytes, bytearray)) and raw_content:
                ct = str((getattr(response, "headers", None) or {}).get("Content-Type", "")).lower()
                if "windows-1251" in ct or b"charset=windows-1251" in raw_content[:2048].lower():
                    body = raw_content.decode("windows-1251", errors="replace")
                else:
                    body = str(getattr(response, "text", "") or "")
            else:
                body = str(getattr(response, "text", "") or "")
            return status, body
        finally:
            if hasattr(response, "close"):
                response.close()
