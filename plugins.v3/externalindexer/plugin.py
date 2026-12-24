"""外站索引扩展插件主入口：原生 V3 get_module() 接管 + 五重安全护栏。"""
from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from dataclasses import asdict
from datetime import datetime
import inspect
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .adapters import AdapterError, ParsedTorrent, RequestSpec, SearchQuery, build_request, parse_response
from .compat import (
    Host, MediaSource, PluginBase, TorrentInfo,
    build_site_connection_result, build_site_userdata, logger, require_admin, settings,
)
from .config import Config, SITE_MAP, SITE_SPECS, SiteCredential, site_key_from_domain
from .enrich import NativeSubtitleEnricher
from .forms import form
from .safety import SafetyBlockedError, SafetyGuard, is_cloudflare_or_block_html, redact
from .userdata import (
    ParsedUserData, build_userdata_request,
    parse_hdb_profile_supplement, parse_ipt_profile_supplement, parse_ptp_profile_supplement, parse_userdata_response,
)


class CooldownResetRequest(BaseModel):
    """管理员解除单站熔断冷却的请求体。"""
    site_key: str = Field(min_length=1, max_length=32)


# MoviePilot V3 调用插件资源源（site={}）时不透传 sites 与 mediainfo，
# 通过回溯同线程权威调用帧精准还原用户本次勾选的站点 ID 与识别出的媒体信息。
_SITES_FRAME_NAMES = frozenset({
    "_search_all_sites",
    "_iter_torrent_events",
    "_async_search_all_sites",
    "_async_search_all_sites_stream",
    "_iter_subtitle_events",
    "_async_search_subtitles_all_sites",
    "_async_search_subtitles_all_sites_stream",
    "search_by_id",
    "search_by_title",
    "async_search_by_id",
    "async_search_by_title",
})
_FRAME_WALK_LIMIT = 32
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class ExternalIndexer(PluginBase):
    """按站号安全第一原则原生接入 15 个外站（官方 API 优先 + 串行限频 + 异常熔断）。"""
    plugin_name = "外站索引扩展"
    plugin_desc = "以站号安全第一为原则，原生接入 PTP/BTN/HDB/BHD/BLU/ACM/FL/ANT/AR/RED 等 15 个外站。"
    plugin_icon = "spider.png"
    plugin_version = "0.2.15"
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
        self._userdata_cache: dict[str, dict[str, Any]] = {}
        self._enricher: Optional[NativeSubtitleEnricher] = None

    def _get_enricher(self) -> NativeSubtitleEnricher:
        if self._enricher is None:
            cache_path = None
            if hasattr(self, "get_data_path"):
                try:
                    cache_path = Path(self.get_data_path()) / "media_meta_cache.json"
                except Exception:
                    cache_path = None
            self._enricher = NativeSubtitleEnricher(
                cache_path=cache_path,
                lookup_fn=getattr(self.host, "lookup_media", None),
            )
        return self._enricher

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
        return form(enabled_sites=self.cfg.enabled_sites)

    def get_module(self) -> Dict[str, Any]:
        """接管宿主检索与按需用户统计；仅处理本插件托管站点，其他站点原样放行。"""
        return {
            "search_torrents": self.search_torrents,
            "async_search_torrents": self.async_search_torrents,
            "refresh_torrents": self.refresh_torrents,
            "async_refresh_torrents": self.async_refresh_torrents,
            "refresh_userdata": self.refresh_userdata,
            "async_refresh_userdata": self.async_refresh_userdata,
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
                    if parsed and self.cfg.enrich_cn_info:
                        self._get_enricher().enrich(parsed)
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

    @staticmethod
    def _normalize_site_ids(raw: Any) -> list[int]:
        if raw is None or isinstance(raw, (str, bytes)):
            return []
        if isinstance(raw, dict):
            raw = list(raw.keys())
        if not isinstance(raw, (list, tuple, set)):
            return []
        out: list[int] = []
        seen: set[int] = set()
        for item in raw:
            try:
                val = int(item)
            except (TypeError, ValueError):
                continue
            if val not in seen:
                seen.add(val)
                out.append(val)
        return out

    @staticmethod
    def _extract_media_context(mi: Any) -> dict[str, str]:
        """从宿主 MediaInfo 对象或字典中提取 IMDb/TMDB/TVDB ID 及英文片名。"""
        if mi is None:
            return {}
        get = mi.get if isinstance(mi, dict) else (lambda k: getattr(mi, k, None))
        ctx: dict[str, str] = {}
        for target, keys in (
            ("imdb_id", ("imdb_id", "imdbid")),
            ("tmdb_id", ("tmdb_id", "tmdbid")),
            ("tvdb_id", ("tvdb_id", "tvdbid")),
        ):
            for k in keys:
                val = str(get(k) or "").strip()
                if val:
                    ctx[target] = val
                    break
        for k in ("en_title", "original_title", "original_name", "title"):
            val = str(get(k) or "").strip()
            if val and not _CJK_RE.search(val):
                ctx["en_title"] = val
                break
        return ctx

    def _extract_search_context(self) -> tuple[Optional[list[int]], dict[str, str]]:
        """回溯宿主 V3 权威搜索帧，取回本次勾选的站点 ID 列表与 mediainfo。"""
        selected_sites: Optional[list[int]] = None
        media_ctx: dict[str, str] = {}
        frame = sys._getframe(1)
        depth = 0
        try:
            while frame is not None and depth < _FRAME_WALK_LIMIT:
                if selected_sites is None:
                    scan = sys.modules.get("app.chain.search.scan")
                    sources = getattr(scan, "SearchSources", None)
                    fetch = getattr(sources, "fetch", None)
                    if fetch is not None and frame.f_code is getattr(fetch, "__code__", None):
                        owner = frame.f_locals.get("self")
                        selected = getattr(owner, "sites", None)
                        selected_sites = self._normalize_site_ids(list(selected)) if isinstance(selected, dict) else []
                    elif frame.f_code.co_name in _SITES_FRAME_NAMES:
                        raw_sites = frame.f_locals.get("sites")
                        normalized = self._normalize_site_ids(raw_sites)
                        if normalized:
                            selected_sites = normalized
                if not media_ctx:
                    mi = frame.f_locals.get("mediainfo")
                    if mi is not None:
                        extracted = self._extract_media_context(mi)
                        if extracted:
                            media_ctx = extracted
                if selected_sites is not None and media_ctx:
                    break
                frame = frame.f_back
                depth += 1
        except Exception as err:
            self._log("warning", f"回溯宿主搜索上下文失败：{err}")
        finally:
            del frame
        return selected_sites, media_ctx

    def _resolve_query_for_external(self, keyword: Optional[str], mtype: Any,
                                    media_ctx: Optional[dict[str, str]], kwargs: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """将中文关键词或宿主 mediainfo 解析为 IMDb/TMDB ID 与英文片名，避免外站搜中文返回 0 条。"""
        merged_kwargs = dict(kwargs)
        ctx = dict(media_ctx or {})
        for target, keys in (
            ("imdb_id", ("imdb_id", "imdbid")),
            ("tmdb_id", ("tmdb_id", "tmdbid")),
            ("tvdb_id", ("tvdb_id", "tvdbid")),
        ):
            existing = next((str(merged_kwargs.get(k) or "").strip() for k in keys if merged_kwargs.get(k)), "")
            if not existing and ctx.get(target):
                merged_kwargs[target] = ctx[target]
        raw_kw = str(keyword or "").strip()
        has_id = bool(merged_kwargs.get("imdb_id") or merged_kwargs.get("imdbid")
                      or merged_kwargs.get("tmdb_id") or merged_kwargs.get("tmdbid"))
        if raw_kw and _CJK_RE.search(raw_kw) and not (has_id and ctx.get("en_title")):
            if hasattr(self.host, "lookup_media"):
                kind = "电视剧" if str(getattr(mtype, "value", mtype) or "").lower() in ("tv", "电视剧") else (
                    "电影" if str(getattr(mtype, "value", mtype) or "").lower() in ("movie", "电影") else ""
                )
                looked = self.host.lookup_media(title=raw_kw, kind=kind) or {}
                for k in ("imdb_id", "tmdb_id", "tvdb_id"):
                    if looked.get(k) and not merged_kwargs.get(k):
                        merged_kwargs[k] = str(looked[k]).strip()
                if looked.get("en_title") and not ctx.get("en_title"):
                    ctx["en_title"] = str(looked["en_title"]).strip()
        effective_kw = ctx["en_title"] if (raw_kw and _CJK_RE.search(raw_kw) and ctx.get("en_title")) else raw_kw
        return effective_kw, merged_kwargs

    def search_torrents(self, site: Optional[dict] = None, keyword: str = None,
                        mtype: Any = None, page: Optional[int] = 0,
                        sites: Optional[List[int]] = None,
                        _extracted_sites: Optional[List[int]] = None,
                        _media_ctx: Optional[dict[str, str]] = None, **kwargs) -> Optional[List[Any]]:
        """同步检索入口：非空 site 走单站检索；site 为 None 或空字典 {} 时走 V3 插件资源源聚合检索。"""
        if not self.get_state():
            return None if site else []
        if site:
            site_key = self._resolve_managed_key(site)
            if not site_key:
                return None
            eff_kw, eff_kwargs = self._resolve_query_for_external(keyword, mtype, _media_ctx, kwargs)
            return self._search_single_site(site_key, site, keyword=eff_kw, mtype=mtype, page=page, **eff_kwargs)

        # MoviePilot V3 插件资源源通道固定传入 site={} 且不传 sites；优先使用显式参数 → 权威帧 → 系统默认搜索站点
        frame_sites = _extracted_sites
        media_ctx = _media_ctx
        if (sites is None and frame_sites is None) or media_ctx is None:
            detected_sites, detected_media = self._extract_search_context()
            if frame_sites is None:
                frame_sites = detected_sites
            if media_ctx is None:
                media_ctx = detected_media

        selected_ids: Optional[set[int]] = None
        if sites is not None:
            selected_ids = set(self._normalize_site_ids(sites))
        elif frame_sites is not None:
            selected_ids = set(self._normalize_site_ids(frame_sites))
        elif hasattr(self.host, "system_indexer_sites"):
            sys_sites = self._normalize_site_ids(self.host.system_indexer_sites())
            if sys_sites:
                selected_ids = set(sys_sites)

        if selected_ids is not None and not selected_ids:
            return []

        target_entries: list[tuple[str, dict[str, Any]]] = []
        for site_key in self.cfg.enabled_sites:
            record = self._site_records.get(site_key) or {
                "id": None, "name": SITE_MAP[site_key].short,
                "domain": (urlsplit(self.cfg.effective_domain(site_key)).hostname or "").lower(),
                "site_key": site_key,
            }
            if selected_ids is not None and record.get("id") not in selected_ids:
                continue
            target_entries.append((site_key, record))

        if not target_entries:
            self._log("info", f"收到 V3 搜索请求「{keyword or '*'}」，本次选中站点不含本插件外站，已跳过")
            return []

        eff_kw, eff_kwargs = self._resolve_query_for_external(keyword, mtype, media_ctx, kwargs)
        names = ", ".join(SITE_MAP[k].short for k, _ in target_entries)
        hint_parts = [p for p in (eff_kw if eff_kw != (keyword or "").strip() else "", eff_kwargs.get("imdb_id") or "") if p]
        hint = f" → 识别为「{' / '.join(hint_parts)}」" if hint_parts else ""
        self._log("info", f"收到 V3 搜索请求「{keyword or '*'}」{hint}，命中选中外站 {len(target_entries)} 个：{names}")

        if len(target_entries) == 1:
            sk, rec = target_entries[0]
            return self._search_single_site(sk, rec, keyword=eff_kw, mtype=mtype, page=page, **eff_kwargs)

        # 跨站受控并发（最多 4 并发），同站内部仍严格受 SafetyGuard 串行锁与每小时限频保护
        max_workers = min(4, len(target_entries))
        budget = max(int(self.cfg.timeout) + 10, 25)
        results_by_key: dict[str, List[Any]] = {}
        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ext-idx")
        try:
            future_map = {
                executor.submit(
                    self._search_single_site, sk, rec, keyword=eff_kw, mtype=mtype, page=page, **eff_kwargs
                ): sk
                for sk, rec in target_entries
            }
            try:
                for fut in as_completed(future_map, timeout=budget):
                    sk = future_map[fut]
                    try:
                        results_by_key[sk] = fut.result() or []
                    except Exception as err:
                        self._log("warning", f"{SITE_MAP[sk].short} 并发检索异常：{err}")
                        results_by_key[sk] = []
            except FuturesTimeoutError:
                pending = [SITE_MAP[sk].short for fut, sk in future_map.items() if not fut.done()]
                if pending:
                    self._log("warning", f"跨站并发检索达到 {budget}s 总时限，已先行返回其余站点结果（未完成：{', '.join(pending)}）")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        merged: List[Any] = []
        for sk, _ in target_entries:
            merged.extend(results_by_key.get(sk, []))
        return merged

    async def async_search_torrents(self, site: Optional[dict] = None, keyword: str = None,
                                    mtype: Any = None, page: Optional[int] = 0,
                                    sites: Optional[List[int]] = None, **kwargs) -> Optional[List[Any]]:
        """异步检索入口：先在事件循环线程提取宿主权威帧（选中站点与 mediainfo），再在线程池受保护执行。"""
        if site and not self._resolve_managed_key(site):
            return None
        extracted_sites, media_ctx = self._extract_search_context()
        return await asyncio.to_thread(
            self.search_torrents, site=site, keyword=keyword, mtype=mtype, page=page, sites=sites,
            _extracted_sites=extracted_sites, _media_ctx=media_ctx, **kwargs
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

    def _userdata_cache_file(self) -> Optional[Path]:
        if hasattr(self, "get_data_path"):
            try:
                root = Path(self.get_data_path())
                root.mkdir(parents=True, exist_ok=True)
                return root / "userdata_cache.json"
            except Exception:
                return None
        return None

    def _load_userdata_cache(self, site_key: str) -> tuple[Optional[ParsedUserData], float]:
        """加载永久保留的用户统计缓存（永不过期，仅在用户手动点击刷新时更新）。"""
        entry = self._userdata_cache.get(site_key)
        if not entry:
            path = self._userdata_cache_file()
            if path and path.is_file():
                try:
                    disk = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(disk, dict):
                        self._userdata_cache.update(disk)
                        entry = self._userdata_cache.get(site_key)
                except Exception:
                    entry = None
        if not entry or not isinstance(entry.get("data"), dict):
            return None, 0.0
        try:
            return ParsedUserData(**entry["data"]), float(entry.get("at", 0.0))
        except Exception:
            return None, 0.0

    def _save_userdata_cache(self, site_key: str, data: ParsedUserData) -> None:
        self._userdata_cache[site_key] = {
            "at": time.time(),
            "data": asdict(data),
        }
        path = self._userdata_cache_file()
        if path:
            try:
                path.write_text(json.dumps(self._userdata_cache, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    @staticmethod
    def _is_manual_userdata_refresh() -> bool:
        """判断当前用户统计刷新是否由前端手动点击发起；后台定时任务一律返回 False。"""
        try:
            for frame_info in inspect.stack()[1:28]:
                filename = (frame_info.filename or "").replace("\\", "/").lower()
                func = (frame_info.function or "").lower()
                if "api/endpoints/site" in filename or "api/endpoints/dashboard" in filename:
                    return True
                if "api/endpoints/" in filename and ("userdata" in func or "statistic" in func or "site" in func):
                    return True
        except Exception:
            return False
        return False

    def _to_site_userdata(self, data: ParsedUserData, site: dict, spec_name: str, domain: str) -> Any:
        bare_domain = (urlsplit(domain).hostname or str(site.get("domain") or "")).lower()
        return build_site_userdata(
            domain=bare_domain,
            name=site.get("name") or spec_name,
            username=data.username,
            userid=data.userid,
            user_level=data.user_level,
            join_at=data.join_at,
            bonus=data.bonus,
            upload=data.upload,
            download=data.download,
            ratio=data.ratio,
            seeding=data.seeding,
            leeching=data.leeching,
            seeding_size=data.seeding_size,
            leeching_size=data.leeching_size,
            message_unread=data.message_unread,
            updated_day=data.updated_day,
            updated_time=data.updated_time,
            err_msg="",
        )

    def _effective_cred(self, site_key: str, site: Optional[dict], domain: str) -> SiteCredential:
        base_cred = self.cfg.credentials[site_key]
        bare = (urlsplit(domain).hostname or "").lower()
        cookie = base_cred.cookie or str((site or {}).get("cookie") or "").strip()
        if not cookie and bare and hasattr(self.host, "get_site_cookie"):
            cookie = self.host.get_site_cookie(bare)
        return SiteCredential(
            api_user=base_cred.api_user or str((site or {}).get("token") or "").strip(),
            api_key=base_cred.api_key or str((site or {}).get("apikey") or "").strip(),
            username=base_cred.username or str((site or {}).get("token") or "").strip(),
            passkey=base_cred.passkey or str((site or {}).get("apikey") or "").strip(),
            rss_key=base_cred.rss_key,
            cookie=cookie,
            domain=base_cred.domain,
        )

    def test_site(self, site: Optional[dict] = None, **kwargs) -> Optional[Any]:
        """接管官方 API 站点的「测试连通性」，避免 BTN/PTP/HDB/BHD/BLU/ACM/FL/RED 因无 Cookie 误报失效。"""
        if not site:
            return None
        site_key = self._resolve_managed_key(site)
        if not site_key:
            return None
        spec = SITE_MAP[site_key]
        # Tier 3 Cookie HTML 站点交还 MP 宿主内置的网页/Cookie 检测
        if spec.tier == "tier3_html":
            return None
        domain = self.cfg.effective_domain(site_key)
        cred = self._effective_cred(site_key, site, domain)
        secrets = cred.secret_values()
        try:
            # 优先走轻量官方用户接口（BTN/BLU/ACM/ANT/AR/RED），否则走官方搜索 API
            if spec.protocol in ("btn_rpc", "unit3d_api", "gazelle_json"):
                req = build_userdata_request(spec, cred, domain)
            else:
                req = build_request(spec, cred, domain, SearchQuery(keyword="tt0133093"))
        except AdapterError as err:
            return build_site_connection_result(True, False, redact(str(err), secrets), cookie_verified=False)

        try:
            with self.guard.acquire(site_key):
                status, body = self.host.execute_request(req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                if status == 0 or is_cloudflare_or_block_html(body, status):
                    reason = f"HTTP {status or '网络异常'}（疑似限流、代理不通或凭据无效）"
                    self.guard.trip_cooldown(site_key, reason, secrets)
                    return build_site_connection_result(True, False, f"{spec.short} API 测试失败：{reason}", cookie_verified=False)
                if spec.protocol in ("btn_rpc", "unit3d_api", "gazelle_json"):
                    parsed = parse_userdata_response(spec, body)
                    self._save_userdata_cache(site_key, parsed)
                    return build_site_connection_result(
                        True, True, f"{spec.short} 官方 API 连接正常（用户：{parsed.username or 'OK'}）", cookie_verified=False
                    )
                parse_response(spec, cred, domain, body)
                return build_site_connection_result(True, True, f"{spec.short} 官方 API 连接正常", cookie_verified=False)
        except SafetyBlockedError as err:
            return build_site_connection_result(True, False, redact(str(err), secrets), cookie_verified=False)
        except AdapterError as err:
            return build_site_connection_result(True, False, redact(str(err), secrets), cookie_verified=False)
        except Exception as err:
            return build_site_connection_result(True, False, redact(f"{type(err).__name__}: {err}", secrets), cookie_verified=False)

    def refresh_userdata(self, site: Optional[dict] = None,
                         _manual_refresh: Optional[bool] = None, **kwargs) -> Optional[Any]:
        """按需用户统计入口：绝不后台定时轮询；未重新点击时永久返回上次缓存，仅手动点击时拉取。"""
        if not site:
            return None
        site_key = self._resolve_managed_key(site)
        if not site_key:
            return None
        spec = SITE_MAP[site_key]
        domain = self.cfg.effective_domain(site_key)
        cached, cached_at = self._load_userdata_cache(site_key)
        is_manual = self._is_manual_userdata_refresh() if _manual_refresh is None else _manual_refresh

        if not is_manual:
            if cached is not None:
                self._log("info", f"{spec.short} 后台定时统计已拦截，返回上次缓存数据（未请求站点）")
                return self._to_site_userdata(cached, site, spec.short, domain)
            self._log("info", f"安全护栏已拦截 {spec.short} 的后台定时用户统计（仅手动点击刷新时拉取）")
            return None

        # 防手抖连点：60 秒内直接返回刚刷新的缓存
        if cached is not None and (time.time() - cached_at) < 60:
            self._log("info", f"{spec.short} 命中 60 秒防连点缓存，未重复请求站点")
            return self._to_site_userdata(cached, site, spec.short, domain)

        cred = self._effective_cred(site_key, site, domain)
        secrets = cred.secret_values()
        mode_label = "官方 API" if spec.protocol in ("btn_rpc", "unit3d_api", "gazelle_json") else "统计 Cookie"
        try:
            req = build_userdata_request(spec, cred, domain)
        except AdapterError as err:
            self._log("warning", f"{spec.short} 用户统计跳过（{mode_label}）：{redact(str(err), secrets)}")
            return self._to_site_userdata(cached, site, spec.short, domain) if cached is not None else None

        status = 0
        body_len = 0
        try:
            with self.guard.acquire(site_key):
                status, body = self.host.execute_request(req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                body_len = len(body or "")
                if status == 0 or is_cloudflare_or_block_html(body, status):
                    extra_err = ""
                    if body and body.lstrip().startswith("{"):
                        try:
                            err_val = json.loads(body).get("error")
                            if err_val:
                                extra_err = f"，返回：{err_val}"
                        except Exception:
                            pass
                    if status == 401 and cred.api_key:
                        extra_err += f"，当前密钥长度={len(cred.api_key)}"
                    reason = f"HTTP {status or '网络异常'}（{body_len} 字节{extra_err}，疑似限流、代理不通或凭据无效）"
                    self.guard.trip_cooldown(site_key, reason, secrets)
                    self._log("warning", f"{spec.short} 用户统计失败并触发熔断（{mode_label}）：{reason}")
                    return self._to_site_userdata(cached, site, spec.short, domain) if cached is not None else None
                parsed = parse_userdata_response(spec, body)
                # PTP / HDB 首页顶栏不含做种体积/等级/加入时间，手动刷新时按需补查一次个人页
                if spec.key == "ptp" and parsed.userid.isdigit() and cred.cookie and (parsed.seeding == 0 or parsed.seeding_size == 0 or parsed.bonus == 0 or not parsed.join_at):
                    try:
                        prof_req = RequestSpec(method="GET", url=f"{domain}/user.php?id={parsed.userid}", cookies=cred.cookie)
                        p_status, p_body = self.host.execute_request(prof_req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                        if p_status == 200 and p_body:
                            parse_ptp_profile_supplement(parsed, p_body)
                    except Exception:
                        pass
                elif spec.key == "hdb" and parsed.userid.isdigit() and cred.cookie and (not parsed.user_level or not parsed.join_at):
                    try:
                        prof_req = RequestSpec(method="GET", url=f"{domain}/userdetails.php?id={parsed.userid}", cookies=cred.cookie)
                        p_status, p_body = self.host.execute_request(prof_req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                        if p_status == 200 and p_body:
                            parse_hdb_profile_supplement(parsed, p_body)
                    except Exception:
                        pass
                elif spec.key == "ipt" and parsed.userid.isdigit() and cred.cookie and (not parsed.user_level or not parsed.join_at):
                    try:
                        prof_req = RequestSpec(
                            method="GET",
                            url=f"{domain}/u/{parsed.userid}",
                            headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
                            cookies=cred.cookie,
                        )
                        p_status, p_body = self.host.execute_request(prof_req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                        if p_status == 200 and p_body:
                            parse_ipt_profile_supplement(parsed, p_body)
                    except Exception:
                        pass
                self._save_userdata_cache(site_key, parsed)
                up_gb = round(parsed.upload / (1024 ** 3), 2)
                dl_gb = round(parsed.download / (1024 ** 3), 2)
                self._log(
                    "info",
                    f"{spec.short} 用户统计成功（{mode_label}，HTTP {status}）：用户={parsed.username or '-'}，等级={parsed.user_level or '-'}，"
                    f"上传={up_gb}GB，下载={dl_gb}GB，分享率={parsed.ratio}，魔力={parsed.bonus}，做种={parsed.seeding}",
                )
                return self._to_site_userdata(parsed, site, spec.short, domain)
        except SafetyBlockedError as err:
            self._log("warning", f"{spec.short} 用户统计被安全护栏拦截：{redact(str(err), secrets)}")
            return self._to_site_userdata(cached, site, spec.short, domain) if cached is not None else None
        except AdapterError as err:
            safe_msg = redact(str(err), secrets)
            if err.should_cooldown:
                self.guard.trip_cooldown(site_key, safe_msg, secrets)
            self._log("warning", f"{spec.short} 用户统计解析失败（{mode_label}，HTTP {status}，{body_len} 字节）：{safe_msg}")
            return self._to_site_userdata(cached, site, spec.short, domain) if cached is not None else None
        except Exception as err:
            safe_msg = redact(f"{type(err).__name__}: {err}", secrets)
            self.guard.trip_cooldown(site_key, safe_msg, secrets)
            self._log("warning", f"{spec.short} 用户统计异常并触发冷却（{mode_label}，HTTP {status}）：{safe_msg}")
            return self._to_site_userdata(cached, site, spec.short, domain) if cached is not None else None

    async def async_refresh_userdata(self, site: Optional[dict] = None, **kwargs) -> Optional[Any]:
        if not site or not self._resolve_managed_key(site):
            return None
        is_manual = self._is_manual_userdata_refresh()
        return await asyncio.to_thread(
            self.refresh_userdata, site=site, _manual_refresh=is_manual, **kwargs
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

    def get_api(self) -> list[dict]:
        return [
            dict(path="/status", endpoint=self.api_status, methods=["GET"], auth="bear", summary="查看外站安全与限频状态"),
            dict(path="/reset_cooldown", endpoint=self.api_reset_cooldown, methods=["POST"], auth="bear", summary="手动解除单站熔断冷却"),
        ]
