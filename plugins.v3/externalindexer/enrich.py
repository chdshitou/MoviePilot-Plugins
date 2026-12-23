"""方案三（数据源 A）：复用 MoviePilot 宿主 MediaChain + 30 天本地缓存，直接为原生浏览副标题补全中文信息。"""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional

from .adapters import ParsedTorrent

CACHE_TTL_SEC = 30 * 86400
MAX_CACHE_ITEMS = 5000


def clean_query_title(raw: str) -> str:
    """从种子发布名中提取干净的片名+年份，提升宿主 MediaChain 识别命中率。"""
    text = str(raw or "").strip()
    if "·" in text:
        text = text.split("·", 1)[0].strip()
    if "/" in text:
        parts = [p.strip() for p in text.split("/") if p.strip()]
        if len(parts) >= 2 and re.search(r"[a-zA-Z]{2,}", parts[1]):
            text = parts[1]
    text = re.split(
        r"\b(?:2160p|1080p|720p|4k|uhd|web-?dl|webrip|blu-?ray|remux|h\.?26[45]|hevc|x26[45]|hdr\d*|dovi|dv|dts|atmos)\b",
        text,
        maxsplit=1,
        flags=re.I,
    )[0]
    return re.sub(r"[._]+", " ", text).strip(" -·[]()")


def cache_key_for(item: ParsedTorrent) -> str:
    """优先使用 IMDb / TMDB ID 建缓存键，其次使用清洗后的片名。"""
    if item.imdb_id:
        return f"imdb:{item.imdb_id.lower()}"
    if item.tmdb_id:
        return f"tmdb:{item.tmdb_id}"
    cleaned = clean_query_title(item.title).lower()
    return f"title:{cleaned[:80]}" if cleaned else ""


class NativeSubtitleEnricher:
    """将中文片名、评分与一句话简介直接写入 ParsedTorrent.description 与 labels，带 30 天缓存与后台低速补全。"""

    def __init__(self, cache_path: Optional[Path], lookup_fn: Optional[Callable[..., dict[str, Any]]] = None,
                 sync_limit: int = 6, sync_budget_sec: float = 2.5, bg_interval_sec: float = 0.35):
        self.cache_path = cache_path
        self.lookup_fn = lookup_fn
        self.sync_limit = sync_limit
        self.sync_budget_sec = sync_budget_sec
        self.bg_interval_sec = bg_interval_sec
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, Any]] = {}
        self._queue: deque[tuple[str, str, str, str, str]] = deque(maxlen=300)
        self._queued_keys: set[str] = set()
        self._worker: Optional[threading.Thread] = None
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

    @staticmethod
    def _apply_meta(item: ParsedTorrent, meta: dict[str, Any]) -> None:
        cn_title = str(meta.get("cn_title") or "").strip()
        year = str(meta.get("year") or "").strip()
        rating = meta.get("rating")
        overview = str(meta.get("overview") or "").strip()
        src = str(meta.get("rating_source") or "tmdb").lower()
        if not cn_title and not rating and not overview:
            return
        parts: list[str] = []
        if cn_title:
            head = f"{cn_title} ({year})" if year and year not in cn_title else cn_title
            parts.append(head)
        if rating:
            try:
                r_val = float(rating)
                if r_val > 0:
                    tag = f"{'豆瓣' if src == 'douban' else 'TMDB'} {r_val:.1f}"
                    parts.append(f"★{r_val:.1f}")
                    if tag not in item.labels:
                        item.labels.insert(0, tag)
            except (TypeError, ValueError):
                pass
        if overview:
            short_ov = overview.replace("\n", " ").strip()
            if len(short_ov) > 48:
                short_ov = short_ov[:47].rstrip() + "…"
            parts.append(short_ov)
        if not parts:
            return
        cn_line = "｜".join(parts)
        if item.description and cn_line not in item.description:
            item.description = f"{cn_line} · {item.description}"
        else:
            item.description = cn_line

    def _lookup_and_store(self, key: str, imdb_id: str, tmdb_id: str, title: str, kind: str, now: float) -> dict[str, Any]:
        if not self.lookup_fn:
            return {}
        try:
            meta = self.lookup_fn(imdb_id=imdb_id, tmdb_id=tmdb_id, title=title, kind=kind) or {}
        except Exception:
            meta = {}
        with self._lock:
            self._cache[key] = {"at": now, "meta": meta}
            self._save()
        return meta

    def _enqueue_bg(self, key: str, imdb_id: str, tmdb_id: str, title: str, kind: str) -> None:
        with self._lock:
            if key in self._queued_keys:
                return
            self._queued_keys.add(key)
            self._queue.append((key, imdb_id, tmdb_id, title, kind))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run_bg, daemon=True, name="ExternalIndexer-Enrich")
                self._worker.start()

    def _run_bg(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    return
                task = self._queue.popleft()
                self._queued_keys.discard(task[0])
            key, imdb_id, tmdb_id, title, kind = task
            self._lookup_and_store(key, imdb_id, tmdb_id, title, kind, time.time())
            if self.bg_interval_sec > 0:
                time.sleep(self.bg_interval_sec)

    def enrich(self, items: list[ParsedTorrent], now: Optional[float] = None) -> list[ParsedTorrent]:
        """命中 30 天缓存的立刻写入；未命中的前几条在 2.5s 预算内同步补全，其余交由后台低速队列缓存。"""
        if not items or not self.lookup_fn:
            return items
        ts = now if now is not None else time.time()
        deadline = time.monotonic() + self.sync_budget_sec
        sync_done = 0
        for item in items:
            key = cache_key_for(item)
            if not key:
                continue
            with self._lock:
                cached = self._cache.get(key)
            if cached and (ts - float(cached.get("at", 0))) < CACHE_TTL_SEC:
                self._apply_meta(item, cached.get("meta") or {})
                continue
            cleaned = clean_query_title(item.title)
            if sync_done < self.sync_limit and time.monotonic() < deadline:
                meta = self._lookup_and_store(key, item.imdb_id, item.tmdb_id, cleaned, item.category, ts)
                self._apply_meta(item, meta)
                sync_done += 1
            else:
                self._enqueue_bg(key, item.imdb_id, item.tmdb_id, cleaned, item.category)
        return items
