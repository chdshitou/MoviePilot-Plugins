"""无宿主依赖的配置、资源规范化及作品排名规则。"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

METRICS = ("peers", "seeders", "grabs", "freshness")
PREFERENCES = ("activity", "quality", "resolution", "effect", "subtitle", "group", "site", "seeders", "peers")
LABEL_FIELDS = ("quality", "resolution", "effect", "subtitle", "group", "site_name")
RANK_PRESETS: dict[str, dict[str, Any]] = {
    "balanced": dict(weights=dict(peers=35.0, seeders=20.0, grabs=15.0, freshness=30.0),
                     year_decay=True, cross_site_boost=20.0, rating_weight=25.0),
    "rating": dict(weights=dict(peers=20.0, seeders=20.0, grabs=15.0, freshness=15.0),
                   year_decay=True, cross_site_boost=15.0, rating_weight=45.0),
    "fresh": dict(weights=dict(peers=40.0, seeders=10.0, grabs=10.0, freshness=40.0),
                  year_decay=True, cross_site_boost=25.0, rating_weight=15.0),
}


def value(obj: Any, name: str, default: Any = None) -> Any:
    """读取宿主对象或字典，兼容枚举字段。"""
    result = obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)
    return getattr(result, "value", result)


def stable_id(text: str) -> str:
    """生成稳定且不携带站点凭据的内部标识。"""
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def safe_url(raw: Any) -> str:
    """仅保留 HTTP(S) 地址，移除凭据和敏感查询参数。"""
    try:
        u = urlsplit(str(raw or ""))
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return ""
        blocked = re.compile(r"passkey|cookie|auth|token|secret|apikey|api_key", re.I)
        query = [(k, v) for k, v in parse_qsl(u.query) if not blocked.search(k)]
        return urlunsplit((u.scheme, u.netloc, u.path, urlencode(query), ""))
    except ValueError:
        return ""


def timestamp(raw: Any, tz: Any = timezone.utc) -> Optional[float]:
    """将发布时间转为 UTC 秒；无时区文本按宿主时区解释。"""
    try:
        if raw is None or raw == "":
            return None
        if isinstance(raw, (float, int)):
            return float(raw) if math.isfinite(float(raw)) else None
        date = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return (date if date.tzinfo else date.replace(tzinfo=tz)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def number(raw: Any) -> Optional[int]:
    """解析非负人数；空值和非法值保持未知。"""
    try:
        return max(0, int(str(raw).replace(",", ""))) if raw is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def words(raw: Any) -> list[str]:
    """拆分配置中的有序偏好值。"""
    return [x.strip() for x in re.split(r"[,，\n]+", str(raw or "")) if x.strip()]


@dataclass
class Config:
    """插件配置；推送窗口和定时频率互相独立。"""
    enabled: bool = False
    onlyonce: bool = False
    sites: list[int] = field(default_factory=list)
    scope: str = "combined"
    movie_limit: int = 10
    tv_limit: int = 10
    window_hours: int = 24
    retention_days: int = 7
    cache_source: str = "auto"
    schedule_mode: str = "cron"
    cron: str = "0 20 * * *"
    interval_hours: int = 24
    sample_minutes: int = 30
    page_size: int = 5
    max_messages: int = 2
    preset: str = "custom"
    weights: dict[str, float] = field(default_factory=lambda: dict(peers=30, seeders=30, grabs=20, freshness=20))
    half_life: int = 24
    year_decay: bool = True
    cross_site_boost: float = 15.0
    rating_weight: float = 20.0
    min_rating: float = 0.0
    min_sites: int = 1
    hide_existing: bool = False
    preferences: list[str] = field(default_factory=lambda: ["activity"])
    orders: dict[str, list[str]] = field(default_factory=lambda: {
        "quality": ["Remux", "BluRay", "WEB-DL", "WEBRip"],
        "resolution": ["2160p", "1080p", "720p"], "effect": [], "subtitle": [], "group": [], "site": []})
    metrics_disabled: dict[str, list[str]] = field(default_factory=dict)
    include: str = ""
    exclude: str = ""
    auto_subscribe: bool = False
    auto_movie: bool = True
    auto_tv: bool = True
    auto_top: int = 3
    auto_limit: int = 5
    callback_users: list[str] = field(default_factory=list)
    public_url: str = ""
    link_days: int = 7
    changed_only: bool = False
    font_path: str = ""

    @classmethod
    def parse(cls, raw: Optional[dict]) -> Config:
        """读取宿主表单数据，并严格校验用户可修改的范围。"""
        raw = dict(raw or {})
        result = cls()
        for item in fields(cls):
            if item.name in raw:
                setattr(result, item.name, raw[item.name])
        for key in ("enabled", "onlyonce", "auto_subscribe", "auto_movie", "auto_tv", "changed_only", "year_decay", "hide_existing"):
            v = getattr(result, key)
            if not isinstance(v, bool):
                raise ValueError(f"{key} 必须是开关值")
        for key, lo, hi in (("movie_limit", 1, 100), ("tv_limit", 1, 100), ("window_hours", 1, 720),
                            ("retention_days", 1, 30), ("interval_hours", 1, 720), ("sample_minutes", 5, 1440),
                            ("page_size", 1, 8), ("max_messages", 1, 10), ("half_life", 1, 720),
                            ("min_sites", 1, 20), ("auto_top", 1, 100),
                            ("auto_limit", 1, 100), ("link_days", 1, 30)):
            v = int(getattr(result, key))
            if not lo <= v <= hi:
                raise ValueError(f"{key} 应在 {lo}～{hi} 之间")
            setattr(result, key, v)
        for key, lo, hi in (("cross_site_boost", 0.0, 100.0), ("rating_weight", 0.0, 100.0), ("min_rating", 0.0, 10.0)):
            v = float(getattr(result, key))
            if not math.isfinite(v) or not lo <= v <= hi:
                raise ValueError(f"{key} 应在 {lo}～{hi} 之间")
            setattr(result, key, v)
        result.retention_days = max(result.retention_days, math.ceil(result.window_hours / 24))
        result.sites = sorted(set(int(s) for s in result.sites or []))
        if result.scope not in ("combined", "site") or result.cache_source not in ("auto", "spider", "rss", "both"):
            raise ValueError("榜单范围或缓存来源无效")
        if result.schedule_mode not in ("cron", "interval"):
            raise ValueError("定时模式无效")
        if result.preset not in ("custom", *RANK_PRESETS):
            raise ValueError("榜单权重策略预设无效")
        if result.preset in RANK_PRESETS:
            preset_cfg = RANK_PRESETS[result.preset]
            result.weights = dict(preset_cfg["weights"])
            result.year_decay = bool(preset_cfg["year_decay"])
            result.cross_site_boost = float(preset_cfg["cross_site_boost"])
            result.rating_weight = float(preset_cfg["rating_weight"])
        else:
            result.weights = {m: float(raw.get(f"weight_{m}", result.weights.get(m, 0))) for m in METRICS}
        if any(not math.isfinite(w) or w < 0 for w in result.weights.values()) or not sum(result.weights.values()):
            raise ValueError("权重必须是非负数且不能全部为零")
        if isinstance(result.preferences, str):
            result.preferences = words(result.preferences)
        if not result.preferences or any(p not in PREFERENCES for p in result.preferences):
            raise ValueError("版本优选参数无效")
        for key in ("quality", "resolution", "effect", "subtitle", "group", "site"):
            if f"order_{key}" in raw:
                result.orders[key] = words(raw[f"order_{key}"])
        if isinstance(result.callback_users, str):
            result.callback_users = words(result.callback_users)
        if isinstance(result.metrics_disabled, str):
            import json
            result.metrics_disabled = json.loads(result.metrics_disabled or "{}")
        if not isinstance(result.metrics_disabled, dict) or any(
            not isinstance(v, list) or any(m not in METRICS for m in v) for v in result.metrics_disabled.values()
        ):
            raise ValueError("缺失指标配置必须为站点 ID 到指标列表的 JSON 对象")
        for metric in ("seeders", "peers", "grabs"):
            key = f"missing_{metric}_sites"
            if key in raw:
                for metrics in result.metrics_disabled.values():
                    while metric in metrics:
                        metrics.remove(metric)
                for site in raw[key] or []:
                    result.metrics_disabled.setdefault(str(int(site)), []).append(metric)
        result.public_url = safe_url(result.public_url).rstrip("/")
        for pattern in (result.include, result.exclude):
            if len(pattern) > 200:
                raise ValueError("筛选关键词不超过 200 字符")
        return result


@dataclass
class Resource:
    """规范化资源快照；不持久化 Cookie、下载地址或访问凭据。"""
    id: str
    site: int
    site_name: str
    kind: str
    title: str
    resource_title: str
    year: str = ""
    source: str = ""
    media_id: str = ""
    season: Optional[int] = None
    published: Optional[float] = None
    observed: float = 0
    cache_source: str = "spider"
    seeders: Optional[int] = None
    peers: Optional[int] = None
    grabs: Optional[int] = None
    quality: str = ""
    resolution: str = ""
    effect: str = ""
    subtitle: str = ""
    group: str = ""
    page_url: str = ""
    poster: str = ""
    overview: str = ""
    rating: Optional[float] = None
    popularity: Optional[float] = None
    vote_count: Optional[int] = None
    size: float = 0
    score: float = 0

    @property
    def work_id(self) -> str:
        """有明确媒体及季身份时跨站合并，否则保留独立资源。"""
        if self.source and self.media_id and (self.kind == "movie" or self.season is not None):
            return stable_id(f"{self.kind}:{self.source}:{self.media_id}:{self.season}")
        return stable_id(f"unidentified:{self.id}")

    @property
    def display_title(self) -> str:
        """返回包含年份及明确季号的作品标题。"""
        return self.title + (f"（{self.year}）" if self.year else "") + (
            f" 第 {self.season} 季" if self.kind == "tv" and self.season is not None else "")

    @property
    def labels(self) -> str:
        """按约定顺序显示同一代表资源的六类标签。"""
        return "｜".join(str(getattr(self, key)) for key in LABEL_FIELDS if getattr(self, key))

    def public(self) -> dict:
        """生成不含榜单得分的展示载荷。"""
        data = asdict(self)
        data.pop("score")
        data.update(display_title=self.display_title, labels=self.labels)
        return data


def normalize(context: Any, domain: str, source: str, now: float, tz: Any, image_domain: str = "image.tmdb.org") -> Optional[Resource]:
    """复用宿主上下文的识别字段，将资源转为可持久化快照。"""
    torrent, meta, media = (value(context, n) for n in ("torrent_info", "meta_info", "media_info"))
    if not torrent or not value(torrent, "title"):
        return None
    kind_map = {"电影": "movie", "电视剧": "tv", "movie": "movie", "tv": "tv"}
    kind = next((kind_map[str(v)] for v in (value(media, "type"), value(meta, "type"), value(torrent, "category"))
                 if str(v) in kind_map), None)
    if not kind:
        return None
    site = number(value(torrent, "site"))
    if site is None:
        return None
    identity_source = value(media, "media_source") or value(media, "source")
    identity_id = value(media, "media_id")
    if not identity_source or not identity_id:
        for s, attr in (("themoviedb", "tmdb_id"), ("douban", "douban_id"), ("bangumi", "bangumi_id"), ("anilist", "anilist_id")):
            if value(media, attr):
                identity_source, identity_id = s, value(media, attr)
                break
    identity_source = {"tmdb": "themoviedb"}.get(str(identity_source), str(identity_source or ""))
    if not identity_id or str(identity_id) == "0" or value(context, "media_info_is_target", False):
        identity_source, identity_id = "", ""
    begin, end = value(meta, "begin_season"), value(meta, "end_season")
    season = number(begin) if begin is not None and (end is None or end == begin) else None
    if kind == "movie":
        season = None
    page = safe_url(value(torrent, "page_url"))
    identity = page or str(value(torrent, "enclosure") or value(torrent, "title"))
    labels = value(torrent, "labels", []) or []
    # 副标题 description 是资源说明，不能直接当作字幕标签。
    subtitles = [str(t) for t in labels if re.search(r"字幕|中字|中英|简中|繁中|CHS|CHT|字幕组", str(t), re.I)]
    source = value(context, "resource_source") or source
    raw_rating = value(media, "vote_average")
    try:
        parsed_rating = float(raw_rating) if raw_rating is not None and float(raw_rating) > 0 else None
    except (TypeError, ValueError):
        parsed_rating = None
    raw_pop = value(media, "popularity")
    try:
        parsed_pop = float(raw_pop) if raw_pop is not None and float(raw_pop) > 0 else None
    except (TypeError, ValueError):
        parsed_pop = None
    raw_poster = ""
    if media is not None and hasattr(media, "get_poster_image") and callable(media.get_poster_image):
        try:
            raw_poster = str(media.get_poster_image() or "")
        except Exception:
            raw_poster = ""
    if not raw_poster:
        raw_poster = str(value(media, "poster_path") or "")
    if raw_poster.startswith("/"):
        raw_poster = f"https://{image_domain}/t/p/w500{raw_poster}"
    return Resource(
        id=stable_id(f"{site}:{identity}"), site=site, site_name=str(value(torrent, "site_name") or domain),
        kind=kind, title=str(value(media, "title") or value(meta, "name") or value(torrent, "title")),
        resource_title=str(value(torrent, "title")), year=str(value(media, "year") or value(meta, "year") or ""),
        source=identity_source, media_id=str(identity_id or ""), season=season,
        published=timestamp(value(torrent, "pubdate"), tz), observed=now, cache_source=source,
        **{m: None if source == "rss" else number(value(torrent, m)) for m in ("seeders", "peers", "grabs")},
        quality=str(value(meta, "resource_type") or ""), resolution=str(value(meta, "resource_pix") or ""),
        effect=str(value(meta, "resource_effect") or ""), group=str(value(meta, "resource_team") or ""),
        subtitle=" / ".join(subtitles), page_url=page, poster=safe_url(raw_poster),
        overview=str(value(media, "overview") or ""), rating=parsed_rating, popularity=parsed_pop,
        vote_count=number(value(media, "vote_count")), size=float(value(torrent, "size") or 0))


def score_resources(resources: list[Resource], cfg: Config, now: float) -> list[str]:
    """用候选集合共同可用的指标评分，缺失时统一降级以保持可比。"""
    if not resources:
        return []
    enabled = [m for m in METRICS if cfg.weights[m] > 0 and all(
        m not in cfg.metrics_disabled.get(str(r.site), []) and
        (r.published is not None if m == "freshness" else getattr(r, m) is not None) for r in resources)]
    # RSS 或能力覆盖使所有已配置指标不可用时，统一退回发布时间。
    weights = cfg.weights
    if not enabled:
        enabled = ["freshness"]
        weights = {"freshness": 1}
    denominator = sum(weights[m] for m in enabled)
    maxima = {m: max((math.log1p(getattr(r, m) or 0) for r in resources), default=0) for m in enabled if m != "freshness"}
    for r in resources:
        total = 0.0
        for metric in enabled:
            if metric == "freshness":
                normalized = 2 ** (-max(0, now - (r.published or now)) / (cfg.half_life * 3600))
            else:
                normalized = math.log1p(getattr(r, metric) or 0) / (maxima[metric] or 1)
            total += weights[metric] * normalized
        r.score = total / denominator * 100 if denominator else 0
    return enabled


def preference_key(r: Resource, cfg: Config) -> tuple:
    """按用户指定顺序逐级比较代表版本，最后以活跃度及稳定 ID 兜底。"""
    result = []
    for key in cfg.preferences:
        if key == "activity":
            result.append(-r.score)
        elif key in ("seeders", "peers"):
            result.append(-(getattr(r, key) if getattr(r, key) is not None else -1))
        else:
            actual = str(r.site_name if key == "site" else getattr(r, key)).casefold()
            order = cfg.orders.get(key, [])
            match = next((i for i, text in enumerate(order) if text.casefold() in actual or
                          (key == "site" and text == str(r.site))), len(order))
            result.append(match if actual else len(order) + 1)
    return (*result, -r.score, -(r.seeders or 0), -(r.published or 0), r.id)


def _is_high_spec(versions: list[Resource]) -> bool:
    """判断作品是否存在 4K / Remux / HDR / DoVi 洗版级资源。"""
    for r in versions:
        if any(tag in f"{r.resolution} {r.quality} {r.effect}".casefold()
               for tag in ("2160p", "4k", "remux", "dovi", "dolby", "hdr")):
            return True
    return False


def _work_rating(versions: list[Resource]) -> Optional[float]:
    """取作品版本中最高的有效外部评分。"""
    ratings = [r.rating for r in versions if r.rating is not None and r.rating > 0]
    return round(max(ratings), 1) if ratings else None


def _year_factor(versions: list[Resource], cfg: Config, now: float, rating: Optional[float]) -> tuple[float, str]:
    """按作品发行年份计算时效衰减；高分经典 4K 洗版保留适度权重。"""
    if not cfg.year_decay:
        return 1.0, ""
    current_year = datetime.fromtimestamp(now, timezone.utc).year
    years = [int(r.year) for r in versions if re.fullmatch(r"\d{4}", str(r.year or "").strip())]
    if not years:
        return 0.85, ""
    age = max(0, current_year - max(years))
    if age <= 1:
        return 1.0, ""
    if age <= 3:
        return 0.80, ""
    if age <= 8:
        return 0.55, ""
    if rating is not None and rating >= 8.2 and _is_high_spec(versions):
        return 0.70, "经典洗版"
    return 0.30, ""


def work_rank_score(versions: list[Resource], cfg: Config, now: float) -> tuple[float, int, Optional[float], str]:
    """综合单种最高活跃度、跨站共识、外部口碑与发行年份衰减计算作品排名分。"""
    base = max(r.score for r in versions)
    site_count = len({r.site for r in versions})
    rating = _work_rating(versions)
    # 跨站共识加分：多站同发的新热片显著高于单站洗版资源。
    consensus = cfg.cross_site_boost * math.log2(site_count) if site_count > 1 and cfg.cross_site_boost > 0 else 0.0
    # 外部口碑分：高于 6.0 加分，低于 6.0 轻微扣分；无评分时不扣分。
    rating_bonus = 0.0
    if rating is not None and cfg.rating_weight > 0:
        rating_bonus = cfg.rating_weight * ((rating - 6.0) / 4.0)
    factor, badge = _year_factor(versions, cfg, now, rating)
    if not badge and site_count >= 3:
        badge = f"{site_count}站热种"
    return (base + consensus + rating_bonus) * factor, site_count, rating, badge


def rank(resources: list[Resource], cfg: Config, now: float) -> list[dict]:
    """按站点范围与媒体类型构建作品榜，展示版本不改变作品排名。"""
    candidates = [r for r in resources if r.site in cfg.sites and r.published is not None
                  and now - cfg.window_hours * 3600 <= r.published <= now + 300
                  and (not cfg.include or any(w.casefold() in r.resource_title.casefold() for w in words(cfg.include)))
                  and not any(w.casefold() in r.resource_title.casefold() for w in words(cfg.exclude))]
    boards = []
    scopes = [(None, candidates)] if cfg.scope == "combined" else [
        (site, [r for r in candidates if r.site == site]) for site in cfg.sites]
    for site, scope in scopes:
        for kind, limit in (("movie", cfg.movie_limit), ("tv", cfg.tv_limit)):
            pool = [r for r in scope if r.kind == kind]
            metrics = score_resources(pool, cfg, now)
            groups: dict[str, list[Resource]] = {}
            for r in pool:
                groups.setdefault(r.work_id, []).append(r)
            scored: list[tuple[float, str, list[Resource], int, Optional[float], str]] = []
            for work, versions in groups.items():
                work_score, site_count, rating, badge = work_rank_score(versions, cfg, now)
                if site_count < cfg.min_sites:
                    continue
                if cfg.min_rating > 0 and rating is not None and rating < cfg.min_rating:
                    continue
                scored.append((work_score, work, versions, site_count, rating, badge))
            scored.sort(key=lambda item: (-item[0], item[1]))
            entries = []
            for n, (_, work, versions, site_count, rating, badge) in enumerate(scored[:limit], 1):
                versions.sort(key=lambda r: preference_key(r, cfg))
                selected = versions[0].public()
                if rating is not None and not selected.get("rating"):
                    selected["rating"] = rating
                entries.append(dict(rank=n, work_id=work, selected=selected,
                                    versions=[r.public() for r in versions[:100]], version_count=len(versions),
                                    site_count=site_count, sites=sorted({r.site_name for r in versions}),
                                    badge=badge))
            boards.append(dict(kind=kind, site=site, title=("综合" if site is None else
                next((r.site_name for r in scope), f"站点 {site}")) + ("电影榜" if kind == "movie" else "电视剧榜"),
                metrics=metrics, entries=entries))
    return boards
