"""只读榜单票据及远程海报的网络边界。"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import socket
from urllib.parse import urlsplit


def sign(secret: str, batch: str, expires: int) -> str:
    """签名只授予单期榜单读取权，不授予订阅或配置权限。"""
    digest = hmac.new(secret.encode(), f"read:{batch}:{expires}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{expires}.{digest}"


def verify(secret: str, batch: str, token: str, now: float) -> bool:
    """常量时间校验签名及有效期。"""
    try:
        expires, _ = token.split(".", 1)
        return int(expires) >= now and hmac.compare_digest(token, sign(secret, batch, int(expires)))
    except (ValueError, TypeError, AttributeError):
        return False


def public_image_url(url: str, extra_hosts: tuple[str, ...] = ()) -> bool:
    """只允许固定媒体海报服务及宿主配置的 TMDB 图片域名，防止注入任意网络请求。"""
    try:
        parsed = urlsplit(url)
        allowed = {
            "image.tmdb.org", "img1.doubanio.com", "img2.doubanio.com", "img3.doubanio.com",
            "img9.doubanio.com", "lain.bgm.tv", "s4.anilist.co",
            *(h.strip().lower() for h in extra_hosts if h and h.strip()),
        }
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in allowed and not parsed.username and parsed.port in (None, 443)
    except ValueError:
        return False


def resolve_public(url: str, extra_hosts: tuple[str, ...] = (), allow_proxy_dns: bool = False) -> bool:
    """下载前校验海报域名；未启用代理时拒绝解析到本机、私网或保留地址。"""
    if not public_image_url(url, extra_hosts=extra_hosts):
        return False
    if allow_proxy_dns:
        return True
    try:
        addresses = socket.getaddrinfo(urlsplit(url).hostname, 443, type=socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(item[4][0]).is_global for item in addresses)
    except (OSError, ValueError):
        return False
