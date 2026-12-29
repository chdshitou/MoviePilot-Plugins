"""特效字幕监控 Pro（EffectSubtitleWatchPro）主入口。

基于 https://github.com/zkmydgth/moviepilot-plugins（EffectSubtitleWatch，GPL-3.0）二次开发，
升级内容：按作品聚合、复用宿主 TMDB/豆瓣识别补全海报/剧照/评分/剧情、方案 B 混合自适应图文推送
（≤3 部逐条发送独立图文卡片，>3 部自动生成 2.35:1 暗黑影院风多海报拼图汇总为 1 条消息）。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional

from apscheduler.triggers.cron import CronTrigger
from fastapi import HTTPException
from fastapi.responses import FileResponse

from .banner import render_collage_banner
from .compat import Host, MessageType, PluginBase, add_plugin_once_job, logger, settings
from .core import (
    build_plan_b_messages,
    classify_new,
    filter_candidates,
    format_size,
    group_by_work,
    group_releases,
    prune_seen,
    split_terms,
)
from .forms import form

TICK_MINUTES = 5
MAX_WORKERS = 4
MAX_RECOGNIZE_PER_ROUND = 25


class EffectSubtitleWatchPro(PluginBase):
    """特效字幕监控 Pro：按作品聚合 + 方案 B 自适应图文推送（海报/剧照/评分/剧情/站点）。"""
    plugin_name = "特效字幕监控 Pro"
    plugin_desc = "基于 zkmydgth/EffectSubtitleWatch（GPL-3.0）优化：按作品聚合，≤3 部发独立海报剧情图文卡片，>3 部自动拼图汇总。"
    plugin_icon = "subtitle.png"
    plugin_version = "0.1.5"
    plugin_author = "chdshitou"
    author_url = "https://github.com/chdshitou"
    plugin_config_prefix = "effectsubtitlewatchpro_"
    plugin_order = 26
    auth_level = 1

    def __init__(self):
        super().__init__()
        self.host = Host()
        self._lock = threading.Lock()
        self._cfg: dict[str, Any] = {}
        self._enabled = False
        self._notify = True
        self._interval_minutes = 360
        self._single_card_limit = 3
        self._max_items = 10
        self._base_url = ""
        self._sites: list[int] = []
        self._keywords: list[str] = ["特效"]
        self._match_scope = "all"
        self._exclude_words: list[str] = ["求片", "求字幕"]
        self._baseline_on_first_run = True
        self._notify_new_site = False

    def init_plugin(self, config: Optional[dict] = None) -> None:
        cfg = dict(config or {})
        self._cfg = cfg
        self._enabled = bool(cfg.get("enabled", False))
        self._notify = bool(cfg.get("notify", True))
        self._interval_minutes = max(15, min(10080, self._to_int(cfg.get("interval_minutes"), 360)))
        self._single_card_limit = max(1, min(10, self._to_int(cfg.get("single_card_limit"), 3)))
        self._max_items = max(1, min(30, self._to_int(cfg.get("max_items"), 10)))
        self._base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
        self._sites = self._parse_site_ids(cfg.get("sites"))
        self._keywords = split_terms(cfg.get("keywords") or "特效") or ["特效"]
        scope = str(cfg.get("match_scope") or "all").strip().lower()
        self._match_scope = scope if scope in ("all", "title", "subtitle") else "all"
        self._exclude_words = split_terms(cfg.get("exclude_words") or "")
        self._baseline_on_first_run = bool(cfg.get("baseline_on_first_run", True))
        self._notify_new_site = bool(cfg.get("notify_new_site", False))

        if cfg.get("run_once"):
            cfg["run_once"] = False
            if hasattr(self, "update_config"):
                try:
                    self.update_config(cfg)
                except Exception:
                    pass
            self._schedule_once()

    def get_state(self) -> bool:
        return self._enabled

    def stop_service(self) -> None:
        pass

    def get_command(self) -> List[Dict[str, Any]]:
        return []

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        return [{
            "id": "EffectSubtitleWatchPro",
            "name": "特效字幕监控 Pro 检查",
            "trigger": CronTrigger.from_crontab(f"*/{TICK_MINUTES} * * * *"),
            "func": self._tick,
            "kwargs": {},
        }]

    def get_form(self):
        options = [
            {"title": str(s.get("name") or s.get("domain") or ""), "value": int(s["id"])}
            for s in self.host.list_sites()
            if s.get("id") is not None
        ]
        return form(options)

    def get_api(self) -> List[Dict[str, Any]]:
        return [{
            "path": "/banner",
            "endpoint": self.api_banner,
            "methods": ["GET"],
            "allow_anonymous": True,
            "summary": "获取特效字幕多海报拼图横幅",
        }]

    def _banner_dir(self) -> Path:
        if hasattr(self, "get_data_path"):
            try:
                p = Path(self.get_data_path()) / "banners"
                p.mkdir(parents=True, exist_ok=True)
                return p
            except Exception:
                pass
        p = Path("/tmp/effectsubtitlewatchpro_banners")
        p.mkdir(parents=True, exist_ok=True)
        return p

    def api_banner(self, key: str = "") -> FileResponse:
        if not re.fullmatch(r"[a-f0-9]{12}", str(key or "")):
            raise HTTPException(status_code=400, detail="无效的横幅标识")
        path = self._banner_dir() / f"banner_{key}.jpg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="横幅不存在或已过期")
        return FileResponse(path=str(path), media_type="image/jpeg")

    def get_page(self) -> Optional[List[dict]]:
        state = self._load_state()
        last_run = str(state.get("last_run") or "尚未运行")
        recent = state.get("recent") or []
        summary = (
            f"上次检查：{last_run} · 已记录 {len(state.get('seen') or {})} 条 · "
            f"推送策略：≤{self._single_card_limit} 部发独立图文，>{self._single_card_limit} 部自动拼图汇总"
        )
        rows = []
        for item in recent[:20]:
            name = str(item.get("display_name") or item.get("title") or "")
            year = f" ({item['year']})" if item.get("year") and str(item["year"]) not in name else ""
            rating = f" ★{float(item['rating']):.1f}" if item.get("rating") else ""
            sites = "、".join(item.get("sites") or [])
            sub = " ｜ ".join(p for p in (item.get("top_spec") or "", sites, item.get("at") or "") if p)
            rows.append(dict(component="VListItem", props={"title": f"{name}{year}{rating}", "subtitle": sub}))
        if not rows:
            rows.append(dict(component="VCardText", text="暂无命中记录，可开启“保存后立即运行一次”进行测试。"))
        return [
            dict(component="VCard", props={"class": "mb-4"}, content=[
                dict(component="VAlert", props={"type": "info", "variant": "tonal"}, text=summary),
                dict(component="VList", content=rows),
            ]),
        ]

    def _schedule_once(self) -> None:
        if add_plugin_once_job:
            try:
                add_plugin_once_job(
                    plugin_id=self.__class__.__name__,
                    job_id="EffectSubtitleWatchProOnce",
                    name="特效字幕监控 Pro 立即检查",
                    func=self._run_once_job,
                )
                return
            except Exception:
                pass
        threading.Thread(target=self._run_once_job, name="esw-pro-once", daemon=True).start()

    def _run_once_job(self) -> None:
        self._run_with_lock(trigger="manual")

    def _tick(self) -> None:
        state = self._load_state()
        last_str = str(state.get("last_run") or "")
        if last_str:
            try:
                last_dt = datetime.fromisoformat(last_str)
                if datetime.now() - last_dt < timedelta(minutes=self._interval_minutes):
                    return
            except ValueError:
                pass
        self._run_with_lock(trigger="schedule")

    def _run_with_lock(self, trigger: str = "manual") -> dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            return {"skipped": True}
        try:
            return self.run_round(trigger=trigger)
        finally:
            self._lock.release()

    def _resolve_target_sites(self) -> list[dict[str, Any]]:
        all_sites = self.host.list_sites()
        if not self._sites:
            return all_sites
        wanted = set(self._sites)
        return [s for s in all_sites if s.get("id") is not None and int(s["id"]) in wanted]

    def _collect_candidates(self, sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 同时拉取“首页最新(None)”与“关键词检索”，避免彩虹岛等 NexusPHP 站仅打 [特效] 标签而标题/副标题无字被站内搜索漏掉
        query_terms: list[Optional[str]] = [None] + [kw for kw in self._keywords if kw]
        tasks = [(site, kw) for site in sites for kw in query_terms if site.get("domain")]
        if not tasks:
            return []
        raw_out: list[dict[str, Any]] = []

        def _fetch(site: dict[str, Any], kw: Optional[str]) -> list[dict[str, Any]]:
            rows = self.host.browse_site(str(site["domain"]), kw)
            out: list[dict[str, Any]] = []
            for row in rows:
                title = str(getattr(row, "title", None) or (row.get("title") if isinstance(row, dict) else "") or "").strip()
                if not title:
                    continue
                out.append({
                    "title": title,
                    "subtitle": str(getattr(row, "description", None) or (row.get("description") if isinstance(row, dict) else "") or ""),
                    "labels": list(getattr(row, "labels", None) or (row.get("labels") if isinstance(row, dict) else []) or []),
                    "size": getattr(row, "size", None) if not isinstance(row, dict) else row.get("size"),
                    "seeders": getattr(row, "seeders", 0) if not isinstance(row, dict) else row.get("seeders", 0),
                    "pubdate": str(getattr(row, "pubdate", None) or (row.get("pubdate") if isinstance(row, dict) else "") or ""),
                    "downloadvolumefactor": getattr(row, "downloadvolumefactor", 1.0) if not isinstance(row, dict) else row.get("downloadvolumefactor", 1.0),
                    "uploadvolumefactor": getattr(row, "uploadvolumefactor", 1.0) if not isinstance(row, dict) else row.get("uploadvolumefactor", 1.0),
                    "hit_and_run": bool(getattr(row, "hit_and_run", False) if not isinstance(row, dict) else row.get("hit_and_run", False)),
                    "link": str(getattr(row, "page_url", None) or (row.get("page_url") if isinstance(row, dict) else "") or ""),
                    "site_id": site.get("id"),
                    "site_name": str(site.get("name") or site.get("domain") or ""),
                    "site_domain": str(site.get("domain") or ""),
                    "site_pri": int(site.get("pri") or 99),
                })
            return out

        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(tasks)), thread_name_prefix="esw-pro") as pool:
            futs = [pool.submit(_fetch, s, kw) for s, kw in tasks]
            for fut in as_completed(futs):
                try:
                    raw_out.extend(fut.result() or [])
                except Exception:
                    pass
        return raw_out

    def _enrich_media(self, entries: list[dict[str, Any]], media_cache: dict[str, dict[str, Any]]) -> None:
        """为新命中的条目补全中文片名、年份、评分、剧情、海报与剧照（带本地缓存）。"""
        count = 0
        for entry in entries:
            fp = entry["fp"]
            if fp in media_cache and media_cache[fp]:
                entry["media"] = dict(media_cache[fp])
                continue
            if count >= MAX_RECOGNIZE_PER_ROUND:
                continue
            info = self.host.recognize_media(entry["title"])
            count += 1
            if info:
                media_cache[fp] = info
                entry["media"] = dict(info)

    def _effective_base_url(self) -> str:
        return self._base_url or str(getattr(settings, "MOVIEPILOT_URL", "") or "").strip().rstrip("/")

    def _public_banner_url(self, banner_path: Path) -> str:
        base = self._effective_base_url()
        if not base:
            return ""
        m = re.search(r"banner_([a-f0-9]{12})\.jpg$", banner_path.name)
        if not m:
            return ""
        return f"{base}/api/v1/plugin/{self.__class__.__name__}/banner?key={m.group(1)}"

    def _plugin_page_url(self) -> str:
        base = self._effective_base_url()
        if not base:
            return ""
        return f"{base}/#/plugins?tab=installed&id={self.__class__.__name__}"

    def run_round(self, trigger: str = "manual") -> dict[str, Any]:
        """执行一轮特效字幕监控、按作品聚合与方案 B 图文推送。"""
        state = self._load_state()
        seen: dict[str, dict[str, Any]] = dict(state.get("seen") or {})
        media_cache: dict[str, dict[str, Any]] = dict(state.get("media_cache") or {})
        initialized = bool(state.get("initialized", False))

        sites = self._resolve_target_sites()
        candidates = self._collect_candidates(sites)
        filtered = filter_candidates(candidates, self._keywords, self._exclude_words, self._match_scope)
        grouped = group_releases(filtered)
        now_str = datetime.now().isoformat(timespec="seconds")

        # 首次运行仅建基线
        if not initialized and self._baseline_on_first_run:
            for fp, entry in grouped.items():
                seen[fp] = {"at": now_str, "sites": [s["name"] for s in entry["sites"]]}
            state.update({"initialized": True, "last_run": now_str, "seen": prune_seen(seen), "media_cache": media_cache})
            self._save_state(state)
            logger.info("【%s】首次运行完成基线采集，共记录 %d 条资源", self.plugin_name, len(grouped))
            return {"baseline": len(grouped), "sent": 0}

        new_items, new_site_items = classify_new(grouped, seen, self._notify_new_site)
        target_entries = new_items or new_site_items
        is_new_site = (not new_items) and bool(new_site_items)

        sent_count = 0
        works: list[dict[str, Any]] = []
        if target_entries:
            self._enrich_media(target_entries, media_cache)
            works = group_by_work(target_entries)

            banner_url = ""
            if len(works) > self._single_card_limit:
                try:
                    bpath = render_collage_banner(
                        works=works,
                        cache_dir=self._banner_dir(),
                        downloader=self.host.download_image,
                        banner_title="特效字幕上新",
                        badge_text=f"{len(works)} 部作品 · {len(target_entries)} 条资源",
                    )
                    banner_url = self._public_banner_url(bpath)
                except Exception as err:
                    logger.warning("【%s】生成多海报拼图横幅失败，将回退首图：%s", self.plugin_name, err)

            tmdb_domain = str(getattr(settings, "TMDB_IMAGE_DOMAIN", "") or "image.tmdb.org").strip()
            messages = build_plan_b_messages(
                works=works,
                single_card_limit=self._single_card_limit,
                max_works=self._max_items,
                banner_url=banner_url,
                tmdb_domain=tmdb_domain,
                is_new_site=is_new_site,
                plugin_page_url=self._plugin_page_url(),
            )
            if self._notify:
                for msg in messages:
                    try:
                        self.post_message(
                            mtype=MessageType.Plugin,
                            title=msg["title"],
                            text=msg["text"],
                            image=msg.get("image"),
                            link=msg.get("link"),
                        )
                        sent_count += 1
                    except Exception as err:
                        logger.error("【%s】发送图文通知失败：%s", self.plugin_name, err)

            recent = list(state.get("recent") or [])
            for w in works:
                recent.insert(0, {
                    "display_name": w["display_name"],
                    "year": w.get("year") or "",
                    "rating": w.get("rating"),
                    "top_spec": w.get("top_spec") or "",
                    "sites": w.get("sites") or [],
                    "at": now_str[:16].replace("T", " "),
                })
            state["recent"] = recent[:30]

        for fp, entry in grouped.items():
            old_sites = list((seen.get(fp) or {}).get("sites") or [])
            merged_sites = list(dict.fromkeys(old_sites + [s["name"] for s in entry["sites"]]))
            seen[fp] = {"at": now_str, "sites": merged_sites}

        state.update({
            "initialized": True,
            "last_run": now_str,
            "seen": prune_seen(seen),
            "media_cache": media_cache,
        })
        self._save_state(state)
        logger.info("【%s】本轮(%s)完成：命中 %d 条新资源，聚合 %d 部作品，发送 %d 条图文通知",
                    self.plugin_name, trigger, len(target_entries), len(works), sent_count)
        return {"new_releases": len(target_entries), "works": len(works), "sent": sent_count}

    def _load_state(self) -> dict[str, Any]:
        if hasattr(self, "get_data"):
            try:
                data = self.get_data("state")
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        if hasattr(self, "save_data"):
            try:
                self.save_data("state", state)
            except Exception:
                pass

    @staticmethod
    def _to_int(val: Any, default: int) -> int:
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_site_ids(raw: Any) -> list[int]:
        if not raw:
            return []
        items = raw if isinstance(raw, (list, tuple, set)) else split_terms(raw)
        out: list[int] = []
        for x in items:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out
