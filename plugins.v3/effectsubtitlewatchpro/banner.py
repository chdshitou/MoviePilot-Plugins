"""2.35:1 暗黑影院风多海报横幅生成器（用于多条新作品自动切换拼图汇总，避免微信刷屏）。"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageDraw, ImageFont

CJK_FONT_URLS = (
    "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
    "https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
)
CJK_KEYWORDS = (
    "noto", "cjk", "wqy", "wenquanyi", "sourcehan", "droidsansfallback",
    "pingfang", "heiti", "simhei", "simsun", "msyh", "hans", "sc", "zh",
)
FALLBACK_PALETTES = (
    ((18, 34, 52), (46, 86, 118)),
    ((46, 20, 74), (156, 52, 98)),
    ((22, 46, 58), (58, 128, 112)),
    ((48, 32, 24), (138, 84, 52)),
    ((32, 34, 68), (112, 72, 132)),
)

_CACHED_FONT: Optional[str] = None


def _discover_cjk_font(cache_dir: Optional[Path] = None, downloader: Optional[Callable[[str], Optional[bytes]]] = None) -> str:
    global _CACHED_FONT
    if _CACHED_FONT and os.path.isfile(_CACHED_FONT):
        return _CACHED_FONT
    candidates = [
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
    ]
    if cache_dir:
        candidates.insert(0, str(cache_dir / "NotoSansSC-Regular.otf"))
    for path in candidates:
        if os.path.isfile(path):
            _CACHED_FONT = path
            return path
    try:
        out = subprocess.check_output(["fc-list", ":lang=zh", "-f", "%{file}\n"], timeout=3, stderr=subprocess.DEVNULL)
        for line in out.decode("utf-8", errors="ignore").splitlines():
            p = line.strip()
            if p and os.path.isfile(p):
                _CACHED_FONT = p
                return p
    except Exception:
        pass
    for root in ("/usr/share/fonts", "/usr/local/share/fonts", "/config/fonts"):
        if not os.path.isdir(root):
            continue
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                low = name.lower()
                if low.endswith((".ttf", ".ttc", ".otf")) and any(k in low for k in CJK_KEYWORDS):
                    p = os.path.join(dirpath, name)
                    _CACHED_FONT = p
                    return p
    if cache_dir and downloader:
        target = cache_dir / "NotoSansSC-Regular.otf"
        for url in CJK_FONT_URLS:
            data = downloader(url)
            if data and len(data) > 50_000:
                try:
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    _CACHED_FONT = str(target)
                    return _CACHED_FONT
                except Exception:
                    pass
    return ""


def _font(size: int, font_path: str = ""):
    for path in (font_path, "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if path and os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _truncate(draw: ImageDraw.ImageDraw, text: str, fnt, max_width: int) -> str:
    text = str(text or "").strip()
    if not text or draw.textlength(text, font=fnt) <= max_width:
        return text
    for end in range(len(text), 0, -1):
        cand = text[:end].rstrip() + "…"
        if draw.textlength(cand, font=fnt) <= max_width:
            return cand
    return "…"


def _gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    w, h = size
    strip = Image.new("RGB", (1, h))
    denom = max(1, h - 1)
    strip.putdata([
        (
            int(top[0] + (bottom[0] - top[0]) * (y / denom)),
            int(top[1] + (bottom[1] - top[1]) * (y / denom)),
            int(top[2] + (bottom[2] - top[2]) * (y / denom)),
        )
        for y in range(h)
    ])
    return strip.resize((w, h), Image.Resampling.BILINEAR)


def _round_corners(img: Image.Image, radius: int) -> Image.Image:
    rgba = img.convert("RGBA")
    mask = Image.new("L", rgba.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, rgba.width, rgba.height), radius=radius, fill=255)
    rgba.putalpha(mask)
    return rgba


def render_collage_banner(
    works: list[dict[str, Any]],
    cache_dir: Path,
    downloader: Optional[Callable[[str], Optional[bytes]]] = None,
    banner_title: str = "特效字幕上新",
    badge_text: str = "",
) -> Path:
    """将最多 5 部新作品的海报拼成 1175×500 (2.35:1) 暗黑影院风横幅 JPEG，并返回保存路径。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    font_path = _discover_cjk_font(cache_dir, downloader)
    shown = works[:5]
    W, H = 1175, 500
    canvas = _gradient((W, H), (14, 18, 28), (24, 30, 46)).convert("RGBA")
    draw = ImageDraw.Draw(canvas)

    # 顶栏标题与徽章
    f_title = _font(26, font_path)
    f_badge = _font(16, font_path)
    f_card_title = _font(17, font_path)
    f_card_sub = _font(13, font_path)
    f_pill = _font(13, font_path)

    draw.rounded_rectangle((28, 22, 34, 52), radius=3, fill=(245, 197, 66))
    draw.text((46, 22), _truncate(draw, banner_title, f_title, 760), fill=(244, 247, 252), font=f_title)
    if badge_text:
        bw = int(draw.textlength(badge_text, font=f_badge)) + 26
        draw.rounded_rectangle((W - 28 - bw, 22, W - 28, 52), radius=15, fill=(44, 54, 78))
        draw.text((W - 28 - bw + 13, 27), badge_text, fill=(205, 220, 245), font=f_badge)

    # 海报卡片排布
    count = max(1, len(shown))
    gap = 18
    margin_x = 28
    avail_w = W - margin_x * 2 - gap * (count - 1)
    card_w = min(210, avail_w // count)
    total_w = card_w * count + gap * (count - 1)
    start_x = (W - total_w) // 2
    card_y = 72
    poster_h = 315

    for idx, work in enumerate(shown):
        x = start_x + idx * (card_w + gap)
        poster_img: Optional[Image.Image] = None
        img_url = str(work.get("poster") or work.get("backdrop") or "").strip()
        if img_url and downloader:
            key = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:16]
            img_cache = cache_dir / f"img_{key}.jpg"
            raw = img_cache.read_bytes() if img_cache.is_file() else downloader(img_url)
            if raw:
                if not img_cache.is_file():
                    try:
                        img_cache.write_bytes(raw)
                    except Exception:
                        pass
                try:
                    loaded = Image.open(io.BytesIO(raw)).convert("RGB")
                    # 居中裁切为 card_w × poster_h
                    src_w, src_h = loaded.size
                    target_ratio = card_w / poster_h
                    src_ratio = src_w / max(1, src_h)
                    if src_ratio > target_ratio:
                        new_w = int(src_h * target_ratio)
                        left = (src_w - new_w) // 2
                        loaded = loaded.crop((left, 0, left + new_w, src_h))
                    else:
                        new_h = int(src_w / target_ratio)
                        top = (src_h - new_h) // 2
                        loaded = loaded.crop((0, top, src_w, top + new_h))
                    poster_img = loaded.resize((card_w, poster_h), Image.Resampling.LANCZOS)
                except Exception:
                    poster_img = None

        if poster_img is None:
            pal = FALLBACK_PALETTES[idx % len(FALLBACK_PALETTES)]
            poster_img = _gradient((card_w, poster_h), pal[0], pal[1])
            pdraw = ImageDraw.Draw(poster_img)
            fallback_name = _truncate(pdraw, str(work.get("display_name") or ""), f_card_title, card_w - 24)
            pdraw.text((12, poster_h // 2 - 14), fallback_name, fill=(240, 244, 250), font=f_card_title)

        canvas.alpha_composite(_round_corners(poster_img, 12), (x, card_y))
        draw.rounded_rectangle((x, card_y, x + card_w, card_y + poster_h), radius=12, outline=(70, 84, 114), width=1)

        # 角标：特效 + 评分
        tag = f"#{idx + 1}"
        draw.rounded_rectangle((x + 8, card_y + 8, x + 44, card_y + 30), radius=6, fill=(245, 197, 66))
        draw.text((x + 15, card_y + 11), tag, fill=(18, 22, 32), font=f_pill)

        rating = work.get("rating")
        if rating:
            rtext = f"★{float(rating):.1f}"
            rw = int(draw.textlength(rtext, font=f_pill)) + 14
            draw.rounded_rectangle((x + card_w - 8 - rw, card_y + 8, x + card_w - 8, card_y + 30), radius=6, fill=(18, 24, 38, 220))
            draw.text((x + card_w - 8 - rw + 7, card_y + 11), rtext, fill=(245, 197, 66), font=f_pill)

        # 下方片名与规格/站点
        name = _truncate(draw, str(work.get("display_name") or ""), f_card_title, card_w)
        draw.text((x, card_y + poster_h + 12), name, fill=(242, 246, 252), font=f_card_title)
        sub_parts = [p for p in (str(work.get("year") or ""), str(work.get("top_spec") or "")) if p]
        sub1 = _truncate(draw, " · ".join(sub_parts), f_card_sub, card_w)
        if sub1:
            draw.text((x, card_y + poster_h + 38), sub1, fill=(156, 172, 198), font=f_card_sub)
        sites_str = " / ".join((work.get("sites") or [])[:3])
        if sites_str:
            draw.text((x, card_y + poster_h + 60), _truncate(draw, sites_str, f_card_sub, card_w), fill=(116, 186, 255), font=f_card_sub)

    out_key = hashlib.sha1(
        "|".join(str(w.get("work_key") or w.get("display_name") or "") for w in shown).encode("utf-8")
    ).hexdigest()[:12]
    out_path = cache_dir / f"banner_{out_key}.jpg"
    canvas.convert("RGB").save(out_path, format="JPEG", quality=88, optimize=True)
    return out_path
