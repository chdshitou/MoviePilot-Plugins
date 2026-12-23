"""中文媒体信息增强器：复用宿主 TMDB/豆瓣识别 + 30 天本地持久化缓存（对齐 DouBan-Info-for-PT 思路）。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional

CACHE_TTL_SEC = 30 * 86400
MAX_CACHE_ITEMS = 5000


def _title_cache_key(item: dict[str, Any]) -> str:
    """优先使用 IMDb / TMDB ID 作为稳定缓存键，其次使用清理后的片名。"""
    imdb = str(item.get("imdb_id") or "").strip().lower()
    if imdb:
        return f"imdb:{imdb}"
    tmdb = str(item.get("tmdb_id") or "").strip()
    if tmdb:
        return f"tmdb:{tmdb}"
    raw = str(item.get("title") or "").strip()
    # 去掉常见发布规格尾巴以提升命中率
    cleaned = re.split(r"·|\b(?:2160p|1080p|720p|4k|uhd|web-?dl|blu-?ray|remux|h\.?26[45]|hevc|x26[45]|hdr|dovi|dv)\b", raw, maxsplit=1, flags=re.I)[0]
    cleaned = re.sub(r"[._\[\]()]+", " ", cleaned).strip().lower()
    return f"title:{cleaned[:80]}" if cleaned else ""


def clean_display_title(raw: str) -> str:
    """提取用于识别的简洁片名（去掉制作组、分辨率、音视频参数）。"""
    text = str(raw or "").strip()
    if "·" in text:
        text = text.split("·", 1)[0].strip()
    if "/" in text and len(text.split("/", 1)[0].strip()) >= 2:
        # 兼容 BlueBird 的「中文 / 英文 (年份)」
        parts = [p.strip() for p in text.split("/") if p.strip()]
        if len(parts) >= 2:
            text = parts[1] if re.search(r"[a-zA-Z]{2,}", parts[1]) else parts[0]
    text = re.split(r"\b(?:2160p|1080p|720p|4k|uhd|web-?dl|webrip|blu-?ray|remux|h\.?26[45]|hevc|x26[45]|hdr\d*|dovi|dv)\b", text, maxsplit=1, flags=re.I)[0]
    return re.sub(r"[._]+", " ", text).strip(" -·[]()")


class MetadataEnricher:
    """批量补齐中文片名、评分、海报、简介与演职员，带 30 天磁盘缓存与单次上限保护。"""

    def __init__(self, cache_path: Optional[Path], lookup_fn: Optional[Callable[..., dict[str, Any]]] = None,
                 max_lookups_per_batch: int = 12):
        self.cache_path = cache_path
        self.lookup_fn = lookup_fn
        self.max_lookups_per_batch = max_lookups_per_batch
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path or not self.cache_path.is_file():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cache = data
        except Exception:
            self._cache = {}

    def _save(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            if len(self._cache) > MAX_CACHE_ITEMS:
                ordered = sorted(self._cache.items(), key=lambda kv: float(kv[1].get("at", 0)), reverse=True)
                self._cache = dict(ordered[:MAX_CACHE_ITEMS])
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def enrich_items(self, items: list[dict[str, Any]], now: Optional[float] = None) -> list[dict[str, Any]]:
        """原地复制并补充 meta 字段，不阻塞页面、不重复请求已缓存条目。"""
        ts = now if now is not None else time.time()
        lookups = 0
        dirty = False
        enriched: list[dict[str, Any]] = []
        for item in items:
            row = dict(item)
            key = _title_cache_key(row)
            meta: dict[str, Any] = {}
            if key:
                with self._lock:
                    cached = self._cache.get(key)
                if cached and (ts - float(cached.get("at", 0))) < CACHE_TTL_SEC:
                    meta = dict(cached.get("meta") or {})
                elif self.lookup_fn and lookups < self.max_lookups_per_batch:
                    lookups += 1
                    try:
                        found = self.lookup_fn(
                            imdb_id=row.get("imdb_id", ""),
                            tmdb_id=row.get("tmdb_id", ""),
                            title=clean_display_title(row.get("title", "")),
                            kind=row.get("category", ""),
                        ) or {}
                    except Exception:
                        found = {}
                    meta = found
                    with self._lock:
                        self._cache[key] = {"at": ts, "meta": meta}
                    dirty = True
            row["meta"] = meta
            enriched.append(row)
        if dirty:
            with self._lock:
                self._save()
        return enriched
