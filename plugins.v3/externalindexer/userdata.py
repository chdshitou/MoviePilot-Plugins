"""15 个外站的用户统计请求构造与响应解析（官方 API 优先，无 API 站点可选 Cookie，纯离线可测）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import html as html_lib
import json
import re
from typing import Any

from .adapters import AdapterError, RequestSpec, _parse_size_bytes, _to_int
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
    text = str(val or "").replace(",", "").strip()
    if not text or text.lower() in ("inf", "∞", "n/a", "---", "-"):
        return default
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    try:
        return float(m.group(0)) if m else default
    except ValueError:
        return default


def _stamp_now(data: ParsedUserData, fallback_uid: str = "") -> ParsedUserData:
    now = datetime.now()
    if not data.updated_day:
        data.updated_day = now.strftime("%Y-%m-%d")
    if not data.updated_time:
        data.updated_time = now.strftime("%H:%M:%S")
    if data.ratio == 0.0 and data.upload > 0 and data.download > 0:
        data.ratio = round(data.upload / data.download, 2)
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
            headers["Authorization"] = cred.api_key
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

    # 无官方用户统计 API 的站点（PTP/HDB/BHD/FL 及 Tier 3 HTML 站）：仅在填写统计 Cookie 时按需请求 1 次首页
    if not cred.cookie:
        raise AdapterError(f"{spec.short} 未配置统计 Cookie，已跳过用户数据刷新", should_cooldown=False)

    if spec.key == "ipt":
        url = f"{domain}/t"
    elif spec.key == "bhd":
        url = f"{domain}/"
    else:
        url = f"{domain}/index.php"
    return RequestSpec(method="GET", url=url, cookies=cred.cookie)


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
        join_at=str(res.get("JoinDate") or ""),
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
        user_level=str(stats.get("class") or ""),
        upload=_parse_size_bytes(stats.get("uploaded")),
        download=_parse_size_bytes(stats.get("downloaded")),
        ratio=_to_float(stats.get("ratio")),
        bonus=_to_float(stats.get("bonusPoints") or stats.get("bp") or stats.get("bonus")),
        seeding=_to_int(stats.get("seeding") or resp.get("seeding")),
        leeching=_to_int(stats.get("leeching") or resp.get("leeching")),
        message_unread=_to_int(notifs.get("messages")),
    ), fallback_uid=spec.key)


def _parse_html_userdata(body: str, spec: SiteSpec) -> ParsedUserData:
    """从首页顶部状态栏 HTML 提取用户名、上传/下载、分享率、魔力与做种数（支持英/法/俄三语）。"""
    raw = body or ""
    # 先提取用户链接中的 username 与 userid（支持 user.php / userdetails.php / users/<name> / u/<id>）
    username = ""
    userid = ""
    profile_patterns = (
        r'<a\b[^>]*href="[^"]*(?:user|userdetails)\.php\?[^"]*id=(\d+)[^"]*"[^>]*>(.*?)</a>',
        r'<a\b[^>]*href="[^"]*/users/([^/"?#]+)[^"]*"[^>]*>(.*?)</a>',
        r'<a\b[^>]*href="[^"]*/u/(\d+)[^"]*"[^>]*>(.*?)</a>',
    )
    for pat in profile_patterns:
        for m in re.finditer(pat, raw, re.S | re.I):
            cand_id = html_lib.unescape(m.group(1)).strip()
            cand_name = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split())
            if cand_name and len(cand_name) <= 40 and cand_name.lower() not in ("profile", "my profile", "account", "logout"):
                username = cand_name
                userid = cand_id if cand_id.isdigit() else ""
                break
        if username:
            break

    # 清理脚本与标签得到纯文本用于指标匹配
    cleaned = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S | re.I)
    text = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", cleaned)).split())

    size_pat = r"(\d+(?:[.,]\d+)?\s*(?:[KMGTPE]?i?B))"
    up_m = re.search(
        r"(?:uploaded|upload|up|ul|envoy[eé]|раздал|отдано)\s*[:：]?\s*" + size_pat,
        text, re.I,
    )
    down_m = re.search(
        r"(?:downloaded|download|down|dl|t[eé]l[eé]charg[eé]|скачал)\s*[:：]?\s*" + size_pat,
        text, re.I,
    )
    ratio_m = re.search(
        r"(?:ratio|рейтинг)\s*[:：]?\s*(\d+(?:[.,]\d+)?|∞|inf)",
        text, re.I,
    )
    bonus_m = re.search(
        r"(?:bonus(?:\s*points?)?|points|flcoins|bp|бонус(?:ы|ов)?)\s*[:：]?\s*([\d,]+(?:\.\d+)?)",
        text, re.I,
    )
    seed_m = re.search(
        r"(?:seeding|seeds|active\s*seeding|разда[её]т|сид(?:ирует|ы)?)\s*[:：]?\s*(\d+)",
        text, re.I,
    )
    leech_m = re.search(
        r"(?:leeching|leeches|active\s*leeching|качает)\s*[:：]?\s*(\d+)",
        text, re.I,
    )
    level_m = re.search(
        r"(?:class|rank|group|класс)\s*[:：]\s*([A-Za-z0-9_+ -]{2,28})",
        text, re.I,
    )

    upload = _parse_size_bytes(up_m.group(1).replace(",", ".")) if up_m else 0
    download = _parse_size_bytes(down_m.group(1).replace(",", ".")) if down_m else 0
    ratio = _to_float(ratio_m.group(1).replace(",", ".")) if ratio_m else 0.0
    bonus = _to_float(bonus_m.group(1)) if bonus_m else 0.0
    seeding = _to_int(seed_m.group(1)) if seed_m else 0
    leeching = _to_int(leech_m.group(1)) if leech_m else 0
    user_level = level_m.group(1).strip() if level_m else ""

    if not username and upload == 0 and download == 0:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        page_title = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1))).split())[:60] if title_m else "无标题"
        raise AdapterError(
            f"{spec.short} 未能从页面解析出用户统计（页面标题：{page_title}，请检查 Cookie 是否有效或页面结构）",
            should_cooldown=True,
        )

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
        return _parse_html_userdata(body, spec)
    except AdapterError:
        raise
    except json.JSONDecodeError as err:
        raise AdapterError(f"{spec.short} 用户统计返回非合法 JSON：{err}", should_cooldown=True) from err
