"""15 个外站的用户统计请求构造与响应解析（官方 API 优先，无 API 站点可选 Cookie，纯离线可测）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import html as html_lib
import json
import re
from typing import Any

from .adapters import AdapterError, RequestSpec, _format_pubdate, _parse_number_str, _parse_size_bytes, _to_int
from .config import SiteCredential, SiteSpec


@dataclass
class ParsedUserData:
    """标准化站点用户统计，映射到 MoviePilot V3 SiteUserData。"""
    username: str = ""
    userid: str = ""
    user_level: str = ""
    join_at: str = ""
    upload: int = 0
    download: int = 0
    ratio: float = 0.0
    bonus: float = 0.0
    seeding: int = 0
    leeching: int = 0
    seeding_size: int = 0
    leeching_size: int = 0
    message_unread: int = 0
    updated_day: str = ""
    updated_time: str = ""


def _to_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val or "").replace("\u00a0", " ").strip()
    if not text or text.lower() in ("inf", "∞", "n/a", "---", "-", "null"):
        return default
    m = re.search(r"-?\d[\d\s,.]*", text)
    if not m:
        return default
    raw = m.group(0).strip()
    if raw.startswith("-"):
        return -_parse_number_str(raw[1:])
    return _parse_number_str(raw)


def _stamp_now(data: ParsedUserData, fallback_uid: str = "") -> ParsedUserData:
    now = datetime.now()
    if not data.updated_day:
        data.updated_day = now.strftime("%Y-%m-%d")
    if not data.updated_time:
        data.updated_time = now.strftime("%H:%M:%S")
    # Gazelle 等站在 download=0 时会返回 ratio=-1（代表无限分享率），归一化为 0.0 避免显示 -1 或误报低分享率预警
    if data.ratio < 0:
        data.ratio = 0.0
    if data.upload > 0 and data.download > 0:
        # 当同时存在真实上传与下载字节数时，以 upload/download 计算值为准，避免被网页其他数字误导
        data.ratio = round(data.upload / data.download, 2)
    elif data.upload > 0 and data.ratio > 0 and data.download == 0:
        # 如 HD-F 等法语站若未匹配到下载标签但已拿到准确上传与分享率，反推真实下载量
        data.download = int(data.upload / data.ratio)
    # MoviePilot V3 强依赖 userid 非空才会落库展示（if userdata and userdata.userid）
    if not data.userid:
        data.userid = data.username or fallback_uid
    return data


def build_userdata_request(spec: SiteSpec, cred: SiteCredential, domain: str) -> RequestSpec:
    """按站号安全第一原则构造用户统计请求：有官方 API 绝不传 Cookie，无 API 站点需显式提供统计 Cookie。"""
    proto = spec.protocol

    if proto == "btn_rpc":
        if not cred.api_key:
            raise AdapterError(f"{spec.short} 未配置 API Key，无法读取用户统计", should_cooldown=False)
        return RequestSpec(
            method="POST",
            url="https://api.broadcasthe.net/",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json_body={"jsonrpc": "2.0", "method": "userInfo", "params": [cred.api_key], "id": 1},
        )

    if proto == "unit3d_api":
        if not cred.api_key:
            raise AdapterError(f"{spec.short} 未配置 API Token，无法读取用户统计", should_cooldown=False)
        return RequestSpec(
            method="GET",
            url=f"{domain}/api/user",
            headers={"Authorization": f"Bearer {cred.api_key}", "Accept": "application/json"},
        )

    if proto == "gazelle_json":
        headers = {"Accept": "application/json"}
        cookies = ""
        if cred.api_key:
            # Redacted 等 Gazelle 官方 API 要求裸密钥（不带 Bearer/token 前缀），兼容用户误贴前缀
            raw_key = re.sub(r"^(?:bearer|token)\s+", "", cred.api_key.strip(), flags=re.I)
            headers["Authorization"] = raw_key
        elif cred.cookie and spec.key != "red":
            cookies = cred.cookie
        else:
            raise AdapterError(f"{spec.short} 未配置 API Key，无法读取用户统计", should_cooldown=False)
        return RequestSpec(
            method="GET",
            url=f"{domain}/ajax.php?action=index",
            headers=headers,
            cookies=cookies,
        )

    # 无官方用户统计 API 的站点（PTP/HDB/BHD/FL 及 Tier 3 HTML 站）：仅在填写统计 Cookie 时按需请求 1 次
    if not cred.cookie:
        raise AdapterError(f"{spec.short} 未配置统计 Cookie，已跳过用户数据刷新", should_cooldown=False)

    html_headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if spec.key == "ipt":
        url = f"{domain}/t"
    elif spec.key == "bhd":
        url = f"{domain}/"
    else:
        url = f"{domain}/index.php"
    return RequestSpec(method="GET", url=url, headers=html_headers, cookies=cred.cookie)


def _parse_btn_userdata(body: str) -> ParsedUserData:
    data = json.loads(body)
    if data.get("error"):
        err = data["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        raise AdapterError(f"BTN userInfo 错误：{msg}", should_cooldown=True)
    res = data.get("result") or {}
    if not isinstance(res, dict) or not res:
        raise AdapterError("BTN userInfo 返回为空", should_cooldown=False)
    upload = _parse_size_bytes(res.get("Upload"))
    download = _parse_size_bytes(res.get("Download"))
    return _stamp_now(ParsedUserData(
        username=str(res.get("Username") or ""),
        userid=str(res.get("UserID") or ""),
        user_level=str(res.get("Class") or ""),
        join_at=_format_pubdate(res.get("JoinDate")),
        upload=upload,
        download=download,
        bonus=_to_float(res.get("Bonus")),
        seeding=_to_int(res.get("ActiveSeeding") or res.get("Seeding")),
        leeching=_to_int(res.get("ActiveLeeching") or res.get("Leeching")),
    ), fallback_uid="btn")


def _parse_unit3d_userdata(body: str, spec: SiteSpec) -> ParsedUserData:
    data = json.loads(body)
    if not isinstance(data, dict) or not data.get("username"):
        keys = ", ".join(list(data.keys())[:8]) if isinstance(data, dict) else type(data).__name__
        raise AdapterError(f"UNIT3D /api/user 返回结构异常（顶层键：{keys}）", should_cooldown=False)
    return _stamp_now(ParsedUserData(
        username=str(data.get("username") or ""),
        userid=str(data.get("id") or ""),
        user_level=str(data.get("group") or ""),
        join_at=str(data.get("created_at") or "")[:19],
        upload=_parse_size_bytes(data.get("uploaded")),
        download=_parse_size_bytes(data.get("downloaded")),
        ratio=_to_float(data.get("ratio")),
        bonus=_to_float(data.get("seedbonus") or data.get("bon")),
        seeding=_to_int(data.get("seeding")),
        leeching=_to_int(data.get("leeching")),
    ), fallback_uid=spec.key)


def _parse_gazelle_userdata(body: str, spec: SiteSpec) -> ParsedUserData:
    data = json.loads(body)
    if data.get("status") != "success":
        msg = str(data.get("error") or "Gazelle index API 返回失败")
        raise AdapterError(f"{spec.short} 用户统计错误：{msg}", should_cooldown=True)
    resp = data.get("response") or {}
    stats = resp.get("userstats") or {}
    notifs = resp.get("notifications") or {}
    return _stamp_now(ParsedUserData(
        username=str(resp.get("username") or ""),
        userid=str(resp.get("id") or ""),
        user_level=str(stats.get("class") or stats.get("userclass") or resp.get("class") or resp.get("userclass") or ""),
        join_at=_format_pubdate(stats.get("joinedDate") or resp.get("joinedDate") or ""),
        upload=_parse_size_bytes(stats.get("uploaded")),
        download=_parse_size_bytes(stats.get("downloaded")),
        ratio=_to_float(stats.get("ratio")),
        bonus=_to_float(stats.get("bonusPoints") or stats.get("bp") or stats.get("bonus")),
        seeding=_to_int(stats.get("seeding") or resp.get("seeding")),
        leeching=_to_int(stats.get("leeching") or resp.get("leeching")),
        message_unread=_to_int(notifs.get("messages")),
    ), fallback_uid=spec.key)


def _parse_bluebird_userdata(body: str) -> ParsedUserData:
    """专解析 BlueBird 新版 <div id='pr-me'> 个人面板（避免误取在线用户列表里的其他用户名）。"""
    raw = body or ""
    idx = raw.find('id="pr-me"')
    panel = raw[idx:idx + 5000] if idx != -1 else raw
    user_m = re.search(r'userdetails\.php\?id=(\d+)[^>]*>(.*?)</a>', panel, re.S | re.I)
    username = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", user_m.group(2))).split()) if user_m else ""
    userid = user_m.group(1) if user_m else ""
    cls_m = re.search(r'class="me-pill"[^>]*>.*?<span>([^<]+)</span>', panel, re.S | re.I)
    user_level = html_lib.unescape(cls_m.group(1)).strip() if cls_m else ""
    up_m = re.search(r'<span>\s*Отдано\s*</span>\s*<b>(.*?)</b>', panel, re.S | re.I)
    dn_m = re.search(r'<span>\s*Скачано\s*</span>\s*<b>(.*?)</b>', panel, re.S | re.I)
    bonus_m = re.search(r'mybonus\.php[^>]*>\s*<b[^>]*>(.*?)</b>', panel, re.S | re.I)
    seed_m = re.search(r'#seeding[^>]*>\s*<b[^>]*>(.*?)</b>', panel, re.S | re.I)
    leech_m = re.search(r'#leeching[^>]*>\s*<b[^>]*>(.*?)</b>', panel, re.S | re.I)
    rt_m = re.search(r'class="hd-rt[^"]*"[^>]*>.*?<b>(.*?)</b>', raw, re.S | re.I)

    def _strip(m):
        return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split()) if m else ""

    upload = _parse_size_bytes(_strip(up_m))
    download = _parse_size_bytes(_strip(dn_m))
    bonus = _to_float(_strip(bonus_m))
    seeding = _to_int(_strip(seed_m))
    leeching = _to_int(_strip(leech_m))
    ratio = _to_float(_strip(rt_m))

    if not username and upload == 0 and download == 0:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        page_title = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1))).split())[:60] if title_m else "无标题"
        raise AdapterError(f"BlueBird 未能解析个人面板（页面标题：{page_title}）", should_cooldown=False)

    return _stamp_now(ParsedUserData(
        username=username,
        userid=userid,
        user_level=user_level,
        upload=upload,
        download=download,
        ratio=ratio,
        bonus=bonus,
        seeding=seeding,
        leeching=leeching,
    ), fallback_uid="bluebird")


def _clean_user_level(raw: str) -> str:
    """截断用户等级后可能粘连的导航词或下一字段标签（如 Paranoia Level / Logout / Site）。"""
    text = " ".join(str(raw or "").split()).strip(" :：|-")
    if not text:
        return ""
    stop_re = re.compile(
        r"\b(?:paranoia(?:\s+level)?|logout|log\s*out|site\b|freeleech|ratio|bonus|uploaded|downloaded|joined|seeding|leeching|invit\w*|messages?)\b",
        re.I,
    )
    m = stop_re.search(text)
    if m:
        text = text[:m.start()].strip(" :：|-")
    return text[:28].strip()


def parse_ptp_profile_supplement(data: ParsedUserData, body: str) -> ParsedUserData:
    """补充解析 PTP user.php?id=... 页面中的等级、积分、做种数与做种体积。"""
    raw = body or ""
    cleaned = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S | re.I)
    # 保留标签边界作为分隔符，避免 <li>Class: Power User</li><li>Paranoia Level: ...</li> 粘连
    delimited = " ".join(html_lib.unescape(re.sub(r"</?(?:li|tr|td|div|p|br|span|a)\b[^>]*>", " | ", cleaned, flags=re.I)).split())
    text = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", cleaned)).split())
    size_pat = r"(\d[\d\s,.]*\s*(?:[KMGTPE]?i?B))"
    if not data.user_level:
        m = re.search(r"Class\s*:\s*(?:\|\s*)*([^|]{2,40})", delimited, re.I)
        if m:
            data.user_level = _clean_user_level(m.group(1))
    if not data.join_at:
        jm = re.search(r"Joined\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{2}:[0-9]{2}:[0-9]{2})?)", text, re.I)
        if jm:
            data.join_at = jm.group(1).strip()
    if data.bonus == 0.0:
        m = re.search(r"(?:Bonus\s*Points|Points)\s*:\s*([\d,.\s]+)", text, re.I)
        if m:
            data.bonus = _to_float(m.group(1))
    if data.seeding == 0:
        m = re.search(r"Seeding\s*:\s*([\d,]+)", text, re.I)
        if m:
            data.seeding = _to_int(m.group(1))
    if data.seeding_size == 0:
        m = re.search(r"Seeding\s*Size\s*:\s*" + size_pat, text, re.I)
        if m:
            data.seeding_size = _parse_size_bytes(m.group(1))
    return data


def parse_hdb_profile_supplement(data: ParsedUserData, body: str) -> ParsedUserData:
    """补充解析 HDBits userdetails.php?id=... 页面中的等级（Class）、加入时间（JOIN date）与做种体积。"""
    raw = body or ""
    for m in re.finditer(r"rowhead[^>]*>(.*?)</td>\s*<td[^>]*>(.*?)</td>", raw, re.S | re.I):
        key = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split()).lower()
        val = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split()).strip()
        if not val:
            continue
        if key == "class" and not data.user_level:
            data.user_level = _clean_user_level(val)
        elif "join" in key and "date" in key and not data.join_at:
            dm = re.search(r"\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}:\d{2})?", val)
            if dm:
                data.join_at = dm.group(0)
        elif "seeding size" in key and data.seeding_size == 0:
            sz = _parse_size_bytes(val)
            if sz > 0:
                data.seeding_size = sz
    return data


def parse_ipt_profile_supplement(data: ParsedUserData, body: str) -> ParsedUserData:
    """补充解析 IPTorrents /u/<uid> 个人页中的用户等级（Class）与加入时间（Join date）。"""
    raw = body or ""
    cleaned = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S | re.I)
    for m in re.finditer(r"<t[hd][^>]*>(.*?)</t[hd]>\s*<td[^>]*>(.*?)</td>", cleaned, re.S | re.I):
        key = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split()).strip(" :：").lower()
        val = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split()).strip()
        if not val:
            continue
        if key in ("class", "user class", "rank") and not data.user_level:
            data.user_level = _clean_user_level(val)
        elif key in ("join date", "joined", "member since") and not data.join_at:
            dm = re.search(r"\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}:\d{2})?", val)
            data.join_at = dm.group(0) if dm else val[:24]
    if not data.user_level:
        delimited = " ".join(html_lib.unescape(re.sub(r"</?(?:li|tr|td|div|p|br|span|a)\b[^>]*>", " | ", cleaned, flags=re.I)).split())
        cm = re.search(r"Class\s*:\s*(?:\|\s*)*([^|]{2,32})", delimited, re.I)
        if cm:
            data.user_level = _clean_user_level(cm.group(1))
    return data


def _parse_hdspace_userdata(body: str) -> ParsedUserData:
    """专解析 HD-Space（XBTIT）状态栏：先去脚本与标签再提取 Rank/UP/DL/Ratio/Bonus/uid，兼容任意嵌套标签。"""
    raw = body or ""
    cleaned = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S | re.I)
    delimited = " ".join(html_lib.unescape(re.sub(r"</?(?:li|tr|td|div|p|br|span|a|font|b)\b[^>]*>", " | ", cleaned, flags=re.I)).split())
    text = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", cleaned)).split())

    user_m = re.search(r"Welcome\s+back\s*(?:\|\s*)*([A-Za-z0-9_.-]{2,32})", delimited, re.I)
    username = user_m.group(1).strip() if user_m else ""
    uid_m = re.search(r"usercp(?:&amp;|&)uid=(\d+)", raw, re.I)
    userid = uid_m.group(1) if uid_m else ""
    rank_m = re.search(r"Rank\s*:\s*(?:\|\s*)*([^|]{2,28})", delimited, re.I)
    user_level = _clean_user_level(rank_m.group(1)) if rank_m else ""
    size_pat = r"(\d[\d\s,.]*\s*[KMGTPE]?i?B)"
    up_m = re.search(r"\bUP\s*:\s*" + size_pat, text, re.I)
    dn_m = re.search(r"\bDL\s*:\s*" + size_pat, text, re.I)
    rt_m = re.search(r"\bRatio\s*:\s*(---|\d[\d.,]*|∞|inf)", text, re.I)
    bn_m = re.search(r"\bBonus\s*:\s*([\d,.\s]+)", text, re.I)
    upload = _parse_size_bytes(up_m.group(1)) if up_m else 0
    download = _parse_size_bytes(dn_m.group(1)) if dn_m else 0
    ratio = _to_float(rt_m.group(1)) if rt_m else 0.0
    bonus = _to_float(bn_m.group(1)) if bn_m else 0.0
    if not username and upload == 0 and download == 0:
        return _parse_html_userdata(raw, SiteSpec("hdspace", "HD-Space", "HD-Space", "", "tier3_html", "xbtit_html", ("cookie",), None))  # type: ignore[arg-type]
    return _stamp_now(ParsedUserData(
        username=username,
        userid=userid,
        user_level=user_level,
        upload=upload,
        download=download,
        ratio=ratio,
        bonus=bonus,
    ), fallback_uid="hdspace")


def _parse_hdt_userdata(body: str) -> ParsedUserData:
    """专解析 HD-Torrents（navus 顶栏）：Welcome back / Rank / Ratio / ↑↓ / Seeding / Bonus Points。"""
    raw = body or ""
    user_m = re.search(r"Welcome\s+back,\s*(?:<[^>]+>)*\s*([A-Za-z0-9_.-]{2,32})", raw, re.I)
    username = html_lib.unescape(user_m.group(1)).strip() if user_m else ""
    uid_m = re.search(r"usercp\.php\?[^\"'\s>]*uid=(\d+)", raw, re.I)
    userid = uid_m.group(1) if uid_m else ""
    rank_m = re.search(r"Rank\s*:\s*([^<\r\n|]{2,28})", raw, re.I)
    user_level = _clean_user_level(html_lib.unescape(rank_m.group(1))) if rank_m else ""
    rt_m = re.search(r"Ratio\s*:\s*(---|\d[\d.,]*|∞|inf)", raw, re.I)
    size_pat = r"(\d[\d\s,.]*\s*[KMGTPE]?i?B)"
    up_m = re.search(r"(?:&#8593;?|↑)(?:&nbsp;|\s)*" + size_pat, raw, re.I)
    dn_m = re.search(r"(?:&#8595;?|↓)(?:&nbsp;|\s)*" + size_pat, raw, re.I)
    seed_m = re.search(r"Seeding\s*<a[^>]*>(?:<[^>]+>)*\s*(\d+)", raw, re.S | re.I)
    leech_m = re.search(r"Leeching\s*<a[^>]*>(?:<[^>]+>)*\s*(\d+)", raw, re.S | re.I)
    bn_m = re.search(r"Bonus\s*Points\s*:\s*(?:<a[^>]*>)?\s*([\d,.\s]+)", raw, re.S | re.I)
    upload = _parse_size_bytes(up_m.group(1)) if up_m else 0
    download = _parse_size_bytes(dn_m.group(1)) if dn_m else 0
    ratio = _to_float(rt_m.group(1)) if rt_m else 0.0
    bonus = _to_float(bn_m.group(1)) if bn_m else 0.0
    seeding = _to_int(seed_m.group(1)) if seed_m else 0
    leeching = _to_int(leech_m.group(1)) if leech_m else 0
    if not username and upload == 0 and download == 0:
        return _parse_html_userdata(raw, SiteSpec("hdt", "HD-Torrents", "HD-T", "", "tier3_html", "xbtit_html", ("cookie",), None))  # type: ignore[arg-type]
    return _stamp_now(ParsedUserData(
        username=username,
        userid=userid,
        user_level=user_level,
        upload=upload,
        download=download,
        ratio=ratio,
        bonus=bonus,
        seeding=seeding,
        leeching=leeching,
    ), fallback_uid="hdt")


def _extract_header_scope(raw: str) -> str:
    """先去掉 <head>/<script>/<style>/<svg> 再截取 <body> 顶部状态栏，避免大段内联 CSS/JS 吃掉截断配额。"""
    text = raw or ""
    body_m = re.search(r"<body\b[^>]*>", text, re.I)
    if body_m:
        text = text[body_m.start():]
    text = re.sub(r"<(?:script|style|svg)\b[^>]*>.*?</(?:script|style|svg)>", " ", text, flags=re.S | re.I)
    # Gazelle 标准顶栏（HD-F / PTP / ANT）优先精准命中 id="userinfo" 区域
    ui_idx = text.lower().find('id="userinfo"')
    if ui_idx != -1:
        return text[max(0, ui_idx - 200):ui_idx + 8000]
    for marker in ('id="torrent_table"', 'class="torrent_table', 'id="torrents"', 'class="mainblock"'):
        idx = text.lower().find(marker)
        if 300 < idx < 60000:
            return text[:idx]
    return text[:30000]


def _parse_html_userdata(body: str, spec: SiteSpec) -> ParsedUserData:
    """从首页顶部状态栏 HTML 提取用户名、上传/下载、分享率、魔力与做种数（支持英/法/俄三语及图标状态栏）。"""
    raw = body or ""
    scope = _extract_header_scope(raw)

    # 1. 提取用户名与 userid
    username = ""
    userid = ""
    profile_patterns = (
        r'<a\b[^>]*href="[^"]*(?:user|userdetails)\.php\?[^"]*id=(\d+)[^"]*"[^>]*>(.*?)</a>',
        r'<a\b[^>]*href="[^"]*usercp\.php[^"]*"[^>]*>(.*?)</a>',
        r'<a\b[^>]*href="[^"]*/users/([^/"?#]+)[^"]*"[^>]*>(.*?)</a>',
        r'<a\b[^>]*href="[^"]*/u/(\d+)[^"]*"[^>]*>(.*?)</a>',
    )
    for pat in profile_patterns:
        for m in re.finditer(pat, scope, re.S | re.I):
            if m.lastindex == 1:
                cand_id = ""
                raw_inner = m.group(1)
            else:
                cand_id = html_lib.unescape(m.group(1)).strip()
                raw_inner = m.group(2)
            # 先剥离 IPT 等站点的 <div class="tTip ...">Profile</div> 提示元素
            raw_inner = re.sub(r'<div\b[^>]*class="[^"]*\btTip\b[^"]*"[^>]*>.*?</div>', " ", raw_inner, flags=re.S | re.I)
            cand_name = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_inner)).split())
            cand_name = re.sub(r"^(?:profile|my\s+profile)\s*[:：-]?\s*", "", cand_name, flags=re.I).strip()
            if cand_name and len(cand_name) <= 40 and cand_name.lower() not in (
                "profile", "my profile", "account", "logout", "user cp", "usercp", "settings", "edit"
            ):
                username = cand_name
                userid = cand_id if cand_id.isdigit() else ""
                break
        if username:
            break
    if not username:
        wm = re.search(r"Welcome(?:\s+back)?,?\s*<[^>]+>([^<]{2,32})<", scope, re.I)
        if wm:
            username = html_lib.unescape(wm.group(1)).strip()

    # 2. 清理脚本与样式，保留图标的语义提示（箭头与 title），便于 BHD / HD-T / PTP 匹配
    cleaned = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", scope, flags=re.S | re.I)
    # 将常见上传/下载/积分图标 class 转成显式语义标签（不使用 fa-star 避免误撞评分/收藏星标）
    enriched = re.sub(r'<i\b[^>]*class="[^"]*(?:arrow-up|fa-upload|upload)[^"]*"[^>]*>\s*</i>', " Uploaded: ", cleaned, flags=re.I)
    enriched = re.sub(r'<i\b[^>]*class="[^"]*(?:arrow-down|fa-download|download)[^"]*"[^>]*>\s*</i>', " Downloaded: ", enriched, flags=re.I)
    enriched = re.sub(r'<i\b[^>]*class="[^"]*(?:fa-coins|fa-gem)[^"]*"[^>]*>\s*</i>', " Bonus: ", enriched, flags=re.I)
    enriched = re.sub(r'<img\b[^>]*(?:title|alt)="([^"]*)"[^>]*>', r' \1: ', enriched, flags=re.I)
    text = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", enriched)).split())

    size_pat = r"(\d[\d\s,.]*\s*(?:Pi?B|Ti?B|Gi?B|Mi?B|Ki?B|B|Pio|Tio|Gio|Mio|Kio|Po|To|Go|Mo|Ko|o|ПиБ|ТиБ|ГиБ|МиБ|КиБ|ПБ|ТБ|ГБ|МБ|КБ|Б)\b)"
    up_m = re.search(
        r"(?:uploaded|upload|\bup\b|\bul\b|↑|envoy[eé]|раздал|отдано)\s*[:：]?\s*" + size_pat,
        text, re.I,
    )
    down_m = re.search(
        r"(?:downloaded|download|\bdown\b|\bdl\b|↓|t[eé]l[eé]charg[eé]|t[eé]l[eé]chargement|re[cç]us?|pris|скачал|скачано)\s*[:：]?\s*" + size_pat,
        text, re.I,
    )
    ratio_m = re.search(
        r"(?:(?<!required\s)ratio|рейтинг)\s*[:：]?\s*(\d{1,3}(?:[\s.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)?|∞|inf)",
        text, re.I,
    )
    bonus_m = re.search(
        r"(?:bonus(?:\s*points?)?|points|flcoins|\bbp\b|бонус(?:ы|ов)?)\s*[:：]?\s*([\d,]+(?:\.\d+)?)",
        text, re.I,
    )
    # 专门提取 bonus.php / mybonus.php / /bonus / /bon 链接内的积分数字（兼容 PTP / HD-F / HD-T / BHD）
    bonus_link_m = re.search(
        r'<a\b[^>]*href="[^"]*(?:(?:my)?bonus\.php|/bonus\b|/bon\b)[^"]*"[^>]*>(.*?)</a>',
        cleaned, re.S | re.I,
    )
    bonus_link_val = _to_float(html_lib.unescape(re.sub(r"<[^>]+>", " ", bonus_link_m.group(1)))) if bonus_link_m else 0.0

    # 只匹配明确的用户做种标签，避免误撞列表表头的 "Seeds"
    seed_m = re.search(
        r"(?:active\s*seeding|seeding\s*torrents|seeding|разда[её]т)\s*[:：]?\s*(\d+)",
        text, re.I,
    )
    leech_m = re.search(
        r"(?:active\s*leeching|leeching\s*torrents|leeching|качает)\s*[:：]?\s*(\d+)",
        text, re.I,
    )
    delimited = " ".join(html_lib.unescape(re.sub(r"</?(?:li|tr|td|div|p|br|span|a)\b[^>]*>", " | ", cleaned, flags=re.I)).split())
    level_m = re.search(
        r"(?:class|rank|group|класс)\s*[:：]\s*(?:\|\s*)*([^|]{2,40})",
        delimited, re.I,
    )

    upload = _parse_size_bytes(up_m.group(1)) if up_m else 0
    download = _parse_size_bytes(down_m.group(1)) if down_m else 0
    ratio = _to_float(ratio_m.group(1)) if ratio_m else 0.0
    # 优先使用指向 bonus/mybonus/bon 页面的精确积分链接，避免正文中其他 Points/Bonus 干扰 BHD
    bonus = bonus_link_val if bonus_link_val > 0.0 else (_to_float(bonus_m.group(1)) if bonus_m else 0.0)
    seeding = _to_int(seed_m.group(1)) if seed_m else 0
    leeching = _to_int(leech_m.group(1)) if leech_m else 0
    user_level = _clean_user_level(level_m.group(1)) if level_m else ""
    if not user_level:
        # 兼容 BHD / UNIT3D 等站点的 badge-user / user-group / title="User Class" 标签
        badge_m = re.search(
            r'<(?:span|a|div)\b[^>]*(?:class="[^"]*(?:badge-user|user-group|user-class|rank-badge)[^"]*"|title="(?:User\s*Class|User\s*Group|Rank)")[^>]*>(.*?)</(?:span|a|div)>',
            cleaned, re.S | re.I,
        )
        if badge_m:
            user_level = _clean_user_level(html_lib.unescape(re.sub(r"<[^>]+>", " ", badge_m.group(1))))
    join_m = re.search(
        r"(?:join(?:ed)?\s*date|joined|member\s+since|inscrit|регистрация)\s*[:：]?\s*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}:\d{2})?)",
        text, re.I,
    )
    join_at = join_m.group(1).strip() if join_m else ""

    if not username and upload == 0 and download == 0:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        page_title = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1))).split())[:60] if title_m else "无标题"
        is_login = any(k in page_title.lower() for k in ("login", "sign in", "log in", "connexion"))
        raise AdapterError(
            f"{spec.short} 未能从页面解析出用户统计（页面标题：{page_title}，请检查 Cookie 是否有效或页面结构）",
            should_cooldown=is_login,
        )

    return _stamp_now(ParsedUserData(
        username=username,
        userid=userid,
        user_level=user_level,
        join_at=join_at,
        upload=upload,
        download=download,
        ratio=ratio,
        bonus=bonus,
        seeding=seeding,
        leeching=leeching,
    ), fallback_uid=spec.key)


def parse_userdata_response(spec: SiteSpec, body: str) -> ParsedUserData:
    """按站点协议解析用户统计响应。"""
    try:
        if spec.protocol == "btn_rpc":
            return _parse_btn_userdata(body)
        if spec.protocol == "unit3d_api":
            return _parse_unit3d_userdata(body, spec)
        if spec.protocol == "gazelle_json":
            return _parse_gazelle_userdata(body, spec)
        if spec.key == "hdf" and (body or "").lstrip().startswith("{"):
            return _parse_gazelle_userdata(body, spec)
        if spec.key == "bluebird":
            return _parse_bluebird_userdata(body)
        if spec.key == "hdspace":
            return _parse_hdspace_userdata(body)
        if spec.key == "hdt":
            return _parse_hdt_userdata(body)
        return _parse_html_userdata(body, spec)
    except AdapterError:
        raise
    except json.JSONDecodeError as err:
        raise AdapterError(f"{spec.short} 用户统计返回非合法 JSON：{err}", should_cooldown=False) from err
