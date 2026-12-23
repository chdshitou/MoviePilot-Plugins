"""外站索引扩展插件主入口：原生 V3 get_module() 接管 + 五重安全护栏。"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import asdict
from datetime import datetime
import inspect
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import web
from .adapters import AdapterError, ParsedTorrent, SearchQuery, build_request, parse_response
from .compat import Host, MediaSource, PluginBase, TorrentInfo, logger, require_admin, settings
from .config import Config, SITE_MAP, SITE_SPECS, SiteCredential, site_key_from_domain
from .enrich import MetadataEnricher
from .forms import form
from .safety import SafetyBlockedError, SafetyGuard, is_cloudflare_or_block_html, redact


class CooldownResetRequest(BaseModel):
    """管理员解除单站熔断冷却的请求体。"""
    site_key: str = Field(min_length=1, max_length=32)


class BrowseSearchRequest(BaseModel):
    """中文浏览页按需搜索请求体。"""
    site_key: str = Field(default="", max_length=32)
    keyword: str = Field(default="", max_length=200)


class ExternalIndexer(PluginBase):
    """按站号安全第一原则原生接入 15 个外站（官方 API 优先 + 串行限频 + 异常熔断）。"""
    plugin_name = "外站索引扩展"
    plugin_desc = "以站号安全第一为原则，原生接入 PTP/BTN/HDB/BHD/BLU/ACM/FL/ANT/AR/RED 等 15 个外站。"
    plugin_icon = "spider.png"
    plugin_version = "0.2.0"
    plugin_author = "chdshitou"
    author_url = "https://github.com/chdshitou"
    plugin_config_prefix = "externalindexer_"
    plugin_order = 25
    auth_level = 1

    def __init__(self):
        super().__init__()
        self.cfg = Config()
        self.host = Host()
        self.guard = SafetyGuard(self.cfg.policies())
        self.error = ""
        self._registered_domains: set[str] = set()
        self._site_records: dict[str, dict[str, Any]] = {}
        self._recent_logs: deque[str] = deque(maxlen=40)
        self._browse_cache: dict[str, dict[str, Any]] = {}
        self._enricher: Optional[MetadataEnricher] = None

    def _get_enricher(self) -> MetadataEnricher:
        if self._enricher is None:
            cache_path = None
            if hasattr(self, "get_data_path"):
                try:
                    cache_path = Path(self.get_data_path()) / "metadata_cache.json"
                except Exception:
                    cache_path = None
            lookup_fn = getattr(self.host, "lookup_media", None)
            self._enricher = MetadataEnricher(cache_path=cache_path, lookup_fn=lookup_fn)
        return self._enricher

    def api_path(self) -> str:
        prefix = str(getattr(settings, "API_V1_STR", "/api/v1")).rstrip("/")
        return f"{prefix}/plugin/{self.__class__.__name__}"

    def _log(self, level: str, message: str) -> None:
        """同时写入 MoviePilot 插件日志与插件页内存日志环，确保在任何界面都可见且已脱敏。"""
        safe = redact(message, self.cfg.all_secrets())
        line = f"【{self.plugin_name}】{safe}"
        ts = datetime.now().strftime("%H:%M:%S")
        self._recent_logs.appendleft(f"[{ts}] [{level.upper()}] {safe}")
        log_fn = getattr(logger, level, None) or getattr(logger, "info")
        try:
            log_fn(line)
        except Exception:
            pass

    def init_plugin(self, config: Optional[dict] = None):
        """解析配置、重建安全护栏并将已启用站点与凭据同步到宿主 SitesHelper 与 SiteOper。"""
        try:
            cfg = Config.parse(config)
            self.cfg = cfg
            self.guard = SafetyGuard(cfg.policies())
            self.error = ""
            if cfg.enabled and cfg.enabled_sites:
                self._register_indexers()
                names = ", ".join(SITE_MAP[k].short for k in cfg.enabled_sites)
                self._log("info", f"初始化完成，已启用 {len(cfg.enabled_sites)} 个站点：{names}")
            elif cfg.enabled:
                self._log("info", "插件已启用，但尚未勾选任何站点（可打开“全选全部 15 个站点”或手动勾选）")
            else:
                self._log("info", "插件当前处于未启用状态")
        except Exception as err:
            self.error = redact(str(err), self.cfg.all_secrets())
            self._log("error", f"配置加载失败：{self.error}")

    def _register_indexers(self):
        """将已启用站点以裸域名注册进 SitesHelper，并将凭据与流控参数同步写入 SiteOper。"""
        self._registered_domains.clear()
        self._site_records.clear()
        created = updated = unchanged = 0
        policies = self.cfg.policies()
        for site_key in self.cfg.enabled_sites:
            spec = SITE_MAP[site_key]
            cred = self.cfg.credentials[site_key]
            policy = policies[site_key]
            domain_url = self.cfg.effective_domain(site_key)
            bare_domain = (urlsplit(domain_url).hostname or "").lower()
            if not bare_domain:
                continue
            display_name = spec.short
            indexer = {
                "id": f"external_{site_key}",
                "name": display_name,
                "domain": bare_domain,
                "url": domain_url + "/",
                "encoding": "UTF-8",
                "language": "en",
                "public": False,
                "proxy": bool(self.cfg.proxy_url),
                "result_num": 50,
                "timeout": self.cfg.timeout,
                "search": {},
                "external_indexer": True,
                "site_key": site_key,
            }
            try:
                self.host.add_indexer(bare_domain, indexer)
                self._registered_domains.add(bare_domain)
            except Exception as err:
                self._log("warning", f"注册索引器 {spec.short} 失败：{err}")
            site_id: Optional[int] = None
            if hasattr(self.host, "sync_site_record"):
                try:
                    site_id, action = self.host.sync_site_record(
                        domain=bare_domain,
                        url=domain_url + "/",
                        name=display_name,
                        proxy=bool(self.cfg.proxy_url),
                        timeout=self.cfg.timeout,
                        plugin_name=self.plugin_name,
                        site_key=site_key,
                        cookie=cred.cookie,
                        apikey=cred.api_key or cred.passkey,
                        token=cred.api_user or cred.username or cred.rss_key,
                        ua=getattr(settings, "USER_AGENT", "") or "",
                        limit_interval=3600,
                        limit_count=policy.max_per_hour,
                        limit_seconds=int(policy.min_interval_sec),
                    )
                    if action == "created":
                        created += 1
                    elif action == "updated":
                        updated += 1
                    else:
                        unchanged += 1
                except Exception as err:
                    self._log("warning", f"同步站点表 {spec.short} 失败：{err}")
            self._site_records[site_key] = {
                "id": site_id,
                "name": display_name,
                "domain": bare_domain,
                "url": domain_url + "/",
                "site_key": site_key,
                "proxy": bool(self.cfg.proxy_url),
                "cookie": cred.cookie,
                "apikey": cred.api_key or cred.passkey,
                "token": cred.api_user or cred.username or cred.rss_key,
            }
        self._log("info", f"站点管理同步结果：新增 {created}、更新 {updated}、无变更 {unchanged}")
        if created or updated:
            if hasattr(self.host, "notify_sites_updated"):
                try:
                    self.host.notify_sites_updated(self.plugin_name)
                except Exception as err:
                    self._log("warning", f"通知站点刷新失败：{err}")

    def get_state(self) -> bool:
        return self.cfg.enabled and bool(self.cfg.enabled_sites) and not self.error

    def stop_service(self):
        pass

    def get_service(self) -> list[dict]:
        """站号安全第一：不注册后台定时扫站任务。"""
        return []

    def get_command(self) -> list[dict]:
        return []

    def get_form(self):
        return form(enabled_sites=self.cfg.enabled_sites, select_all=self.cfg.select_all_sites)

    def get_module(self) -> Dict[str, Any]:
        """接管宿主检索方法；仅处理本插件托管站点，其他站点原样放行。"""
        return {
            "search_torrents": self.search_torrents,
            "async_search_torrents": self.async_search_torrents,
            "refresh_torrents": self.refresh_torrents,
            "async_refresh_torrents": self.async_refresh_torrents,
        }

    def get_page(self) -> list[dict]:
        """展示各启用站点的实时限频配额、熔断状态及最近运行日志（全部脱敏）。"""
        snap = self.guard.status_snapshot()
        rows = []
        for site_key in self.cfg.enabled_sites:
            spec = SITE_MAP[site_key]
            st = snap.get(site_key, {})
            status_text = (
                f"熔断冷却中（剩余 {st['cooldown_remaining_sec']}s）：{st['last_error']}"
                if st.get("cooldown_remaining_sec", 0) > 0
                else f"正常 · 近1小时已用 {st.get('used_last_hour', 0)}/{st.get('max_per_hour', 0)} 次"
            )
            rows.append(dict(
                component="VListItem",
                props={"title": spec.short, "subtitle": status_text},
            ))
        if not rows:
            rows.append(dict(component="VCardText", text="尚未启用任何外站，请在插件设置中勾选站点或开启全选。"))
        log_items = [
            dict(component="VListItem", props={"subtitle": entry})
            for entry in list(self._recent_logs)[:20]
        ] or [dict(component="VCardText", text="暂无运行日志，保存配置或执行搜索后会实时显示在这里。")]
        return [
            dict(component="VCard", props={"class": "mb-4"}, content=[
                dict(component="VAlert", props={"type": "error" if self.error else "info", "variant": "tonal"},
                     text=self.error or "安全护栏已生效：所有外站均强制串行限频、禁用自动扫首页，遇 429/403/CF 盾自动熔断。"),
                dict(component="VCardActions", content=[
                    dict(component="VBtn", props={"href": self.api_path() + "/browse", "target": "_blank", "color": "primary"},
                         text="打开外站中文浏览页"),
                ]),
                dict(component="VList", content=rows),
            ]),
            dict(component="VCard", content=[
                dict(component="VCardTitle", props={"class": "text-subtitle-1 font-weight-bold"}, text="最近运行日志（脱敏）"),
                dict(component="VList", content=log_items),
            ]),
        ]

    def _resolve_managed_key(self, site: Optional[dict]) -> Optional[str]:
        """判断传入的 site 是否属于本插件托管；非托管站点返回 None 交还宿主处理。"""
        if not self.get_state() or not isinstance(site, dict):
            return None
        explicit = str(site.get("site_key") or "").strip().lower()
        if explicit and explicit in self.cfg.enabled_sites:
            return explicit
        key = site_key_from_domain(str(site.get("domain") or site.get("url") or ""))
        if key and key in self.cfg.enabled_sites:
            return key
        return None

    def _to_torrent_info(self, item: ParsedTorrent, site: dict, spec_name: str) -> Any:
        media_source = None
        media_id = None
        if item.tmdb_id:
            media_source = getattr(MediaSource, "TheMovieDb", None) or getattr(MediaSource, "TMDB", None)
            media_id = item.tmdb_id
        elif item.imdb_id:
            media_source = getattr(MediaSource, "IMDb", None) or getattr(MediaSource, "IMDB", None)
            media_id = item.imdb_id
        kwargs: dict[str, Any] = dict(
            site=site.get("id"),
            site_name=site.get("name") or spec_name,
            site_cookie=None,  # 官方 API 站不传递 Cookie 给下载器
            site_ua=site.get("ua") or getattr(settings, "USER_AGENT", ""),
            site_proxy=bool(self.cfg.proxy_url or site.get("proxy")),
            site_order=site.get("pri") or 0,
            site_downloader=site.get("downloader"),
            title=item.title,
            description=item.description or None,
            enclosure=item.enclosure,
            page_url=item.page_url or None,
            size=item.size,
            seeders=item.seeders,
            peers=item.peers,
            grabs=item.grabs,
            pubdate=item.pubdate or None,
            labels=item.labels,
            category=item.category or None,
            downloadvolumefactor=item.downloadvolumefactor,
            uploadvolumefactor=item.uploadvolumefactor,
            hit_and_run=item.hit_and_run,
        )
        if media_source is not None and media_id:
            kwargs["media_source"] = media_source
            kwargs["media_id"] = media_id
        return TorrentInfo(**kwargs)

    def _search_single_site(self, site_key: str, site: dict, keyword: str = None,
                            mtype: Any = None, page: Optional[int] = 0,
                            _return_parsed: bool = False, **kwargs) -> Any:
        spec = SITE_MAP[site_key]
        base_cred = self.cfg.credentials[site_key]
        # 若插件内未填 Cookie/API Key，自动回退读取站点管理中的值（兼容 CookieCloud）
        cred = SiteCredential(
            api_user=base_cred.api_user or str(site.get("token") or "").strip(),
            api_key=base_cred.api_key or str(site.get("apikey") or "").strip(),
            username=base_cred.username or str(site.get("token") or "").strip(),
            passkey=base_cred.passkey or str(site.get("apikey") or "").strip(),
            rss_key=base_cred.rss_key,
            cookie=base_cred.cookie or str(site.get("cookie") or "").strip(),
            domain=base_cred.domain,
        )
        domain = self.cfg.effective_domain(site_key)
        query = SearchQuery(
            keyword=str(keyword or ""),
            imdb_id=str(kwargs.get("imdbid") or kwargs.get("imdb_id") or ""),
            tmdb_id=str(kwargs.get("tmdbid") or kwargs.get("tmdb_id") or ""),
            tvdb_id=str(kwargs.get("tvdbid") or kwargs.get("tvdb_id") or ""),
            mtype=str(getattr(mtype, "value", mtype) or ""),
            page=int(page or 0),
        )
        secrets = cred.secret_values()
        try:
            req = build_request(spec, cred, domain, query)
        except AdapterError as err:
            self._log("warning", redact(str(err), secrets))
            return []

        try:
            with self.guard.acquire(site_key):
                status, body = self.host.execute_request(req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                if status == 0 or is_cloudflare_or_block_html(body, status):
                    reason = f"HTTP {status or '网络异常'}（疑似限流或风控拦截）"
                    self.guard.trip_cooldown(site_key, reason, secrets)
                    self._log("warning", f"{spec.short} 已触发熔断冷却：{reason}")
                    return []
                parsed = parse_response(spec, cred, domain, body)
                if not parsed and spec.tier == "tier3_html":
                    tr_count = body.lower().count("<tr") if body else 0
                    self._log("warning", f"{spec.short} 返回 HTTP {status}（{len(body)} 字节，约 {tr_count} 行表格）但未解析出种子，请检查 Cookie 是否有效或页面结构")
                else:
                    self._log("info", f"{spec.short} 检索「{query.effective_term() or '*'}」返回 {len(parsed)} 条结果")
                    if parsed and not query.effective_term():
                        self._save_browse_cache(site_key, parsed)
                torrents = [self._to_torrent_info(item, site or {}, spec.name) for item in parsed]
                return (torrents, parsed) if _return_parsed else torrents
        except SafetyBlockedError as err:
            self._log("warning", redact(str(err), secrets))
            return []
        except AdapterError as err:
            safe_msg = redact(str(err), secrets)
            if err.should_cooldown:
                self.guard.trip_cooldown(site_key, safe_msg, secrets)
            self._log("warning", f"{spec.short} 解析失败：{safe_msg}")
            return []
        except Exception as err:
            safe_msg = redact(f"{type(err).__name__}: {err}", secrets)
            self.guard.trip_cooldown(site_key, safe_msg, secrets)
            self._log("warning", f"{spec.short} 请求异常并触发冷却：{safe_msg}")
            return []

    def search_torrents(self, site: Optional[dict] = None, keyword: str = None,
                        mtype: Any = None, page: Optional[int] = 0,
                        sites: Optional[List[int]] = None, **kwargs) -> Optional[List[Any]]:
        """同步检索入口：非空 site 走单站检索；site 为 None 或空字典 {} 时走 V3 插件资源源聚合检索。"""
        if not self.get_state():
            return None if site else []
        if site:
            site_key = self._resolve_managed_key(site)
            if not site_key:
                return None
            return self._search_single_site(site_key, site, keyword=keyword, mtype=mtype, page=page, **kwargs)

        # MoviePilot V3 插件资源源通道固定传入 site={}，按 sites（若指定）遍历全部已启用外站
        selected_ids = {int(s) for s in sites} if sites is not None else None
        if selected_ids is not None and not selected_ids:
            return []
        self._log("info", f"收到 V3 搜索请求「{keyword or '*'}」，待检索 {len(self.cfg.enabled_sites)} 个已启用外站")
        merged: List[Any] = []
        for site_key in self.cfg.enabled_sites:
            record = self._site_records.get(site_key) or {
                "id": None, "name": SITE_MAP[site_key].name,
                "domain": (urlsplit(self.cfg.effective_domain(site_key)).hostname or "").lower(),
                "site_key": site_key,
            }
            if selected_ids is not None and record.get("id") not in selected_ids:
                continue
            merged.extend(self._search_single_site(site_key, record, keyword=keyword, mtype=mtype, page=page, **kwargs))
        return merged

    async def async_search_torrents(self, site: Optional[dict] = None, keyword: str = None,
                                    mtype: Any = None, page: Optional[int] = 0,
                                    sites: Optional[List[int]] = None, **kwargs) -> Optional[List[Any]]:
        """异步检索入口：托管站点与 V3 插件资源源（site={}）在线程池中串行受保护执行。"""
        if site and not self._resolve_managed_key(site):
            return None
        return await asyncio.to_thread(
            self.search_torrents, site=site, keyword=keyword, mtype=mtype, page=page, sites=sites, **kwargs
        )

    def _cache_file(self) -> Optional[Path]:
        if hasattr(self, "get_data_path"):
            try:
                root = Path(self.get_data_path())
                root.mkdir(parents=True, exist_ok=True)
                return root / "browse_cache.json"
            except Exception:
                return None
        return None

    def _load_browse_cache(self, site_key: str) -> Optional[list[ParsedTorrent]]:
        ttl = self.cfg.tier1_browse_cache_hours * 3600
        entry = self._browse_cache.get(site_key)
        if not entry:
            path = self._cache_file()
            if path and path.is_file():
                try:
                    disk = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(disk, dict):
                        self._browse_cache.update(disk)
                        entry = self._browse_cache.get(site_key)
                except Exception:
                    entry = None
        if not entry:
            return None
        if time.time() - float(entry.get("at", 0)) > ttl:
            return None
        return [ParsedTorrent(**row) for row in entry.get("items", []) if isinstance(row, dict)]

    def _save_browse_cache(self, site_key: str, items: list[ParsedTorrent]) -> None:
        self._browse_cache[site_key] = {
            "at": time.time(),
            "items": [asdict(item) for item in items],
        }
        path = self._cache_file()
        if path:
            try:
                path.write_text(json.dumps(self._browse_cache, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    @staticmethod
    def _is_manual_site_browse() -> bool:
        """判断当前 refresh_torrents 是否由用户在前端点击「站点管理 → 浏览资源」发起。"""
        try:
            for frame_info in inspect.stack()[1:25]:
                filename = (frame_info.filename or "").replace("\\", "/").lower()
                func = (frame_info.function or "").lower()
                if "api/endpoints/site" in filename or func in ("site_resource", "async_browse", "browse"):
                    return True
        except Exception:
            return False
        return False

    def refresh_torrents(self, site: Optional[dict] = None, keyword: str = None,
                         cat: Any = None, page: Optional[int] = 0,
                         mtype: Any = None, _manual_browse: Optional[bool] = None, **kwargs) -> Optional[List[Any]]:
        """站点资源浏览入口：Tier 1 大站仅手动点开首页时请求官方 API 并缓存多天，后台定时任务绝不发请求。"""
        if not site:
            return []
        site_key = self._resolve_managed_key(site)
        if not site_key:
            return None
        spec = SITE_MAP[site_key]
        has_keyword = bool(str(keyword or "").strip())
        if spec.tier == "tier1_api" and not has_keyword:
            if int(page or 0) > 0:
                return []
            cached = self._load_browse_cache(site_key)
            if cached is not None:
                self._log("info", f"{spec.short} 命中首页本地缓存（{len(cached)} 条，有效期 {self.cfg.tier1_browse_cache_hours}h，未请求站点）")
                return [self._to_torrent_info(item, site, spec.name) for item in cached]
            is_manual = self._is_manual_site_browse() if _manual_browse is None else _manual_browse
            if not is_manual:
                self._log("info", f"安全护栏已拦截大站 {spec.short} 的后台定时首页扫描（仅手动点开时触发）")
                return []
            results = self._search_single_site(site_key, site, keyword="", mtype=mtype, page=0, _return_parsed=True, **kwargs)
            if isinstance(results, tuple):
                torrents, parsed = results
                if parsed:
                    self._save_browse_cache(site_key, parsed)
                return torrents
            return results
        if int(page or 0) > 0 and not has_keyword:
            return []
        return self._search_single_site(site_key, site, keyword=keyword, mtype=mtype, page=page, **kwargs)

    async def async_refresh_torrents(self, site: Optional[dict] = None, keyword: str = None,
                                     cat: Any = None, page: Optional[int] = 0,
                                     mtype: Any = None, **kwargs) -> Optional[List[Any]]:
        if not site:
            return []
        if not self._resolve_managed_key(site):
            return None
        is_manual = self._is_manual_site_browse()
        return await asyncio.to_thread(
            self.refresh_torrents, site=site, keyword=keyword, cat=cat, page=page,
            mtype=mtype, _manual_browse=is_manual, **kwargs
        )

    def api_status(self, principal=Depends(require_admin)) -> dict:
        return dict(enabled=self.get_state(), error=self.error, enabled_sites=self.cfg.enabled_sites,
                    sites=self.guard.status_snapshot())

    def api_reset_cooldown(self, body: CooldownResetRequest, principal=Depends(require_admin)) -> dict:
        key = body.site_key.strip().lower()
        if key not in SITE_MAP:
            raise HTTPException(status_code=404, detail="未知站点标识")
        self.guard.clear_cooldown(key)
        return dict(site_key=key, status="cleared")

    def api_browse(self):
        """返回独立中文增强浏览页外壳；数据接口仍需管理员登录认证。"""
        sites = [{"key": k, "name": SITE_MAP[k].short} for k in self.cfg.enabled_sites]
        return web.browse_page(self.api_path(), sites)

    def api_cached(self, principal=Depends(require_admin)) -> dict:
        """读取本地缓存的外站列表并补齐 30 天缓存的中文媒体信息（不请求任何上游 PT 站）。"""
        raw_items: list[dict[str, Any]] = []
        for site_key in self.cfg.enabled_sites:
            cached = self._load_browse_cache(site_key) or []
            for p in cached:
                row = asdict(p)
                row["site_key"] = site_key
                row["site_name"] = SITE_MAP[site_key].short
                raw_items.append(row)
        enriched = self._get_enricher().enrich_items(raw_items)
        return dict(items=enriched)

    def api_browse_search(self, body: BrowseSearchRequest, principal=Depends(require_admin)) -> dict:
        """按需触发受安全护栏保护的检索，并补齐中文片名/评分/海报/简介。"""
        if not self.get_state():
            raise HTTPException(status_code=409, detail="请先启用插件并选择站点")
        keys = [body.site_key.strip().lower()] if body.site_key.strip() else list(self.cfg.enabled_sites)
        keys = [k for k in keys if k in self.cfg.enabled_sites]
        if not keys:
            raise HTTPException(status_code=400, detail="所选站点未启用")
        raw_items: list[dict[str, Any]] = []
        for key in keys:
            record = self._site_records.get(key) or {"id": None, "name": SITE_MAP[key].short, "site_key": key}
            res = self._search_single_site(key, record, keyword=body.keyword.strip(), page=0, _return_parsed=True)
            parsed = res[1] if isinstance(res, tuple) else []
            for p in parsed:
                row = asdict(p)
                row["site_key"] = key
                row["site_name"] = SITE_MAP[key].short
                raw_items.append(row)
        enriched = self._get_enricher().enrich_items(raw_items)
        return dict(items=enriched)

    def get_api(self) -> list[dict]:
        return [
            dict(path="/browse", endpoint=self.api_browse, methods=["GET"], allow_anonymous=True, summary="外站中文增强浏览页"),
            dict(path="/cached", endpoint=self.api_cached, methods=["GET"], auth="bear", summary="读取已缓存外站列表与中文资料"),
            dict(path="/search", endpoint=self.api_browse_search, methods=["POST"], auth="bear", summary="安全限频搜索外站并补齐中文资料"),
            dict(path="/status", endpoint=self.api_status, methods=["GET"], auth="bear", summary="查看外站安全与限频状态"),
            dict(path="/reset_cooldown", endpoint=self.api_reset_cooldown, methods=["POST"], auth="bear", summary="手动解除单站熔断冷却"),
        ]
