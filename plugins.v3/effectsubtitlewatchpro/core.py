"""特效字幕监控 Pro 核心领域逻辑（零网络 IO，全量可离线单测）。

基于 zkmydgth/moviepilot-plugins（EffectSubtitleWatch，GPL-3.0）二次开发，
新增按作品聚合、媒体元数据补全（海报/剧照/评分/剧情）与方案 B 自适应图文推送。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import re
from typing import Any, Optional


_RES_RE = re.compile(r"\b(2160p|4k|1080p|1080i|720p)\b", re.I)
_SRC_PATTERNS = (
    (re.compile(r"uhd[.\s_-]*blu-?ray[.\s_-]*remux", re.I), "UHD BluRay REMUX"),
    (re.compile(r"blu-?ray[.\s_-]*remux", re.I), "BluRay REMUX"),
    (re.compile(r"uhd[.\s_-]*blu-?ray", re.I), "UHD BluRay"),
    (re.compile(r"\bremux\b", re.I), "REMUX"),
    (re.compile(r"blu-?ray|\bbdrip\b|\bbdmv\b", re.I), "BluRay"),
    (re.compile(r"web[.\s_-]?dl", re.I), "WEB-DL"),
    (re.compile(r"web[.\s_-]?rip", re.I), "WEBRip"),
    (re.compile(r"\bhdtv\b", re.I), "HDTV"),
)
_EFFECT_PATTERNS = (
    (re.compile(r"\bdovi\b|dolby[\s.]?vision|\bdv\b", re.I), "DoVi"),
    (re.compile(r"hdr10\+|hdr10plus", re.I), "HDR10+"),
    (re.compile(r"\bhdr10\b|\bhdr\b", re.I), "HDR"),
)
_TEAM_BLOCKLIST = {
    "hd", "ma", "dts", "ddp", "aac", "atmos", "truehd", "x264", "x265",
    "h264", "h265", "hevc", "avc", "web", "dl", "webdl", "webrip", "bluray",
    "remux", "hdr", "hdr10", "dovi", "dv", "uhd", "4k", "2160p", "1080p",
    "720p", "10bit", "8bit", "hfr", "60fps", "sdr", "hq", "rip", "imax",
}


def split_terms(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw]
    else:
        items = re.split(r"[,，;\n]+", str(raw or ""))
    out: list[str] = []
    for item in items:
        s = item.strip()
        if s and s not in out:
            out.append(s)
    return out


def normalize_title(title: str) -> str:
    return re.sub(r"[\s._\-]+", " ", str(title or "").strip()).lower()


def fingerprint(title: str, size: Any) -> str:
    try:
        sz = int(float(size or 0))
    except (TypeError, ValueError):
        sz = 0
    raw = f"{normalize_title(title)}|{sz}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def format_size(size: Any) -> str:
    try:
        num = float(size or 0)
    except (TypeError, ValueError):
        return ""
    if num <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.2f} {unit}" if unit in ("GB", "TB") else f"{num:.0f} {unit}"
        num /= 1024
    return ""


def promo_text(item: dict[str, Any]) -> str:
    dl = item.get("downloadvolumefactor")
    up = item.get("uploadvolumefactor")
    try:
        dl_f = float(dl) if dl is not None else 1.0
    except (TypeError, ValueError):
        dl_f = 1.0
    try:
        up_f = float(up) if up is not None else 1.0
    except (TypeError, ValueError):
        up_f = 1.0
    if dl_f == 0.0 and up_f >= 2.0:
        return "2XFree"
    if dl_f == 0.0:
        return "Free"
    if dl_f == 0.5 and up_f >= 2.0:
        return "2X50%"
    if dl_f == 0.5:
        return "50%"
    if dl_f == 0.3:
        return "30%"
    return ""


def parse_specs(title: str, subtitle: str = "") -> dict[str, str]:
    hay = f"{title} {subtitle}"
    res_m = _RES_RE.search(hay)
    resolution = res_m.group(1).upper().replace("4K", "2160P").replace("P", "p").replace("I", "i") if res_m else ""
    source = next((label for pat, label in _SRC_PATTERNS if pat.search(hay)), "")
    effects: list[str] = []
    for pat, label in _EFFECT_PATTERNS:
        if pat.search(hay) and label not in effects:
            if label == "HDR" and "HDR10+" in effects:
                continue
            effects.append(label)
    team = ""
    tm = re.search(r"[-@]([A-Za-z0-9]{2,18})(?:\s*$|\[)", str(title or "").strip())
    if tm and tm.group(1).lower() not in _TEAM_BLOCKLIST:
        team = tm.group(1)
    parts = [p for p in (resolution, source, " ".join(effects)) if p]
    return dict(
        resolution=resolution,
        source=source,
        effect=" ".join(effects),
        team=team,
        spec_text=" · ".join(parts),
    )


def filter_candidates(
    candidates: list[dict[str, Any]],
    keywords: list[str],
    exclude_words: list[str],
    match_scope: str = "all",
) -> list[dict[str, Any]]:
    kws = [k.lower() for k in keywords if k]
    exs = [e.lower() for e in exclude_words if e]
    out: list[dict[str, Any]] = []
    for item in candidates:
        title = str(item.get("title") or "")
        subtitle = str(item.get("subtitle") or "")
        labels = " ".join(str(x) for x in (item.get("labels") or []))
        if match_scope == "title":
            target = title.lower()
        elif match_scope == "subtitle":
            target = f"{subtitle} {labels}".lower()
        else:
            target = f"{title} {subtitle} {labels}".lower()
        if kws and not any(k in target for k in kws):
            continue
        if exs and any(e in target for e in exs):
            continue
        out.append(item)
    return out


def group_releases(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按 (规范化标题, 精确字节数) 跨站去重，合并所有来源站点。"""
    grouped: dict[str, dict[str, Any]] = {}
    for item in candidates:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        fp = fingerprint(title, item.get("size"))
        site_entry = {
            "id": item.get("site_id"),
            "name": str(item.get("site_name") or item.get("site_domain") or "未知站点"),
            "pri": int(item.get("site_pri") or 99),
            "link": str(item.get("link") or ""),
        }
        if fp not in grouped:
            specs = parse_specs(title, str(item.get("subtitle") or ""))
            grouped[fp] = {
                "fp": fp,
                "title": title,
                "subtitle": str(item.get("subtitle") or ""),
                "size": int(float(item.get("size") or 0)),
                "seeders": int(item.get("seeders") or 0),
                "pubdate": str(item.get("pubdate") or ""),
                "promo": promo_text(item),
                "hr": bool(item.get("hit_and_run")),
                "link": site_entry["link"],
                "best_pri": site_entry["pri"],
                "sites": [site_entry],
                "specs": specs,
                "media": dict(item.get("media") or {}),
            }
        else:
            existing = grouped[fp]
            if not any(s["name"] == site_entry["name"] for s in existing["sites"]):
                existing["sites"].append(site_entry)
            existing["seeders"] = max(existing["seeders"], int(item.get("seeders") or 0))
            if site_entry["link"] and (not existing["link"] or site_entry["pri"] < existing["best_pri"]):
                existing["link"] = site_entry["link"]
                existing["best_pri"] = site_entry["pri"]
            if not existing["promo"]:
                existing["promo"] = promo_text(item)
    return grouped


def classify_new(
    grouped: dict[str, dict[str, Any]],
    seen: dict[str, dict[str, Any]],
    notify_new_site: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """区分全新资源与已有资源的新增站点。"""
    new_items: list[dict[str, Any]] = []
    new_site_items: list[dict[str, Any]] = []
    for fp, entry in grouped.items():
        if fp not in seen:
            new_items.append(entry)
            continue
        if notify_new_site:
            known_sites = set(seen[fp].get("sites") or [])
            added = [s for s in entry["sites"] if s["name"] not in known_sites]
            if added:
                copied = dict(entry)
                copied["new_sites"] = added
                new_site_items.append(copied)
    return new_items, new_site_items


def prune_seen(seen: dict[str, dict[str, Any]], keep_days: int = 30, limit: int = 5000, now: Optional[datetime] = None) -> dict[str, dict[str, Any]]:
    now = now or datetime.now()
    cutoff = (now - timedelta(days=keep_days)).isoformat(timespec="seconds")
    kept = {fp: rec for fp, rec in seen.items() if str(rec.get("at") or "") >= cutoff}
    if len(kept) > limit:
        ordered = sorted(kept.items(), key=lambda kv: str(kv[1].get("at") or ""), reverse=True)[:limit]
        kept = dict(ordered)
    return kept


def group_by_work(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将同作品的不同清晰度/站点版本聚合为单部作品，减少刷屏并提升信息密度。"""
    buckets: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for entry in entries:
        media = entry.get("media") or {}
        cn_title = str(media.get("cn_title") or "").strip()
        year = str(media.get("year") or "").strip()
        tmdb_id = str(media.get("tmdb_id") or "").strip()
        se = str(media.get("season_episode") or "").strip()
        if tmdb_id:
            work_key = f"tmdb:{tmdb_id}"
        elif cn_title:
            work_key = f"cn:{cn_title.lower()}:{year}"
        else:
            work_key = f"fp:{entry['fp']}"
        display_name = cn_title or entry["title"]
        if se and se.lower() not in display_name.lower():
            display_name = f"{display_name} {se}"

        if work_key not in buckets:
            order.append(work_key)
            buckets[work_key] = {
                "work_key": work_key,
                "display_name": display_name,
                "cn_title": cn_title,
                "year": year,
                "rating": media.get("rating"),
                "overview": str(media.get("overview") or "").strip(),
                "poster": str(media.get("poster") or "").strip(),
                "backdrop": str(media.get("backdrop") or "").strip(),
                "entries": [entry],
                "sites": [],
                "link": str(entry.get("link") or ""),
                "top_spec": str((entry.get("specs") or {}).get("spec_text") or ""),
            }
        else:
            buckets[work_key]["entries"].append(entry)
            if not buckets[work_key]["link"] and entry.get("link"):
                buckets[work_key]["link"] = str(entry["link"])

        for s in entry.get("sites") or []:
            sname = str(s.get("name") or "").strip()
            if sname and sname not in buckets[work_key]["sites"]:
                buckets[work_key]["sites"].append(sname)

    return [buckets[k] for k in order]


def _short_text(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rstrip() + "…"


def _format_entry_line(entry: dict[str, Any]) -> str:
    sp = entry.get("specs") or {}
    parts = [
        sp.get("spec_text") or "",
        format_size(entry.get("size")),
        sp.get("team") or "",
        entry.get("promo") or "",
        "H&R" if entry.get("hr") else "",
    ]
    return " · ".join(p for p in parts if p) or _short_text(entry.get("title") or "", 42)


def _normalize_image_url(url: str, tmdb_domain: str = "image.tmdb.org") -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith("/"):
        return f"https://{tmdb_domain}/t/p/w780{text}"
    return text


def _compact_spec(work: dict[str, Any]) -> str:
    entries = work.get("entries") or []
    sp = (entries[0].get("specs") or {}) if entries else {}
    res = str(sp.get("resolution") or "").strip()
    eff = str(sp.get("effect") or "").strip()
    src = str(sp.get("source") or "").strip()
    short_eff = eff.split()[0] if eff else ""
    parts = [p for p in (res, short_eff or src) if p]
    return " ".join(parts) or _short_text(str(work.get("top_spec") or ""), 14)


def build_plan_b_messages(
    works: list[dict[str, Any]],
    single_card_limit: int = 3,
    max_works: int = 10,
    banner_url: str = "",
    tmdb_domain: str = "image.tmdb.org",
    is_new_site: bool = False,
    plugin_page_url: str = "",
) -> list[dict[str, Any]]:
    """方案 B 自适应通知生成器：≤阈值逐部发独立图文卡片；>阈值自动切换为 1 条多海报拼图汇总卡片。"""
    if not works:
        return []
    shown = works[: max(1, int(max_works))]
    tag = "特效字幕新增站点" if is_new_site else "特效字幕上新"

    # 模式 1：命中作品数 ≤ single_card_limit（默认 3），每部作品单独发 1 张精致图文卡片
    if len(shown) <= max(1, int(single_card_limit)):
        messages: list[dict[str, Any]] = []
        for work in shown:
            name = work["display_name"]
            year = f" ({work['year']})" if work.get("year") and work["year"] not in name else ""
            rating = f" · ★{float(work['rating']):.1f}" if work.get("rating") else ""
            title = f"🎯 {tag} · {name}{year}{rating}"
            lines: list[str] = []
            if work.get("overview"):
                lines.append(f"📖 {_short_text(work['overview'], 58)}")
            entries = work.get("entries") or []
            for ent in entries[:2]:
                lines.append(f"🎬 {_format_entry_line(ent)}")
            if len(entries) > 2:
                lines.append(f"   … 共 {len(entries)} 个特效字幕版本")
            sites_str = "、".join(work.get("sites") or []) or "未知站点"
            top_seed = max((int(e.get("seeders") or 0) for e in entries), default=0)
            pub = next((str(e.get("pubdate") or "")[:10] for e in entries if e.get("pubdate")), "")
            footer = " ｜ ".join(p for p in (f"站点：{sites_str}", f"做种 {top_seed}" if top_seed else "", pub) if p)
            lines.append(f"📡 {footer}")
            image = _normalize_image_url(work.get("backdrop") or work.get("poster") or "", tmdb_domain)
            messages.append({
                "mode": "single",
                "title": title,
                "text": "\n".join(lines),
                "image": image or None,
                "link": work.get("link") or None,
            })
        return messages

    # 模式 2：命中作品数 > single_card_limit，汇总为 1 条 2.35:1 拼图横幅 + 紧凑单行摘要（适配微信字数上限绝不截断）
    total_releases = sum(len(w.get("entries") or []) for w in works)
    title = f"🎯 {tag} · {len(works)} 部新作品（共 {total_releases} 条资源）"
    summary_limit = min(5, len(shown))
    lines = []
    for idx, work in enumerate(shown[:summary_limit], 1):
        name = _short_text(work["display_name"], 12)
        year = f"({work['year']})" if work.get("year") and work["year"] not in name else ""
        rating = f"★{float(work['rating']):.1f}" if work.get("rating") else ""
        spec = _compact_spec(work)
        sites_str = "/".join((work.get("sites") or [])[:2])
        tail = "｜".join(p for p in (rating, spec, sites_str) if p)
        lines.append(f"{idx}. {name}{year} {tail}".strip())
    remaining = len(works) - summary_limit
    if remaining > 0:
        lines.append(f"… 另有 {remaining} 部，点击卡片查看全部")

    fallback_img = next(
        (_normalize_image_url(w.get("backdrop") or w.get("poster") or "", tmdb_domain) for w in shown if w.get("backdrop") or w.get("poster")),
        "",
    )
    return [{
        "mode": "collage",
        "title": title,
        "text": "\n".join(lines),
        "image": (banner_url or fallback_img) or None,
        "link": (plugin_page_url or shown[0].get("link")) or None,
    }]
