"""MoviePilot V3 宿主适配层：隔离宿主导入，确保纯离线单测稳定运行。"""
from __future__ import annotations

import importlib
from typing import Any, Optional
from urllib.parse import urlsplit


def symbol(modules: tuple[str, ...], name: str, required: bool = True):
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
    if required:
        raise ImportError(f"MoviePilot 缺少所需接口 {name}")
    return None


PluginBase = symbol(("app.sdk.plugin", "app.plugins"), "_PluginBase")
settings = symbol(("app.sdk.config", "app.core.config"), "settings")
logger = symbol(("app.sdk.logging", "app.runtime.log", "app.log"), "logger")
MessageType = symbol(("app.schemas.types",), "MessageType")
MetaInfo = symbol(("app.domain.metainfo", "app.core.metainfo"), "MetaInfo", required=False)
add_plugin_once_job = symbol(("app.sdk.scheduler",), "add_plugin_once_job", required=False)


class Host:
    """封装站点列表读取、种子浏览、媒体识别（含海报/剧照/评分/剧情）与图片下载。"""

    def list_sites(self) -> list[dict[str, Any]]:
        """获取所有启用且可浏览的站点索引。"""
        helper_cls = symbol(("app.sdk.network", "app.helper.sites", "app.application.site.sites"), "SitesHelper", required=False)
        if not helper_cls:
            return []
        try:
            indexers = helper_cls().get_indexers() or []
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for idx in indexers:
            if not isinstance(idx, dict):
                continue
            if idx.get("is_active") is False:
                continue
            out.append(idx)
        return out

    def browse_site(self, domain: str, keyword: Optional[str] = None) -> list[Any]:
        """复用宿主 TorrentsChain().browse() 浏览站点结果（裸域名 + page=0；keyword 为空时拉取首页最新种子）。"""
        raw = str(domain or "").strip()
        bare = (urlsplit(raw).hostname if "://" in raw else raw.split("/")[0]) or ""
        bare = bare.strip().lower()
        if not bare:
            return []
        chain_cls = symbol(("app.chain.torrents",), "TorrentsChain", required=False)
        if not chain_cls:
            return []
        try:
            kw = str(keyword or "").strip() or None
            if kw:
                return list(chain_cls().browse(domain=bare, keyword=kw, page=0) or [])
            return list(chain_cls().browse(domain=bare, page=0) or [])
        except Exception as err:
            logger.warning("【特效字幕监控 Pro】浏览站点 %s（%s）失败：%s", bare, keyword or "首页最新", err)
            return []

    def recognize_media(self, title: str) -> dict[str, Any]:
        """复用宿主 MetaInfo + MediaChain 识别中文片名、年份、评分、剧情、海报与剧照。"""
        if not MetaInfo or not title:
            return {}
        try:
            meta = MetaInfo(title=title)
        except Exception:
            return {}
        raw_name = str(getattr(meta, "name", "") or "").strip()
        if not raw_name:
            return {}
        chain_cls = symbol(("app.chain.media",), "MediaChain", required=False)
        if not chain_cls:
            return {}
        try:
            media = chain_cls().recognize_media(meta=meta)
        except Exception:
            return {}
        if not media:
            return {}
        cn_title = str(getattr(media, "title", "") or "").strip()
        meta_cn = str(getattr(meta, "cn_name", "") or "").strip()
        if meta_cn and (not cn_title or cn_title.casefold() == raw_name.casefold()):
            cn_title = meta_cn
        poster = ""
        backdrop = ""
        if hasattr(media, "get_poster_image"):
            try:
                poster = str(media.get_poster_image() or "").strip()
            except Exception:
                poster = ""
        if not poster:
            poster = str(getattr(media, "poster_path", "") or "").strip()
        if hasattr(media, "get_backdrop_image"):
            try:
                backdrop = str(media.get_backdrop_image() or "").strip()
            except Exception:
                backdrop = ""
        if not backdrop:
            backdrop = str(getattr(media, "backdrop_path", "") or "").strip()
        se_parts = [str(getattr(meta, "season", "") or "").strip(), str(getattr(meta, "episode", "") or "").strip()]
        season_episode = " ".join(p for p in se_parts if p)
        return dict(
            cn_title=cn_title,
            year=str(getattr(media, "year", "") or getattr(meta, "year", "") or "").strip(),
            tmdb_id=str(getattr(media, "tmdb_id", "") or "").strip(),
            imdb_id=str(getattr(media, "imdb_id", "") or "").strip(),
            mtype=str(getattr(getattr(media, "type", None), "value", getattr(media, "type", "")) or "").strip(),
            rating=getattr(media, "vote_average", None),
            overview=str(getattr(media, "overview", "") or "").strip(),
            poster=poster,
            backdrop=backdrop,
            season_episode=season_episode,
        )

    def download_image(self, url: str, timeout: int = 12) -> Optional[bytes]:
        """复用宿主 RequestUtils + 系统代理下载海报/剧照与开源中文字体，兼容豆瓣防盗链与重定向。"""
        text = str(url or "").strip()
        if not text:
            return None
        if text.startswith("/"):
            domain = str(getattr(settings, "TMDB_IMAGE_DOMAIN", "") or "image.tmdb.org").strip()
            text = f"https://{domain}/t/p/w500{text}"
        request_cls = symbol(("app.sdk.network", "app.utils.http"), "RequestUtils", required=False)
        if not request_cls:
            return None
        is_font = text.lower().endswith((".otf", ".ttf", ".ttc"))
        headers: dict[str, str] = {}
        if "doubanio.com" in text:
            headers["Referer"] = "https://movie.douban.com/"
        kwargs: dict[str, Any] = dict(timeout=25 if is_font else timeout, headers=headers or None)
        proxies = getattr(settings, "PROXY", None)
        if proxies:
            kwargs["proxies"] = proxies
        ua = getattr(settings, "USER_AGENT", None)
        if ua:
            kwargs["ua"] = ua
        try:
            resp = request_cls(**kwargs).get_res(url=text, allow_redirects=True)
            if resp is not None and int(getattr(resp, "status_code", 0) or 0) == 200:
                data = getattr(resp, "content", None)
                return bytes(data) if isinstance(data, (bytes, bytearray)) and data else None
        except Exception:
            return None
        return None
