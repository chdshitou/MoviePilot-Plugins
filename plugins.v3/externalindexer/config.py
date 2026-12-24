"""外站索引扩展：15 站元数据注册表、安全策略下限与配置解析。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlsplit

from .safety import SitePolicy


@dataclass(frozen=True)
class SiteSpec:
    """单个支持站点的静态定义与硬安全下限。"""
    key: str
    name: str
    short: str
    domain: str
    tier: str  # tier1_api | tier2_api | tier3_html
    protocol: str
    auth_fields: tuple[str, ...]
    policy: SitePolicy
    categories: str = "电影/剧集"
    note: str = ""


SITE_SPECS: tuple[SiteSpec, ...] = (
    # Tier 1：珍贵大站，搜索 100% 走官方 API；可选填统计专用 Cookie（仅手动刷新统计时用，严禁轮询）
    SiteSpec("ptp", "PassThePopcorn", "PTP", "https://passthepopcorn.me", "tier1_api", "ptp_api",
             ("api_user", "api_key", "stats_cookie"), SitePolicy("tier1_api", 5.0, 60, 1800, allow_refresh=False, api_only=True),
             "电影", "搜索走官方 JSON API（ApiUser + ApiKey）；统计 Cookie 选填，仅手动点击刷新数据时用"),
    SiteSpec("btn", "BroadcasTheNet", "BTN", "https://broadcasthe.net", "tier1_api", "btn_rpc",
             ("api_key",), SitePolicy("tier1_api", 5.0, 60, 3600, allow_refresh=False, api_only=True),
             "剧集", "官方 JSON-RPC API（搜索与用户统计均走官方接口），硬限 ≤60 次/小时"),
    SiteSpec("hdb", "HDBits", "HDB", "https://hdbits.org", "tier1_api", "hdb_api",
             ("username", "passkey", "stats_cookie"), SitePolicy("tier1_api", 5.0, 60, 1800, allow_refresh=False, api_only=True),
             "电影/剧集", "搜索走官方 POST /api/torrents；统计 Cookie 选填，仅手动点击刷新数据时用"),
    SiteSpec("bhd", "BeyondHD", "BHD", "https://beyond-hd.me", "tier1_api", "bhd_api",
             ("api_key", "rss_key", "stats_cookie"), SitePolicy("tier1_api", 5.0, 60, 1800, allow_refresh=False, api_only=True),
             "电影/剧集", "搜索走官方 F3NIX API；统计 Cookie 选填，仅手动点击刷新数据时用"),

    # Tier 2：标准官方 API / Gazelle JSON 站
    SiteSpec("blu", "Blutopia", "BLU", "https://blutopia.cc", "tier2_api", "unit3d_api",
             ("api_key",), SitePolicy("tier2_api", 3.0, 100, 1200, allow_refresh=False, api_only=True),
             "电影/剧集", "Unit3D 官方 API Token（搜索与统计均走官方接口），支持 TMDB/IMDb 精准直搜"),
    SiteSpec("acm", "AsianCinema", "ACM", "https://eiga.moi", "tier2_api", "unit3d_api",
             ("api_key",), SitePolicy("tier2_api", 3.0, 100, 1200, allow_refresh=False, api_only=True),
             "电影/剧集", "Unit3D 官方 API Token（主域 eiga.moi，搜索与统计均走官方接口）"),
    SiteSpec("fl", "FileList", "FL", "https://filelist.io", "tier2_api", "filelist_api",
             ("username", "passkey", "stats_cookie"), SitePolicy("tier2_api", 3.0, 100, 1200, allow_refresh=False, api_only=True),
             "电影/剧集/动漫", "搜索走官方 api.php JSON；统计 Cookie 选填，仅手动点击刷新数据时用"),
    SiteSpec("ant", "Anthelion", "ANT", "https://anthelion.me", "tier2_api", "gazelle_json",
             ("api_key", "cookie"), SitePolicy("tier2_api", 4.0, 80, 1800, allow_refresh=False, api_only=True),
             "电影", "Gazelle 官方 API Key（优先）或 Cookie JSON 检索"),
    SiteSpec("ar", "AlphaRatio", "AR", "https://alpharatio.cc", "tier2_api", "gazelle_json",
             ("cookie", "api_key"), SitePolicy("tier2_api", 4.0, 80, 1200, allow_refresh=False, api_only=False),
             "电影/剧集/综合", "Gazelle ajax.php JSON 检索"),
    SiteSpec("red", "Redacted", "RED", "https://redacted.sh", "tier2_api", "gazelle_json",
             ("api_key",), SitePolicy("tier2_api", 3.0, 60, 1800, allow_refresh=False, api_only=True, max_per_10s=4),
             "音乐/电子书/软件", "官方 Gazelle API Key，额外遵循 ≤4次/10秒短窗限频"),

    # Tier 3：Cookie HTML 站（保守限频、遇 CF/403 立即熔断）
    SiteSpec("hdf", "HD-Forever", "HD-F", "https://hdf.world", "tier3_html", "hdf_html",
             ("cookie",), SitePolicy("tier3_html", 5.0, 40, 1800, allow_refresh=False, api_only=False),
             "电影/剧集", "法语 Gazelle HTML 检索，保守限频"),
    SiteSpec("hdspace", "HD-Space", "HD-Space", "https://hd-space.org", "tier3_html", "xbtit_html",
             ("cookie",), SitePolicy("tier3_html", 5.0, 40, 1800, allow_refresh=False, api_only=False),
             "电影/剧集", "XBTIT HTML 检索，保守限频"),
    SiteSpec("hdt", "HD-Torrents", "HD-T", "https://hd-torrents.org", "tier3_html", "xbtit_html",
             ("cookie",), SitePolicy("tier3_html", 5.0, 40, 1800, allow_refresh=False, api_only=False),
             "电影/剧集", "XBTIT HTML 检索，保守限频"),
    SiteSpec("ipt", "IPTorrents", "IPT", "https://iptorrents.com", "tier3_html", "ipt_html",
             ("cookie",), SitePolicy("tier3_html", 5.0, 40, 1800, allow_refresh=False, api_only=False),
             "电影/剧集/综合", "自定义 HTML /t 检索，遇 CF 盾立即熔断"),
    SiteSpec("bluebird", "BlueBird", "BlueBird", "https://bluebird-hd.org", "tier3_html", "bluebird_html",
             ("cookie",), SitePolicy("tier3_html", 5.0, 40, 1800, allow_refresh=False, api_only=False),
             "电影/剧集", "俄语 HD 站 /browse.php HTML 检索"),
)

SITE_MAP: dict[str, SiteSpec] = {spec.key: spec for spec in SITE_SPECS}
DOMAIN_TO_KEY: dict[str, str] = {
    urlsplit(spec.domain).hostname.lower(): spec.key for spec in SITE_SPECS
}
DOMAIN_TO_KEY.update({
    "asiancinema.me": "acm",
    "eiga.moi": "acm",
    "blutopia.xyz": "blu",
    "flro.org": "fl",
    "redacted.ch": "red",
    "hd-torrents.me": "hdt",
    "hd-torrents.net": "hdt",
    "hdts.ru": "hdt",
})


def safe_proxy_url(raw: Any) -> str:
    """校验可选独立固定代理地址（http/https/socks5/socks5h）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https", "socks5", "socks5h") or not parsed.hostname:
        raise ValueError("固定代理地址格式无效，应为 http://... 或 socks5://...")
    return text


def site_key_from_domain(domain: str) -> Optional[str]:
    """根据站点域名反查本插件托管的 site_key。"""
    text = str(domain or "").strip().lower()
    if not text:
        return None
    host = urlsplit(text).hostname if "://" in text else text.split("/")[0]
    host = (host or "").lower().removeprefix("www.")
    if host in DOMAIN_TO_KEY:
        return DOMAIN_TO_KEY[host]
    for known, key in DOMAIN_TO_KEY.items():
        if host == known.removeprefix("www.") or host.endswith("." + known.removeprefix("www.")):
            return key
    return None


@dataclass
class SiteCredential:
    """单个站点的运行时凭据与自定义域名覆盖。"""
    api_user: str = ""
    api_key: str = ""
    username: str = ""
    passkey: str = ""
    rss_key: str = ""
    cookie: str = ""
    domain: str = ""

    def secret_values(self) -> list[str]:
        return [v for v in (self.api_user, self.api_key, self.passkey, self.rss_key, self.cookie) if v]


@dataclass
class Config:
    """插件配置；任何用户参数都不能放宽站点硬安全下限。"""
    enabled: bool = False
    enabled_sites: list[str] = field(default_factory=list)
    enrich_cn_info: bool = True
    proxy_url: str = ""
    timeout: int = 20
    extra_min_interval: float = 0.0
    tier1_browse_cache_hours: int = 24
    credentials: dict[str, SiteCredential] = field(default_factory=dict)

    @staticmethod
    def _parse_bool(val: Any, name: str) -> bool:
        if isinstance(val, bool):
            return val
        if val is None or val == "":
            return False
        if isinstance(val, (int, float)) and val in (0, 1):
            return bool(val)
        raise ValueError(f"{name} 必须是开关值")

    @classmethod
    def parse(cls, raw: Optional[dict]) -> Config:
        raw = dict(raw or {})
        enabled = cls._parse_bool(raw.get("enabled", False), "enabled")
        enrich_cn_info = cls._parse_bool(raw.get("enrich_cn_info", True), "enrich_cn_info")
        selected = raw.get("enabled_sites") or []
        if isinstance(selected, str):
            selected = [x.strip().lower() for x in selected.split(",") if x.strip()]
        enabled_sites = [s for s in dict.fromkeys(str(x).strip().lower() for x in selected) if s in SITE_MAP]
        proxy_url = safe_proxy_url(raw.get("proxy_url", ""))
        raw_timeout = raw.get("timeout", 20)
        try:
            timeout = 20 if raw_timeout in (None, "") else max(5, min(120, int(float(raw_timeout))))
        except (TypeError, ValueError):
            timeout = 20
        raw_extra = raw.get("extra_min_interval", 0.0)
        try:
            extra_min_interval = 0.0 if raw_extra in (None, "") else max(0.0, min(3600.0, float(raw_extra)))
        except (TypeError, ValueError):
            extra_min_interval = 0.0
        raw_cache_h = raw.get("tier1_browse_cache_hours", 24)
        try:
            tier1_browse_cache_hours = 24 if raw_cache_h in (None, "") else max(1, min(168, int(float(raw_cache_h))))
        except (TypeError, ValueError):
            tier1_browse_cache_hours = 24

        credentials: dict[str, SiteCredential] = {}
        for spec in SITE_SPECS:
            k = spec.key
            cred = SiteCredential(
                api_user=str(raw.get(f"{k}_api_user", "") or "").strip(),
                api_key=str(raw.get(f"{k}_api_key", "") or "").strip(),
                username=str(raw.get(f"{k}_username", "") or "").strip(),
                passkey=str(raw.get(f"{k}_passkey", "") or "").strip(),
                rss_key=str(raw.get(f"{k}_rss_key", "") or "").strip(),
                cookie=str(raw.get(f"{k}_cookie", "") or "").strip(),
                domain=str(raw.get(f"{k}_domain", "") or "").strip().rstrip("/"),
            )
            credentials[k] = cred
        return cls(
            enabled=enabled,
            enabled_sites=enabled_sites,
            enrich_cn_info=enrich_cn_info,
            proxy_url=proxy_url,
            timeout=timeout,
            extra_min_interval=extra_min_interval,
            tier1_browse_cache_hours=tier1_browse_cache_hours,
            credentials=credentials,
        )

    def effective_domain(self, site_key: str) -> str:
        cred = self.credentials.get(site_key)
        if cred and cred.domain and cred.domain.startswith(("http://", "https://")):
            return cred.domain.rstrip("/")
        return SITE_MAP[site_key].domain.rstrip("/")

    def policies(self) -> dict[str, SitePolicy]:
        """用户额外间隔只会让限频更严格，绝不放宽硬安全下限。"""
        result: dict[str, SitePolicy] = {}
        for spec in SITE_SPECS:
            p = spec.policy
            result[spec.key] = SitePolicy(
                tier=p.tier,
                min_interval_sec=p.min_interval_sec + self.extra_min_interval,
                max_per_hour=p.max_per_hour,
                cooldown_sec=p.cooldown_sec,
                allow_refresh=False,  # 硬护栏：一律禁用自动扫首页
                api_only=p.api_only,
                max_per_10s=p.max_per_10s,
            )
        return result

    def all_secrets(self) -> list[str]:
        out: list[str] = []
        for cred in self.credentials.values():
            out.extend(cred.secret_values())
        return out
