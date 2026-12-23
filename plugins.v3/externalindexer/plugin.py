"""外站索引扩展插件主入口：原生 V3 get_module() 接管 + 五重安全护栏。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .adapters import AdapterError, ParsedTorrent, SearchQuery, build_request, parse_response
from .compat import Host, MediaSource, PluginBase, TorrentInfo, logger, require_admin, settings
from .config import Config, SITE_MAP, SITE_SPECS, site_key_from_domain
from .forms import form
from .safety import SafetyBlockedError, SafetyGuard, is_cloudflare_or_block_html, redact


class CooldownResetRequest(BaseModel):
    """管理员解除单站熔断冷却的请求体。"""
    site_key: str = Field(min_length=1, max_length=32)


class ExternalIndexer(PluginBase):
    """按站号安全第一原则原生接入 15 个外站（官方 API 优先 + 串行限频 + 异常熔断）。"""
    plugin_name = "外站索引扩展"
    plugin_desc = "以站号安全第一为原则，原生接入 PTP/BTN/HDB/BHD/BLU/ACM/FL/ANT/AR/RED 等 15 个外站。"
    plugin_icon = "spider.png"
    plugin_version = "0.1.1"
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

    def init_plugin(self, config: Optional[dict] = None):
        """解析配置、重建安全护栏并将已启用站点注册到宿主 SitesHelper 与 SiteOper。"""
        try:
            cfg = Config.parse(config)
            self.cfg = cfg
            self.guard = SafetyGuard(cfg.policies())
            self.error = ""
            if cfg.enabled and cfg.enabled_sites:
                self._register_indexers()
                names = ", ".join(SITE_MAP[k].short for k in cfg.enabled_sites)
                logger.info(
                    f"【{self.plugin_name}】初始化完成，已启用 {len(cfg.enabled_sites)} 个站点：{names}"
                )
            elif cfg.enabled:
                logger.info(f"【{self.plugin_name}】插件已启用，但尚未勾选任何站点")
        except (ValueError, TypeError) as err:
            self.error = str(err)
            logger.error(f"【{self.plugin_name}】配置无效：{self.error}")

    def _register_indexers(self):
        """将已启用站点以裸域名注册进 SitesHelper，并同步写入宿主 SiteOper 站点表。"""
        self._registered_domains.clear()
        self._site_records.clear()
        created = updated = 0
        for site_key in self.cfg.enabled_sites:
            spec = SITE_MAP[site_key]
            domain_url = self.cfg.effective_domain(site_key)
            bare_domain = (urlsplit(domain_url).hostname or "").lower()
            if not bare_domain:
                continue
            display_name = f"{spec.short} ({spec.name})"
            indexer = {
                "id": f"external_{site_key}",
                "name": display_name,
                "domain": bare_domain,
                "url": domain_url + "/",
                "encoding": "UTF-8",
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
                safe_msg = redact(str(err), self.cfg.all_secrets())
                logger.warning(f"【{self.plugin_name}】注册索引器 {spec.short} 失败：{safe_msg}")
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
                    )
                    if action == "created":
                        created += 1
                    elif action == "updated":
                        updated += 1
                except Exception as err:
                    safe_msg = redact(str(err), self.cfg.all_secrets())
                    logger.warning(f"【{self.plugin_name}】同步站点表 {spec.short} 失败：{safe_msg}")
            self._site_records[site_key] = {
                "id": site_id,
                "name": display_name,
                "domain": bare_domain,
                "url": domain_url + "/",
                "site_key": site_key,
                "proxy": bool(self.cfg.proxy_url),
            }
        if created or updated:
            logger.info(f"【{self.plugin_name}】同步站点管理表完成：新增 {created} 个、更新 {updated} 个")
            if hasattr(self.host, "notify_sites_updated"):
                try:
                    self.host.notify_sites_updated(self.plugin_name)
                except Exception as err:
                    logger.warning(f"【{self.plugin_name}】通知站点刷新失败：{err}")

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
        return form()

    def get_module(self) -> Dict[str, Any]:
        """接管宿主检索方法；仅处理本插件托管站点，其他站点原样放行。"""
        return {
            "search_torrents": self.search_torrents,
            "async_search_torrents": self.async_search_torrents,
            "refresh_torrents": self.refresh_torrents,
            "async_refresh_torrents": self.async_refresh_torrents,
        }

    def get_page(self) -> list[dict]:
        """展示各启用站点的实时限频配额与熔断冷却状态（全部脱敏）。"""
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
                props={"title": f"{spec.short} ({spec.name}) · {spec.tier}", "subtitle": status_text},
            ))
        if not rows:
            rows.append(dict(component="VCardText", text="尚未启用任何外站，请在插件设置中选择站点并填写凭据。"))
        return [dict(component="VCard", content=[
            dict(component="VAlert", props={"type": "error" if self.error else "info", "variant": "tonal"},
                 text=self.error or "安全护栏已生效：所有外站均强制串行限频、禁用自动扫首页，遇 429/403/CF 盾自动熔断。"),
            dict(component="VList", content=rows),
        ])]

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
                            mtype: Any = None, page: Optional[int] = 0, **kwargs) -> List[Any]:
        spec = SITE_MAP[site_key]
        cred = self.cfg.credentials[site_key]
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
            logger.warning(f"【{self.plugin_name}】{redact(str(err), secrets)}")
            return []

        try:
            with self.guard.acquire(site_key):
                status, body = self.host.execute_request(req, timeout=self.cfg.timeout, proxy_url=self.cfg.proxy_url)
                if status == 0 or is_cloudflare_or_block_html(body, status):
                    reason = f"HTTP {status or '网络异常'}（疑似限流或风控拦截）"
                    self.guard.trip_cooldown(site_key, reason, secrets)
                    logger.warning(f"【{self.plugin_name}】{spec.short} 已触发熔断冷却：{reason}")
                    return []
                parsed = parse_response(spec, cred, domain, body)
                logger.info(f"【{self.plugin_name}】{spec.short} 检索「{query.effective_term() or '*'}」返回 {len(parsed)} 条结果")
                return [self._to_torrent_info(item, site or {}, spec.name) for item in parsed]
        except SafetyBlockedError as err:
            logger.warning(f"【{self.plugin_name}】{redact(str(err), secrets)}")
            return []
        except AdapterError as err:
            safe_msg = redact(str(err), secrets)
            if err.should_cooldown:
                self.guard.trip_cooldown(site_key, safe_msg, secrets)
            logger.warning(f"【{self.plugin_name}】{spec.short} 解析失败：{safe_msg}")
            return []
        except Exception as err:
            safe_msg = redact(f"{type(err).__name__}: {err}", secrets)
            self.guard.trip_cooldown(site_key, safe_msg, secrets)
            logger.warning(f"【{self.plugin_name}】{spec.short} 请求异常并触发冷却：{safe_msg}")
            return []

    def search_torrents(self, site: Optional[dict] = None, keyword: str = None,
                        mtype: Any = None, page: Optional[int] = 0,
                        sites: Optional[List[int]] = None, **kwargs) -> Optional[List[Any]]:
        """同步检索入口：支持单站检索（site 非空）与 V3 插件资源源聚合检索（site 为空）。"""
        if not self.get_state():
            return None if site is not None else []
        if site is not None:
            site_key = self._resolve_managed_key(site)
            if not site_key:
                return None
            return self._search_single_site(site_key, site, keyword=keyword, mtype=mtype, page=page, **kwargs)

        # MoviePilot V3 插件资源源通道：site 为 None，按 sites（若指定）遍历托管站点
        selected_ids = {int(s) for s in sites} if sites is not None else None
        if selected_ids is not None and not selected_ids:
            return []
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
        """异步检索入口：托管站点在线程池中串行受保护执行，非托管单站返回 None。"""
        if site is not None and not self._resolve_managed_key(site):
            return None
        return await asyncio.to_thread(
            self.search_torrents, site=site, keyword=keyword, mtype=mtype, page=page, sites=sites, **kwargs
        )

    def refresh_torrents(self, site: Optional[dict] = None, **kwargs) -> Optional[List[Any]]:
        """硬安全护栏：托管站点一律禁止后台定时扫首页/刷流，直接返回空列表。"""
        site_key = self._resolve_managed_key(site)
        if not site_key:
            return None
        logger.info(f"【{self.plugin_name}】安全护栏已拦截 {site_key.upper()} 的自动刷首页请求（仅允许按需搜索）")
        return []

    async def async_refresh_torrents(self, site: Optional[dict] = None, **kwargs) -> Optional[List[Any]]:
        site_key = self._resolve_managed_key(site)
        if not site_key:
            return None
        return []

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
