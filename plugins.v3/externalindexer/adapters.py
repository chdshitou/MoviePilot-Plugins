"""15 个外站的纯函数请求构造与响应解析器（零网络 IO、零第三方依赖，可全量离线单测）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
from typing import Any, Optional
from urllib.parse import urlencode, urljoin

from .config import SiteCredential, SiteSpec


@dataclass
class SearchQuery:
    """标准化检索条件；优先使用 IMDb/TMDB/TVDB ID 实现单次精准命中。"""
    keyword: str = ""
    imdb_id: str = ""
    tmdb_id: str = ""
    tvdb_id: str = ""
    mtype: str = ""  # movie | tv | ""
    page: int = 0

    def clean_imdb(self) -> str:
        raw = str(self.imdb_id or "").strip()
        if not raw and re.fullmatch(r"tt\d{6,9}", self.keyword.strip(), re.I):
            raw = self.keyword.strip()
        m = re.search(r"tt\d{6,9}", raw, re.I)
        return m.group(0).lower() if m else ""

    def imdb_digits(self) -> str:
        imdb = self.clean_imdb()
        return imdb[2:] if imdb else ""

    def effective_term(self) -> str:
        return self.clean_imdb() or self.keyword.strip()


@dataclass
class RequestSpec:
    """纯数据 HTTP 请求描述，由宿主执行层经安全护栏发包。"""
    method: str  # GET | POST
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    json_body: Optional[dict[str, Any]] = None
    cookies: str = ""


@dataclass
class ParsedTorrent:
    """统一标准化种子条目，直接映射到 MoviePilot V3 TorrentInfo。"""
    title: str
    enclosure: str
    page_url: str = ""
    description: str = ""
    size: int = 0
    seeders: int = 0
    peers: int = 0
    grabs: int = 0
    pubdate: str = ""
    imdb_id: str = ""
    tmdb_id: str = ""
    category: str = ""
    labels: list[str] = field(default_factory=list)
    downloadvolumefactor: float = 1.0
    uploadvolumefactor: float = 1.0
    hit_and_run: bool = False


class AdapterError(RuntimeError):
    """站点返回明确业务错误或鉴权/限流错误。"""
    def __init__(self, message: str, should_cooldown: bool = False):
        super().__init__(message)
        self.should_cooldown = should_cooldown


def _to_int(val: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(str(val).replace(",", "").strip())))
    except (TypeError, ValueError):
        return default


def _parse_number_str(raw: str) -> float:
    """智能解析美式/欧式/法俄千分位与小数格式（如 8,470.03 / 8.470,03 / 8 470,03 -> 8470.03；127 680 -> 127680）。"""
    s = re.sub(r"[\s\u00a0]+", "", str(raw or "").strip())
    if not s:
        return 0.0
    if "," in s and "." in s:
        # 哪一个分隔符出现在后面，哪一个就是小数点，前面的全部作为千分位移除
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = parts[0] + "." + parts[1]
        else:
            s = s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]):
            s = "".join(parts)
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_size_bytes(raw: Any) -> int:
    if isinstance(raw, (int, float)) and raw >= 0:
        return int(raw)
    text = str(raw or "").replace("\u00a0", " ").strip()
    if re.fullmatch(r"[\d,]+", text):
        return int(text.replace(",", ""))
    m = re.search(
        r"([\d][\d\s,.]*?)\s*(Pi?B|Ti?B|Gi?B|Mi?B|Ki?B|B|Pio|Tio|Gio|Mio|Kio|Po|To|Go|Mo|Ko|o|ПиБ|ТиБ|ГиБ|МиБ|КиБ|ПБ|ТБ|ГБ|МБ|КБ|Б)\b",
        text, re.I,
    )
    if not m:
        return 0
    num = _parse_number_str(m.group(1))
    unit = m.group(2).upper().replace("IB", "B").replace("IO", "O").replace("ИБ", "Б")
    unit_map = {
        "B": 1, "O": 1, "Б": 1,
        "KB": 1024, "KO": 1024, "КБ": 1024,
        "MB": 1024**2, "MO": 1024**2, "МБ": 1024**2,
        "GB": 1024**3, "GO": 1024**3, "ГБ": 1024**3,
        "TB": 1024**4, "TO": 1024**4, "ТБ": 1024**4,
        "PB": 1024**5, "PO": 1024**5, "ПБ": 1024**5,
    }
    return int(num * unit_map.get(unit, 1))


def _format_pubdate(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (int, float)) and raw > 0:
        ts = float(raw) / 1000.0 if raw > 1e12 else float(raw)
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    text = str(raw).strip()
    if text.isdigit() and len(text) >= 9:
        return _format_pubdate(int(text))
    return text.replace("T", " ").replace("Z", "")[:19]


def _extract_common_labels(text: str, extra: list[str] | None = None) -> list[str]:
    labels: list[str] = []
    for item in extra or []:
        s = str(item or "").strip()
        if s and s not in labels:
            labels.append(s)
    hay = text.lower()
    checks = (
        ("DoVi", r"\bdovi\b|dolby[\s.]?vision|\bdv\b"),
        ("HDR", r"\bhdr10\+?\b|\bhdr\b"),
        ("中字", r"中字|中英|简中|繁中|chinese|chs|cht"),
        ("国配", r"国语|国配|mandarin|cantonese"),
    )
    for label, pattern in checks:
        if label not in labels and re.search(pattern, hay, re.I):
            labels.append(label)
    return labels


def _infer_category(text: str, hint: str = "") -> str:
    combined = f"{hint} {text}".lower()
    if any(k in combined for k in ("tv", "series", "episode", "season", "s0", "s1", "s2", "剧", "série")):
        return "电视剧"
    if any(k in combined for k in ("movie", "film", "cinema", "电影", "feature")):
        return "电影"
    return ""


def _require(value: str, label: str, site_name: str) -> str:
    if not value:
        raise AdapterError(f"{site_name} 未配置必填凭据：{label}", should_cooldown=False)
    return value


# ---------------------------------------------------------------------------
# 1. 请求构造
# ---------------------------------------------------------------------------

def build_request(spec: SiteSpec, cred: SiteCredential, domain: str, query: SearchQuery) -> RequestSpec:
    """按站点协议构造合规请求；Tier 1 大站强制走官方 API。"""
    proto = spec.protocol
    term = query.effective_term()
    imdb = query.clean_imdb()
    imdb_num = query.imdb_digits()

    if proto == "ptp_api":
        api_user = _require(cred.api_user, "ApiUser", spec.name)
        api_key = _require(cred.api_key, "ApiKey", spec.name)
        params = {"action": "advanced", "json": "noredirect"}
        if term:
            params["searchstr"] = term
        return RequestSpec(
            method="GET",
            url=f"{domain}/torrents.php?{urlencode(params)}",
            headers={"ApiUser": api_user, "ApiKey": api_key, "Accept": "application/json"},
        )

    if proto == "btn_rpc":
        api_key = _require(cred.api_key, "API Key", spec.name)
        flt: dict[str, Any] = {}
        if imdb_num:
            flt["imdb"] = imdb_num
        elif query.tvdb_id:
            flt["tvdb"] = str(query.tvdb_id)
        elif query.keyword.strip():
            flt["search"] = query.keyword.strip()
        return RequestSpec(
            method="POST",
            url="https://api.broadcasthe.net/",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json_body={"jsonrpc": "2.0", "method": "getTorrents", "params": [api_key, flt, 50, max(0, query.page) * 50], "id": 1},
        )

    if proto == "hdb_api":
        username = _require(cred.username, "Username", spec.name)
        passkey = _require(cred.passkey, "Passkey", spec.name)
        body: dict[str, Any] = {"username": username, "passkey": passkey, "limit": 50}
        if imdb_num:
            body["imdb"] = {"id": int(imdb_num)}
        elif query.keyword.strip():
            body["search"] = query.keyword.strip()
        return RequestSpec(
            method="POST",
            url=f"{domain}/api/torrents",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json_body=body,
        )

    if proto == "bhd_api":
        api_key = _require(cred.api_key, "API Key", spec.name)
        body = {"action": "search", "page": max(1, query.page + 1)}
        if cred.rss_key:
            body["rsskey"] = cred.rss_key
        if imdb:
            body["imdb_id"] = imdb
        elif query.tmdb_id:
            body["tmdb_id"] = str(query.tmdb_id)
        elif query.keyword.strip():
            body["search"] = query.keyword.strip()
        return RequestSpec(
            method="POST",
            url=f"{domain}/api/torrents/{api_key}",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json_body=body,
        )

    if proto == "unit3d_api":
        token = _require(cred.api_key, "API Token", spec.name)
        params: dict[str, Any] = {"perPage": 50, "page": max(1, query.page + 1)}
        if query.tmdb_id:
            params["tmdbId"] = str(query.tmdb_id)
        elif imdb_num:
            params["imdbId"] = imdb_num
        elif query.keyword.strip():
            params["name"] = query.keyword.strip()
        return RequestSpec(
            method="GET",
            url=f"{domain}/api/torrents/filter?{urlencode(params)}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )

    if proto == "filelist_api":
        username = _require(cred.username, "Username", spec.name)
        passkey = _require(cred.passkey, "Passkey", spec.name)
        params = {"username": username, "passkey": passkey, "action": "search-torrents"}
        if imdb:
            params["type"] = "imdb"
            params["query"] = imdb
        else:
            params["type"] = "name"
            params["query"] = query.keyword.strip()
        return RequestSpec(
            method="GET",
            url=f"{domain}/api.php?{urlencode(params)}",
            headers={"Accept": "application/json"},
        )

    if proto == "gazelle_json":
        headers = {"Accept": "application/json"}
        cookies = ""
        if cred.api_key:
            headers["Authorization"] = cred.api_key
        elif cred.cookie and spec.key != "red":
            cookies = cred.cookie
        else:
            raise AdapterError(f"{spec.name} 未配置必填凭据：API Key" + (" 或 Cookie" if spec.key != "red" else ""))
        params = {"action": "browse", "page": max(1, query.page + 1)}
        # AR 与 RED 不支持按 IMDb ID 检索，直接使用英文片名/关键词；ANT 支持 IMDb ID
        search_val = query.keyword.strip() if spec.key in ("ar", "red") else term
        if search_val:
            params["searchstr"] = search_val
        return RequestSpec(
            method="GET",
            url=f"{domain}/ajax.php?{urlencode(params)}",
            headers=headers,
            cookies=cookies,
        )

    # Tier 3 Cookie HTML 站点
    cookie = _require(cred.cookie, "Cookie", spec.name)
    if proto == "hdf_html":
        params = {"searchstr": term, "page": max(1, query.page + 1)} if term else {"page": max(1, query.page + 1)}
        return RequestSpec("GET", f"{domain}/torrents.php?{urlencode(params)}", cookies=cookie)
    if proto == "xbtit_html":
        if spec.key == "hdspace":
            # HD-Space 默认 search 字段按标题匹配，直接使用英文片名避免发 tt... 返回 0 条
            kw = query.keyword.strip()
            params = {"page": "torrents", "search": kw, "active": "0"}
            return RequestSpec("GET", f"{domain}/index.php?{urlencode(params)}", cookies=cookie)
        params = {"search": term, "active": "0"}
        return RequestSpec("GET", f"{domain}/torrents.php?{urlencode(params)}", cookies=cookie)
    if proto == "ipt_html":
        params = {"q": term} if term else {}
        url = f"{domain}/t?{urlencode(params)}" if params else f"{domain}/t"
        return RequestSpec("GET", url, cookies=cookie)
    if proto == "bluebird_html":
        # BlueBird browse.php?search= 仅按片名检索，不识别 IMDb ID
        kw = query.keyword.strip()
        params = {"search": kw} if kw else {}
        url = f"{domain}/browse.php?{urlencode(params)}" if params else f"{domain}/browse.php"
        return RequestSpec("GET", url, cookies=cookie)

    raise AdapterError(f"不支持的站点协议：{proto}")


# ---------------------------------------------------------------------------
# 2. JSON 响应解析器
# ---------------------------------------------------------------------------

def _parse_ptp(body: str, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    authkey = str(data.get("AuthKey") or "")
    passkey = str(data.get("PassKey") or "")
    out: list[ParsedTorrent] = []
    for movie in data.get("Movies") or []:
        m_title = str(movie.get("Title") or "")
        year = str(movie.get("Year") or "")
        imdb = f"tt{movie['ImdbId']}" if movie.get("ImdbId") and not str(movie["ImdbId"]).startswith("tt") else str(movie.get("ImdbId") or "")
        gid = movie.get("GroupId") or ""
        for t in movie.get("Torrents") or []:
            tid = t.get("Id")
            if not tid:
                continue
            rname = str(t.get("ReleaseName") or "").strip() or f"{m_title} ({year})".strip()
            spec_str = " ".join(str(t.get(k) or "") for k in ("Resolution", "Source", "Codec", "Container") if t.get(k))
            extra = []
            if t.get("GoldenPopcorn"):
                extra.append("GoldenPopcorn")
            if t.get("Checked"):
                extra.append("Checked")
            if t.get("Scene"):
                extra.append("Scene")
            fl = str(t.get("FreeleechType") or "").lower()
            dl_factor = 0.0 if ("free" in fl or "neutral" in fl) else (0.5 if "half" in fl else 1.0)
            dl_params = {"action": "download", "id": tid}
            if authkey:
                dl_params["authkey"] = authkey
            if passkey:
                dl_params["torrent_pass"] = passkey
            out.append(ParsedTorrent(
                title=rname,
                description=f"{m_title} ({year}) · {spec_str}".strip(" ·"),
                enclosure=f"{domain}/torrents.php?{urlencode(dl_params)}",
                page_url=f"{domain}/torrents.php?id={gid}&torrentid={tid}",
                size=_parse_size_bytes(t.get("Size")),
                seeders=_to_int(t.get("Seeders")),
                peers=_to_int(t.get("Leechers")),
                grabs=_to_int(t.get("Snatched")),
                pubdate=_format_pubdate(t.get("UploadTime")),
                imdb_id=imdb,
                category="电影",
                labels=_extract_common_labels(f"{rname} {spec_str}", extra),
                downloadvolumefactor=dl_factor,
                uploadvolumefactor=1.0,
            ))
    return out


def _parse_btn(body: str, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    if data.get("error"):
        err = data["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        cool = any(w in msg.lower() for w in ("limit", "exceeded", "banned", "invalid"))
        raise AdapterError(f"BTN API 错误：{msg}", should_cooldown=cool)
    result = data.get("result") or {}
    torrents = result.get("torrents") or {}
    items = list(torrents.values()) if isinstance(torrents, dict) else list(torrents)
    out: list[ParsedTorrent] = []
    for t in items:
        rname = str(t.get("ReleaseName") or "").strip()
        dl = str(t.get("DownloadURL") or "").strip()
        if not rname or not dl:
            continue
        series = str(t.get("Series") or "")
        group = str(t.get("GroupName") or "")
        spec_str = " ".join(str(t.get(k) or "") for k in ("Resolution", "Source", "Codec", "Container") if t.get(k))
        imdb_raw = str(t.get("ImdbID") or "").strip()
        imdb = f"tt{imdb_raw}" if imdb_raw and not imdb_raw.startswith("tt") else imdb_raw
        extra = [str(t["Origin"])] if t.get("Origin") else []
        out.append(ParsedTorrent(
            title=rname,
            description=f"{series} · {group} · {spec_str}".strip(" ·"),
            enclosure=dl,
            page_url=f"{domain}/torrents.php?id={t.get('GroupID', '')}&torrentid={t.get('TorrentID', '')}",
            size=_parse_size_bytes(t.get("Size")),
            seeders=_to_int(t.get("Seeders")),
            peers=_to_int(t.get("Leechers")),
            grabs=_to_int(t.get("Snatched")),
            pubdate=_format_pubdate(t.get("Time")),
            imdb_id=imdb,
            category="电视剧",
            labels=_extract_common_labels(f"{rname} {spec_str}", extra),
            downloadvolumefactor=0.0,  # BTN 全站 Freeleech
            uploadvolumefactor=1.0,
        ))
    return out


def _parse_hdb(body: str, cred: SiteCredential, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    if data.get("status") not in (0, None):
        msg = str(data.get("message") or f"status={data.get('status')}")
        raise AdapterError(f"HDBits API 错误：{msg}", should_cooldown=True)
    out: list[ParsedTorrent] = []
    for t in data.get("data") or []:
        tid = t.get("id")
        if not tid:
            continue
        filename = str(t.get("filename") or "").strip()
        name = str(t.get("name") or "").strip()
        use_name = t.get("type_category") == 7 or t.get("type_medium") == 1
        title = name if (use_name and name) else (filename[:-8] if filename.endswith(".torrent") else (filename or name))
        imdb_obj = t.get("imdb") or {}
        imdb_num = str(imdb_obj.get("id") or "").strip() if isinstance(imdb_obj, dict) else ""
        imdb = f"tt{imdb_num.zfill(7)}" if imdb_num.isdigit() else ""
        fl = str(t.get("freeleech") or "").lower() == "yes"
        half = (t.get("type_medium") in (1, 4, 5) or t.get("type_origin") == 1 or t.get("type_category") in (2, 3))
        dl_factor = 0.0 if fl else (0.5 if half else 1.0)
        extra = ["Internal"] if t.get("type_origin") == 1 else []
        dl_name = filename or f"{tid}.torrent"
        out.append(ParsedTorrent(
            title=title,
            description=name if name != title else "",
            enclosure=f"{domain}/download.php/{tid}/{dl_name}?passkey={cred.passkey}",
            page_url=f"{domain}/details.php?id={tid}",
            size=_parse_size_bytes(t.get("size")),
            seeders=_to_int(t.get("seeders")),
            peers=_to_int(t.get("leechers")),
            grabs=_to_int(t.get("times_completed")),
            pubdate=_format_pubdate(t.get("added")),
            imdb_id=imdb,
            category="电影" if t.get("type_category") == 1 else ("电视剧" if t.get("type_category") == 2 else ""),
            labels=_extract_common_labels(f"{title} {name}", extra),
            downloadvolumefactor=dl_factor,
            uploadvolumefactor=1.0,
        ))
    return out


def _parse_bhd(body: str, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    if data.get("status_code") == 0 or data.get("success") is False:
        msg = str(data.get("status_message") or "BeyondHD API 错误")
        raise AdapterError(f"BeyondHD API 错误：{msg}", should_cooldown=True)
    out: list[ParsedTorrent] = []
    for t in data.get("results") or []:
        name = str(t.get("name") or "").strip()
        dl = str(t.get("download_url") or "").strip()
        if not name or not dl:
            continue
        dl_factor = 1.0
        if t.get("freeleech") or t.get("limited"):
            dl_factor = 0.0
        elif t.get("promo75"):
            dl_factor = 0.25
        elif t.get("promo50"):
            dl_factor = 0.5
        elif t.get("promo25"):
            dl_factor = 0.75
        extra = []
        if t.get("internal"):
            extra.append("Internal")
        if t.get("exclusive"):
            extra.append("Exclusive")
        if t.get("tv_pack"):
            extra.append("完结")
        subs = str(t.get("subtitles") or "")
        audios = str(t.get("audios") or "")
        if re.search(r"chinese|cantonese|mandarin", subs, re.I):
            extra.append("中字")
        if re.search(r"chinese|cantonese|mandarin", audios, re.I):
            extra.append("国配")
        imdb = str(t.get("imdb_id") or "").strip()
        tmdb = str(t.get("tmdb_id") or "").split("/")[-1]
        out.append(ParsedTorrent(
            title=name,
            description=str(t.get("category") or ""),
            enclosure=dl,
            page_url=str(t.get("url") or f"{domain}/torrents"),
            size=_parse_size_bytes(t.get("size")),
            seeders=_to_int(t.get("seeders")),
            peers=_to_int(t.get("leechers")),
            grabs=_to_int(t.get("times_completed")),
            pubdate=_format_pubdate(t.get("created_at")),
            imdb_id=imdb,
            tmdb_id=tmdb if tmdb.isdigit() else "",
            category=_infer_category(name, str(t.get("category") or "")),
            labels=_extract_common_labels(name, extra),
            downloadvolumefactor=dl_factor,
            uploadvolumefactor=1.0,
            hit_and_run=True,
        ))
    return out


def _parse_unit3d(body: str, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    items = data.get("data") if isinstance(data, dict) else data
    out: list[ParsedTorrent] = []
    for row in items or []:
        attr = row.get("attributes") if isinstance(row, dict) and isinstance(row.get("attributes"), dict) else row
        name = str(attr.get("name") or "").strip()
        dl = str(attr.get("download_link") or "").strip()
        if not name or not dl:
            continue
        fl_raw = str(attr.get("freeleech") or "").strip().lower()
        dl_factor = 0.0 if fl_raw in ("100%", "100", "true", "1") else (0.5 if fl_raw in ("50%", "50") else 1.0)
        up_factor = 2.0 if attr.get("double_upload") else 1.0
        extra = []
        if attr.get("internal"):
            extra.append("Internal")
        if attr.get("featured"):
            extra.append("Featured")
        imdb_raw = str(attr.get("imdb_id") or "").strip()
        imdb = f"tt{imdb_raw.zfill(7)}" if imdb_raw.isdigit() else imdb_raw
        tmdb_raw = str(attr.get("tmdb_id") or "").strip()
        out.append(ParsedTorrent(
            title=name,
            description=str(attr.get("category") or ""),
            enclosure=dl,
            page_url=str(attr.get("details_link") or f"{domain}/torrents/{row.get('id', '')}"),
            size=_parse_size_bytes(attr.get("size")),
            seeders=_to_int(attr.get("seeders")),
            peers=_to_int(attr.get("leechers")),
            grabs=_to_int(attr.get("times_completed")),
            pubdate=_format_pubdate(attr.get("created_at")),
            imdb_id=imdb,
            tmdb_id=tmdb_raw if tmdb_raw.isdigit() else "",
            category=_infer_category(name, str(attr.get("category") or "")),
            labels=_extract_common_labels(name, extra),
            downloadvolumefactor=dl_factor,
            uploadvolumefactor=up_factor,
        ))
    return out


def _parse_filelist(body: str, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    if isinstance(data, dict) and data.get("error"):
        raise AdapterError(f"FileList API 错误：{data['error']}", should_cooldown=True)
    out: list[ParsedTorrent] = []
    for t in (data if isinstance(data, list) else []):
        name = str(t.get("name") or "").strip()
        dl = str(t.get("download_link") or "").strip()
        if not name or not dl:
            continue
        imdb = str(t.get("imdb") or "").strip()
        if imdb and not imdb.startswith("tt"):
            imdb = f"tt{imdb}"
        out.append(ParsedTorrent(
            title=name,
            description=str(t.get("small_description") or t.get("category") or ""),
            enclosure=dl,
            page_url=f"{domain}/details.php?id={t.get('id', '')}",
            size=_parse_size_bytes(t.get("size")),
            seeders=_to_int(t.get("seeders")),
            peers=_to_int(t.get("leechers")),
            grabs=_to_int(t.get("times_completed")),
            pubdate=_format_pubdate(t.get("upload_date")),
            imdb_id=imdb,
            category=_infer_category(name, str(t.get("category") or "")),
            labels=_extract_common_labels(f"{name} {t.get('small_description', '')}", ["Internal"] if t.get("internal") else []),
            downloadvolumefactor=0.0 if t.get("freeleech") else 1.0,
            uploadvolumefactor=2.0 if t.get("doubleup") else 1.0,
        ))
    return out


def _parse_gazelle_json(body: str, spec: SiteSpec, domain: str) -> list[ParsedTorrent]:
    data = json.loads(body)
    if data.get("status") != "success":
        msg = str(data.get("error") or "Gazelle API 返回失败")
        raise AdapterError(f"{spec.name} API 错误：{msg}", should_cooldown=True)
    resp = data.get("response") or {}
    out: list[ParsedTorrent] = []
    for group in resp.get("results") or []:
        gname = str(group.get("groupName") or "").strip()
        artist = str(group.get("artist") or "").strip()
        year = str(group.get("groupYear") or "")
        gid = group.get("groupId") or ""
        imdb = str(group.get("imdbId") or "").strip()
        torrents = group.get("torrents")
        if isinstance(torrents, list):
            for t in torrents:
                tid = t.get("torrentId")
                if not tid:
                    continue
                if spec.key == "red":
                    fmt = " / ".join(str(t.get(k) or "") for k in ("media", "format", "encoding") if t.get(k))
                    title = f"{artist} - {gname} ({year}) [{fmt}]".strip(" -")
                    extra = [x for x in (t.get("format"), t.get("encoding"), t.get("media")) if x]
                    if t.get("hasLog"):
                        extra.append(f"Log {t.get('logScore', '')}%".strip())
                    if t.get("hasCue"):
                        extra.append("Cue")
                else:
                    rname = str(t.get("releaseName") or t.get("fileName") or "").strip()
                    spec_str = " ".join(str(t.get(k) or "") for k in ("resolution", "source", "codec", "container", "media", "format") if t.get(k))
                    title = rname or f"{gname} ({year}) {spec_str}".strip()
                    extra = [x for x in (t.get("resolution"), t.get("codec"), t.get("source")) if x]
                dl_factor = 0.0 if (t.get("isFreeleech") or t.get("isNeutralLeech") or t.get("isPersonalFreeleech")) else 1.0
                out.append(ParsedTorrent(
                    title=title,
                    description=f"{gname} ({year})" if gname else "",
                    enclosure=f"{domain}/torrents.php?action=download&id={tid}",
                    page_url=f"{domain}/torrents.php?id={gid}&torrentid={tid}",
                    size=_parse_size_bytes(t.get("size")),
                    seeders=_to_int(t.get("seeders")),
                    peers=_to_int(t.get("leechers")),
                    grabs=_to_int(t.get("snatches")),
                    pubdate=_format_pubdate(t.get("time") or group.get("groupTime")),
                    imdb_id=imdb,
                    category="" if spec.key == "red" else _infer_category(title, str(group.get("category") or "")),
                    labels=_extract_common_labels(title, extra),
                    downloadvolumefactor=dl_factor,
                    uploadvolumefactor=1.0,
                ))
        else:
            # 扁平结果（如 AlphaRatio）
            tid = group.get("torrentId") or gid
            if not tid or not gname:
                continue
            dl_factor = 0.0 if (group.get("isFreeleech") or group.get("isNeutralLeech")) else 1.0
            out.append(ParsedTorrent(
                title=gname,
                description=str(group.get("category") or ""),
                enclosure=f"{domain}/torrents.php?action=download&id={tid}",
                page_url=f"{domain}/torrents.php?id={gid}&torrentid={tid}",
                size=_parse_size_bytes(group.get("size")),
                seeders=_to_int(group.get("seeders")),
                peers=_to_int(group.get("leechers")),
                grabs=_to_int(group.get("snatches")),
                pubdate=_format_pubdate(group.get("groupTime")),
                imdb_id=imdb,
                category=_infer_category(gname, str(group.get("category") or "")),
                labels=_extract_common_labels(gname),
                downloadvolumefactor=dl_factor,
                uploadvolumefactor=1.0,
            ))
    return out


# ---------------------------------------------------------------------------
# 3. 轻量 stdlib HTML 表格解析器（供 Tier 3：HD-F / HD-Space / HD-T / IPT / BlueBird）
# ---------------------------------------------------------------------------

class _RowExtractor(HTMLParser):
    """提取 HTML 表格中每行的单元格文本与全部 <a> 链接，兼容 HTML5 省略 </td>/</tr> 的写法。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []
        self._cur_cell_text: list[str] = []
        self._cur_link: Optional[dict[str, str]] = None

    def _current_row(self) -> Optional[dict[str, Any]]:
        return self._stack[-1] if self._stack else None

    def _flush_cell(self, row: dict[str, Any]) -> None:
        if row.get("_in_td"):
            row["cells"].append(" ".join("".join(self._cur_cell_text).split()))
            row["_in_td"] = False
            self._cur_cell_text = []

    def _flush_link(self, row: dict[str, Any]) -> None:
        if self._cur_link is not None:
            self._cur_link["text"] = " ".join(self._cur_link["text"].split())
            row["links"].append(self._cur_link)
            self._cur_link = None

    def _flush_row(self) -> None:
        if not self._stack:
            return
        row = self._stack.pop()
        self._flush_link(row)
        self._flush_cell(row)
        if row["cells"] and row["links"]:
            self.rows.append({
                "class": row["class"],
                "id": row["id"],
                "group_id": row["group_id"],
                "cells": row["cells"],
                "links": row["links"],
            })

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "table":
            # 嵌套表格开始前不破坏外层，直接通过 _stack 隔离
            return
        if tag == "tr":
            # 遇到新 <tr> 且栈顶同层级没有闭合时先刷出上一行（兼容 IPT 等无 </tr> 写法）
            if self._stack and self._stack[-1].get("_table_depth", 0) == 0:
                self._flush_row()
            self._stack.append({
                "class": attr_map.get("class", ""),
                "id": attr_map.get("id", ""),
                "group_id": attr_map.get("group-id", ""),
                "cells": [],
                "links": [],
                "_in_td": False,
                "_table_depth": 0,
            })
        elif tag in ("td", "th"):
            row = self._current_row()
            if row is not None:
                self._flush_link(row)
                self._flush_cell(row)
                row["_in_td"] = True
                self._cur_cell_text = []
        elif tag == "a":
            row = self._current_row()
            if row is not None:
                self._flush_link(row)
                self._cur_link = {
                    "href": attr_map.get("href", ""),
                    "title": attr_map.get("title", ""),
                    "class": attr_map.get("class", ""),
                    "text": "",
                }

    def handle_data(self, data: str):
        row = self._current_row()
        if row is not None and row.get("_in_td"):
            self._cur_cell_text.append(data)
        if self._cur_link is not None:
            self._cur_link["text"] += data

    def handle_endtag(self, tag: str):
        row = self._current_row()
        if tag == "a" and row is not None:
            self._flush_link(row)
        elif tag in ("td", "th") and row is not None:
            self._flush_cell(row)
        elif tag == "tr":
            self._flush_row()

    def close(self):
        super().close()
        while self._stack:
            self._flush_row()


def _parse_gazelle_html_table(body: str, spec: SiteSpec, domain: str) -> list[ParsedTorrent]:
    """解析 HD-F 等 Gazelle 分组/扁平 HTML 列表，将组行片名、年份与 IMDb 合并到每个版本种子。"""
    parser = _RowExtractor()
    parser.feed(body or "")
    parser.close()
    base = domain.rstrip("/") + "/"
    group_titles: dict[str, str] = {}
    group_imdb: dict[str, str] = {}
    out: list[ParsedTorrent] = []

    # 第一遍：收集所有 Gazelle 组行（tr.group 或无 torrentid 的 torrents.php?id=...）的片名与 IMDb
    for row in parser.rows:
        row_cls = row["class"].lower()
        links = row["links"]
        gid = row.get("group_id") or ""
        if not gid:
            for l in links:
                m = re.search(r"torrents\.php\?[^#]*?(?:[?&]|\b)id=(\d+)", l["href"], re.I)
                if m and "action=download" not in l["href"].lower():
                    gid = m.group(1)
                    break
        if not gid:
            continue
        is_group_row = "group_torrent" not in row_cls and ("group" in row_cls or not any(
            "torrentid=" in l["href"].lower() for l in links
        ))
        if not is_group_row:
            continue
        for l in links:
            href = l["href"]
            if "torrents.php?" in href.lower() and "torrentid=" not in href.lower() and "action=download" not in href.lower():
                text = (l["text"] or "").strip()
                if text and text.lower() not in ("view torrent", "dl", "fl", "t"):
                    year_m = re.search(r"[\[(](19\d{2}|20\d{2})[\])]", " ".join(row["cells"]))
                    title = text
                    if year_m and year_m.group(1) not in title:
                        title = f"{title} ({year_m.group(1)})"
                    group_titles[gid] = title
                    break
        imdb_m = re.search(r"tt\d{6,9}", " ".join(l["href"] for l in links), re.I)
        if imdb_m:
            group_imdb[gid] = imdb_m.group(0).lower()

    # 第二遍：提取具体种子行，补全主片名
    for row in parser.rows:
        row_cls = row["class"].lower()
        if "group" in row_cls and "group_torrent" not in row_cls:
            continue
        gid_cls_m = re.search(r"\bgroupid_(\d+)\b", row_cls)
        links = row["links"]
        dl_link = next((l["href"] for l in links if re.search(r"action=download|download\.php", l["href"], re.I)), "")
        # 严格跳过 Permalien（title="Permalien" / text="P" / "PL"）以及 T/FL/DL 按钮链接，选真正的版本详情链
        ignore_titles = {"permalien", "permalink", "télécharger", "download", "jeton freeleech", "view torrent", "torrent"}
        ignore_texts = {"p", "pl", "t", "dl", "fl"}
        detail_obj = next((
            l for l in links
            if re.search(r"torrents\.php\?[^#]*torrentid=\d+", l["href"], re.I)
            and "action=download" not in l["href"].lower()
            and (l["title"] or "").strip().lower() not in ignore_titles
            and (l["text"] or "").strip().lower() not in ignore_texts
            and len((l["text"] or "").strip()) >= 4
        ), None)
        if not detail_obj:
            detail_obj = next((
                l for l in links
                if re.search(r"torrents\.php\?[^#]*\bid=\d+[^#]*torrentid=\d+", l["href"], re.I)
                and "action=download" not in l["href"].lower()
                and (l["text"] or "").strip().lower() not in ignore_texts
            ), None)
        if not dl_link or not detail_obj:
            continue
        gid_m = re.search(r"torrents\.php\?[^#]*?(?:[?&]|\b)id=(\d+)", detail_obj["href"], re.I)
        gid = row.get("group_id") or (gid_cls_m.group(1) if gid_cls_m else "") or (gid_m.group(1) if gid_m else "")
        spec_text = (detail_obj["text"] or "").strip()
        media_link = next((
            (l["text"] or "").strip() for l in links
            if "media=" in l["href"].lower() and (l["text"] or "").strip()
        ), "")
        if media_link and media_link.lower() not in spec_text.lower():
            spec_text = f"{media_link} / {spec_text}" if spec_text else media_link
        attr_title = (detail_obj["title"] or "").strip()
        if attr_title.lower() in ignore_titles:
            attr_title = ""
        parent_title = group_titles.get(gid, "")
        # 主标题优先：完整发布名属性 > 父组片名 + 版本规格 > 文本自身
        if attr_title and len(attr_title) >= len(spec_text):
            title = attr_title
            desc = f"{parent_title} · {spec_text}".strip(" ·") if parent_title else spec_text
        elif parent_title:
            title = f"{parent_title} · {spec_text}" if spec_text else parent_title
            desc = spec_text
        else:
            title = spec_text
            desc = ""
        if not title:
            continue
        cells = row["cells"]
        size_bytes = 0
        for c in cells:
            if re.search(r"\d+(?:\.\d+)?\s*(?:[KMGT]i?B)", c, re.I):
                size_bytes = _parse_size_bytes(c)
                break
        nums = [_to_int(c) for c in cells if re.fullmatch(r"[\d,]+", c)]
        # Gazelle 表格尾部标准顺序：[snatches, seeders, leechers]
        grabs = nums[-3] if len(nums) >= 3 else 0
        seeders = nums[-2] if len(nums) >= 2 else (nums[-1] if nums else 0)
        peers = nums[-1] if len(nums) >= 2 else 0
        row_text = (" ".join(cells) + " " + spec_text + " " + row_cls).lower()
        dl_factor = 0.0 if any(k in row_text for k in ("freeleech", "100%", "neutral")) else (
            0.5 if "-50%" in row_text or "50%" in row_text else (0.75 if "-25%" in row_text else 1.0)
        )
        imdb_m = re.search(r"tt\d{6,9}", " ".join(l["href"] for l in links), re.I)
        imdb_id = imdb_m.group(0).lower() if imdb_m else group_imdb.get(gid, "")
        out.append(ParsedTorrent(
            title=title,
            description=desc,
            enclosure=urljoin(base, dl_link),
            page_url=urljoin(base, detail_obj["href"]),
            size=size_bytes,
            seeders=seeders,
            peers=peers,
            grabs=grabs,
            imdb_id=imdb_id,
            category=_infer_category(f"{parent_title} {spec_text}"),
            labels=_extract_common_labels(f"{parent_title} {spec_text}"),
            downloadvolumefactor=dl_factor,
            uploadvolumefactor=1.0,
        ))
    return out


def _parse_bluebird_html(body: str, domain: str) -> list[ParsedTorrent]:
    """解析 BlueBird 新版 div/ARIA 列表页（<div class='tt-r' role='row'>），兼容 windows-1251 俄文页。"""
    base = domain.rstrip("/") + "/"
    # 按 <div class="tt-r..." role="row"> 切分，避免嵌套 div 错位
    parts = re.split(r'(?=<div\b[^>]*class="[^"]*\btt-r\b[^"]*"[^>]*>)', body or "", flags=re.I)
    out: list[ParsedTorrent] = []
    seen: set[str] = set()
    for block in parts[1:]:
        ttl_m = re.search(
            r'<a\b[^>]*href="([^"]*details\.php\?id=(\d+)[^"]*)"[^>]*class="[^"]*\bttl\b[^"]*"[^>]*>(.*?)</a>',
            block, re.S | re.I,
        )
        if not ttl_m:
            ttl_m = re.search(
                r'<a\b[^>]*class="[^"]*\bttl\b[^"]*"[^>]*href="([^"]*details\.php\?id=(\d+)[^"]*)"[^>]*>(.*?)</a>',
                block, re.S | re.I,
            )
        if not ttl_m:
            continue
        detail_href, tid, raw_title = ttl_m.group(1), ttl_m.group(2), ttl_m.group(3)
        if tid in seen:
            continue
        seen.add(tid)
        # 优先使用可见文本，去掉内部 HTML 标签与多余空白
        import html as html_lib
        title = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_title)).split())
        if not title:
            continue
        dl_m = re.search(r'href="([^"]*download\.php\?id=\d+[^"]*)"', block, re.I)
        dl_href = dl_m.group(1) if dl_m else f"download.php?id={tid}"
        sz_m = re.search(r'class="num sz"[^>]*>.*?<span>(.*?)</span>', block, re.S | re.I)
        size_bytes = _parse_size_bytes(html_lib.unescape(sz_m.group(1)).replace("\xa0", " ")) if sz_m else 0
        sd_m = re.search(r'class="num sd[^"]*"[^>]*>.*?(?:<a[^>]*>)?(\d+)', block, re.S | re.I)
        seeders = _to_int(sd_m.group(1)) if sd_m else 0
        sn_m = re.search(r'snatched=1[^>]*>(\d+)</a>', block, re.I)
        grabs = _to_int(sn_m.group(1)) if sn_m else 0
        lc_m = re.search(r'toleechers=1[^>]*>(\d+)</a>', block, re.I)
        peers = _to_int(lc_m.group(1)) if lc_m else 0
        if not lc_m:
            after_sd = block[sd_m.end():] if sd_m else ""
            next_num = re.search(r'class="num opt[^"]*"[^>]*>.*?(?:<a[^>]*>|<span[^>]*>)?(\d+)', after_sd, re.S | re.I)
            if next_num:
                peers = _to_int(next_num.group(1))
        fl_factor = 0.0 if re.search(r'class="fl gold"', block, re.I) else (
            0.5 if re.search(r'class="fl silver"', block, re.I) else 1.0
        )
        cat_m = re.search(r'class="ct"[^>]*aria-label="([^"]+)"', block, re.I)
        cat_text = cat_m.group(1) if cat_m else ""
        category = "电视剧" if re.search(r"сериал|сезон|series|season\s*\d+|tv\b|第\s*\d+\s*季|全\s*\d+\s*集", cat_text + " " + title, re.I) else "电影"
        out.append(ParsedTorrent(
            title=title,
            description="",
            enclosure=urljoin(base, html_lib.unescape(dl_href)),
            page_url=urljoin(base, html_lib.unescape(detail_href)),
            size=size_bytes,
            seeders=seeders,
            peers=peers,
            grabs=grabs,
            category=category,
            labels=_extract_common_labels(title),
            downloadvolumefactor=fl_factor,
            uploadvolumefactor=1.0,
        ))
    return out


def _parse_html_table(body: str, spec: SiteSpec, domain: str) -> list[ParsedTorrent]:
    if spec.protocol == "hdf_html":
        gazelle_rows = _parse_gazelle_html_table(body, spec, domain)
        if gazelle_rows:
            return gazelle_rows
    if spec.protocol == "bluebird_html":
        bb_rows = _parse_bluebird_html(body, domain)
        if bb_rows:
            return bb_rows
    parser = _RowExtractor()
    parser.feed(body or "")
    parser.close()
    out: list[ParsedTorrent] = []
    seen_urls: set[str] = set()
    base = domain.rstrip("/") + "/"
    for row in parser.rows:
        links = row["links"]
        dl_link = next((
            l["href"] for l in links
            if re.search(r"download\.php|action=download|/download/", l["href"], re.I)
        ), "")
        detail_link_obj = next((
            l for l in links
            if re.search(r"details\.php|torrents\.php\?id=|/t/\d+|torrent-details|torrent_details", l["href"], re.I)
            and "action=download" not in l["href"].lower()
            and "download.php" not in l["href"].lower()
            and (l["text"] or l["title"])
        ), None)
        if not dl_link or not detail_link_obj:
            continue
        title = (detail_link_obj["text"] or detail_link_obj["title"]).strip()
        if not title or len(title) < 2:
            continue
        abs_dl = urljoin(base, dl_link)
        if abs_dl in seen_urls:
            continue
        seen_urls.add(abs_dl)
        cells = row["cells"]
        size_bytes = 0
        for c in cells:
            if re.search(r"\d+(?:\.\d+)?\s*(?:[KMGT]i?B)", c, re.I):
                size_bytes = _parse_size_bytes(c)
                break
        nums = [_to_int(c) for c in cells if re.fullmatch(r"[\d,]+", c)]
        seeders = nums[-2] if len(nums) >= 2 else (nums[-1] if nums else 0)
        peers = nums[-1] if len(nums) >= 2 else 0
        grabs = nums[-3] if len(nums) >= 3 else 0
        row_text = " ".join(cells).lower() + " " + row["class"].lower()
        dl_factor = 0.0 if any(k in row_text for k in ("freeleech", "free", "0%")) else (0.5 if "50%" in row_text else 1.0)
        imdb_m = re.search(r"tt\d{6,9}", " ".join(l["href"] for l in links), re.I)
        out.append(ParsedTorrent(
            title=title,
            description="",
            enclosure=abs_dl,
            page_url=urljoin(base, detail_link_obj["href"]),
            size=size_bytes,
            seeders=seeders,
            peers=peers,
            grabs=grabs,
            imdb_id=imdb_m.group(0).lower() if imdb_m else "",
            category=_infer_category(title),
            labels=_extract_common_labels(title),
            downloadvolumefactor=dl_factor,
            uploadvolumefactor=1.0,
        ))
    return out


# ---------------------------------------------------------------------------
# 4. 统一解析入口
# ---------------------------------------------------------------------------

def parse_response(spec: SiteSpec, cred: SiteCredential, domain: str, body: str) -> list[ParsedTorrent]:
    """按站点协议解析响应载荷。"""
    proto = spec.protocol
    try:
        if proto == "ptp_api":
            return _parse_ptp(body, domain)
        if proto == "btn_rpc":
            return _parse_btn(body, domain)
        if proto == "hdb_api":
            return _parse_hdb(body, cred, domain)
        if proto == "bhd_api":
            return _parse_bhd(body, domain)
        if proto == "unit3d_api":
            return _parse_unit3d(body, domain)
        if proto == "filelist_api":
            return _parse_filelist(body, domain)
        if proto == "gazelle_json":
            return _parse_gazelle_json(body, spec, domain)
        return _parse_html_table(body, spec, domain)
    except AdapterError:
        raise
    except json.JSONDecodeError as err:
        raise AdapterError(f"{spec.name} 返回了非 JSON 响应（可能为登录页或风控页）", should_cooldown=True) from err
