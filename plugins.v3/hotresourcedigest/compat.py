"""V3 早期与当前 SDK 的差异集中在此处，业务模块不依赖宿主内部存储。"""
from __future__ import annotations

import importlib
from typing import Any

from .core import safe_url, value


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
MediaType = symbol(("app.schemas.types",), "MediaType")
MediaSource = symbol(("app.schemas.types",), "MediaSource")
NotificationChannel = symbol(("app.schemas.types",), "NotificationChannel") if hasattr(
    importlib.import_module("app.schemas.types"), "NotificationChannel") else symbol(("app.schemas.types",), "MessageChannel")
MessageType = symbol(("app.schemas.types",), "MessageType") if hasattr(
    importlib.import_module("app.schemas.types"), "MessageType") else symbol(("app.schemas.types",), "NotificationType")
# 这两个版本均由宿主依赖完成实际账号有效性校验，不能只信任 JWT 自报字段。
require_admin = symbol(("app.api.dependencies.auth",), "get_current_active_superuser")


class Host:
    """封装资源缓存、站点、媒体信息与订阅公开接口。"""

    def sites(self) -> list[dict]:
        """读取已配置站点，仅返回表单需要的标识与名称。"""
        helper = symbol(("app.sdk.network", "app.helper.sites"), "SitesHelper")()
        return [dict(id=int(value(s, "id")), name=str(value(s, "name"))) for s in helper.get_indexers()]

    def caches(self, mode: str) -> list[tuple[str, dict]]:
        """读取当前或指定来源的缓存，不触发站点抓取。"""
        chain = symbol(("app.chain.torrents",), "TorrentsChain")()
        sources = ("spider", "rss") if mode == "both" else (mode,)
        return [(s if s != "auto" else ("rss" if "rss" in str(chain.cache_file) else "spider"),
                 chain.get_torrents() if s == "auto" else chain.get_torrents(stype=s)) for s in sources]

    def base_url(self) -> str:
        """兼容宿主 MP_DOMAIN 可调用对象与普通字符串。"""
        domain = getattr(settings, "MP_DOMAIN", "")
        return safe_url(domain("") if callable(domain) else domain).rstrip("/")

    def image_domain(self) -> str:
        """读取宿主配置的 TMDB 图片域名，默认 image.tmdb.org。"""
        domain = str(getattr(settings, "TMDB_IMAGE_DOMAIN", "") or "image.tmdb.org").strip()
        domain = domain.removeprefix("https://").removeprefix("http://").strip("/")
        return domain or "image.tmdb.org"

    def has_proxy(self) -> bool:
        """判断宿主是否配置了网络代理。"""
        return bool(getattr(settings, "PROXY", None))

    def download_image(self, url: str) -> bytes:
        """使用宿主网络与代理配置下载有限大小的海报，兼容豆瓣防盗链与重定向。"""
        request = symbol(("app.sdk.network", "app.utils.http"), "RequestUtils")
        headers = {}
        if "doubanio.com" in url:
            headers["Referer"] = "https://movie.douban.com/"
        proxies = getattr(settings, "PROXY", None)
        ua = getattr(settings, "USER_AGENT", None)
        kwargs = dict(timeout=12, headers=headers or None)
        if proxies:
            kwargs["proxies"] = proxies
        if ua:
            kwargs["ua"] = ua
        response = request(**kwargs).get_res(url=url, allow_redirects=True, stream=True)
        if response is None:
            return b""
        try:
            if response.status_code != 200:
                return b""
            content_type = str(response.headers.get("Content-Type", ""))
            if content_type and not content_type.startswith("image/") and "octet-stream" not in content_type:
                return b""
            result = bytearray()
            for part in response.iter_content(chunk_size=65536):
                result.extend(part)
                if len(result) > 5 * 1024 * 1024:
                    return b""
            return bytes(result)
        finally:
            response.close()

    def download_font(self, url: str) -> bytes:
        """在容器缺少中文字体时，通过宿主网络配置下载一次开源中文字体缓存。"""
        request = symbol(("app.sdk.network", "app.utils.http"), "RequestUtils")
        proxies = getattr(settings, "PROXY", None)
        kwargs = dict(timeout=25)
        if proxies:
            kwargs["proxies"] = proxies
        response = request(**kwargs).get_res(url=url, allow_redirects=True, stream=True)
        if response is None:
            return b""
        try:
            if response.status_code != 200:
                return b""
            result = bytearray()
            for part in response.iter_content(chunk_size=65536):
                result.extend(part)
                if len(result) > 25 * 1024 * 1024:
                    return b""
            return bytes(result)
        finally:
            response.close()

    def recognize(self, resource: dict):
        """按明确身份读取媒体信息，绝不按相似标题重新选片。"""
        if not resource.get("source") or not resource.get("media_id"):
            return None
        chain = symbol(("app.chain.media",), "MediaChain")()
        return chain.recognize_media(mtype=MediaType.MOVIE if resource["kind"] == "movie" else MediaType.TV,
            media_source=MediaSource(resource["source"]), media_id=resource["media_id"])

    def details(self, resource: dict) -> dict:
        """补充简介、海报和演职员；不暴露原始媒体载荷。"""
        media = self.recognize(resource)
        if not media:
            return {}
        actors = value(media, "actors", []) or []
        directors = value(media, "directors", []) or []
        raw_poster = ""
        if hasattr(media, "get_poster_image") and callable(media.get_poster_image):
            try:
                raw_poster = media.get_poster_image() or ""
            except Exception:
                raw_poster = ""
        if not raw_poster:
            raw_poster = str(value(media, "poster_path") or "")
        if raw_poster.startswith("/"):
            raw_poster = f"https://{self.image_domain()}/t/p/w500{raw_poster}"
        return dict(overview=str(value(media, "overview") or ""), poster=safe_url(raw_poster),
            rating=value(media, "vote_average"), rating_source=resource["source"],
            actors=[str(value(p, "name", p)) for p in actors[:8]],
            directors=[str(value(p, "name", p)) for p in directors[:4]])

    def existing_subscription(self, resource: dict):
        """每次操作查询宿主，重启或上次返回不确定时也不会依赖插件旧状态。"""
        query = importlib.import_module("app.sdk.queries")
        filters: dict[str, Any] = dict(media_source=resource["source"], media_id=resource["media_id"],
            media_types=[MediaType.MOVIE if resource["kind"] == "movie" else MediaType.TV])
        if resource["kind"] == "tv":
            filters["season"] = resource["season"]
        result = query.list_subscriptions(filters=filters, page={"page": 1, "count": 1})
        return result.items[0] if result.items else None

    def media_status(self, resource: dict) -> str:
        """查询作品是否已订阅或已完整入库，无法确认时返回空字符串。"""
        if not resource.get("source") or not resource.get("media_id"):
            return ""
        if resource.get("kind") == "tv" and resource.get("season") is None:
            return ""
        try:
            if self.existing_subscription(resource):
                return "subscribed"
            media = self.recognize(resource)
            if not media:
                return ""
            chain = symbol(("app.chain.media",), "MediaChain")()
            exists = chain.media_exists(mediainfo=media)
            if not exists:
                return ""
            if resource.get("kind") == "movie":
                return "library"
            expected = (value(media, "seasons", {}) or {}).get(resource["season"], [])
            actual = (value(exists, "seasons", {}) or {}).get(resource["season"], [])
            if expected and set(expected).issubset(set(actual)):
                return "library"
        except Exception:
            return ""
        return ""

    def subscribe(self, resource: dict) -> dict:
        """沿用系统站点及质量规则创建订阅，并跳过已确认满足的媒体。"""
        if not resource["source"] or not resource["media_id"]:
            return dict(status="skipped", message="媒体身份未识别，不能订阅")
        if resource["kind"] == "tv" and resource["season"] is None:
            return dict(status="skipped", message="季号不明确，不能自动选定订阅季")
        existing = self.existing_subscription(resource)
        if existing:
            return dict(status="existing", id=value(existing, "id"), message="已订阅")
        media = self.recognize(resource)
        if not media:
            return dict(status="skipped", message="无法确认媒体信息")
        chain = symbol(("app.chain.media",), "MediaChain")()
        exists = chain.media_exists(mediainfo=media)
        if exists:
            if resource["kind"] == "movie":
                return dict(status="library", message="媒体库中已存在")
            expected = (value(media, "seasons", {}) or {}).get(resource["season"], [])
            actual = (value(exists, "seasons", {}) or {}).get(resource["season"], [])
            if expected and set(expected).issubset(set(actual)):
                return dict(status="library", message="该季已完整入库")
        subscriber = symbol(("app.chain.subscribe", "app.chain.subscribe.facade"), "SubscribeChain")()
        sid, message = subscriber.add(title=resource["title"], year=resource["year"],
            mtype=MediaType.MOVIE if resource["kind"] == "movie" else MediaType.TV,
            media_source=MediaSource(resource["source"]), media_id=resource["media_id"],
            season=resource["season"], exist_ok=False, message=False)
        status = "existing" if sid and "已存在" in str(message) else ("created" if sid else "failed")
        return dict(status=status, id=sid, message=message or ("订阅成功" if sid else "订阅失败"))

    def capabilities(self) -> dict:
        """返回接口诊断，接口可用不等于已完成真实渠道联调。"""
        return dict(cache=True, subscriptions=True, callback_event=hasattr(EventType, "MessageAction"),
                    channels=[c.value for c in NotificationChannel])
