"""从真实媒体海报生成 2.35:1 影院暗黑风横幅拼图，适配微信图文卡片比例。"""
from __future__ import annotations

import hashlib
import io
import logging
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .security import resolve_public

logger = logging.getLogger(__name__)

# 无海报时使用的影院感渐变色板（起止 RGB），彻底告别单调灰底占位框。
FALLBACK_PALETTES = (
    ((15, 32, 39), (44, 83, 100)),
    ((43, 16, 85), (176, 52, 102)),
    ((26, 26, 46), (178, 49, 77)),
    ((19, 78, 94), (72, 140, 118)),
    ((35, 37, 74), (138, 76, 128)),
)


def font(size: int, configured: str = ""):
    """优先使用用户字体及 MoviePilot 镜像常见中文字体。"""
    paths = [configured, "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
             "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc"]
    for path in paths:
        if path and os.path.isfile(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    """生成平滑纵向渐变底图。"""
    w, h = size
    strip = Image.new("RGB", (1, h))
    pixels = []
    denom = max(1, h - 1)
    for y in range(h):
        t = y / denom
        pixels.append((
            int(top[0] + (bottom[0] - top[0]) * t),
            int(top[1] + (bottom[1] - top[1]) * t),
            int(top[2] + (bottom[2] - top[2]) * t),
        ))
    strip.putdata(pixels)
    return strip.resize((w, h), Image.Resampling.BILINEAR)


def _truncate(draw: ImageDraw.ImageDraw, text: str, fnt, max_width: int) -> str:
    """按像素宽度截断文本并补充省略号，避免中英文混排溢出。"""
    text = str(text or "").strip()
    if not text:
        return ""
    if draw.textlength(text, font=fnt) <= max_width:
        return text
    ellipsis = "…"
    for end in range(len(text), 0, -1):
        candidate = text[:end].rstrip() + ellipsis
        if draw.textlength(candidate, font=fnt) <= max_width:
            return candidate
    return ellipsis


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, fnt, max_width: int, max_lines: int = 3) -> list[str]:
    """将无海报占位卡片中的片名按宽度折行。"""
    text = str(text or "").strip()
    if not text:
        return []
    lines: list[str] = []
    current = ""
    for ch in text:
        trial = current + ch
        if draw.textlength(trial, font=fnt) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = ch
            if len(lines) == max_lines - 1:
                break
    if current:
        consumed = sum(len(line) for line in lines)
        rest = text[consumed:]
        lines.append(_truncate(draw, rest, fnt, max_width))
    return lines[:max_lines]


def _round_corners(img: Image.Image, radius: int) -> Image.Image:
    """为海报卡片生成圆角透明蒙版。"""
    rgba = img.convert("RGBA")
    mask = Image.new("L", rgba.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, rgba.width, rgba.height), radius=radius, fill=255)
    rgba.putalpha(mask)
    return rgba


class PosterMaker:
    """限量下载并缓存海报，输出 2.35:1 暗黑影院风横幅拼图。"""

    def __init__(self, directory: Path, downloader, font_path: str = ""):
        """注入下载边界，测试时不会访问网络。"""
        self.directory, self.download, self.font_path = directory, downloader, font_path
        directory.mkdir(parents=True, exist_ok=True)

    def image(self, url: str):
        """返回经过大小及解码限制的海报，失败则返回 None。"""
        if not url:
            return None
        target = self.directory / (hashlib.sha256(url.encode()).hexdigest() + ".jpg")
        try:
            if target.exists():
                with Image.open(target) as image:
                    return image.convert("RGB")
            if not resolve_public(url):
                return None
            data = self.download(url)
            if not data or len(data) > 5 * 1024 * 1024:
                return None
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > 20_000_000:
                    return None
                result = image.convert("RGB")
                result.thumbnail((600, 900))
                result.save(target, "JPEG", quality=85)
                return result
        except Exception:
            logger.info("海报不可用，使用影院渐变卡片占位")
            return None

    def _placeholder_poster(self, size: tuple[int, int], title: str, year: str, index: int) -> Image.Image:
        """生成深色影院渐变占位海报，确保无海报时依然视觉统一。"""
        top, bottom = FALLBACK_PALETTES[index % len(FALLBACK_PALETTES)]
        card = _vertical_gradient(size, top, bottom)
        draw = ImageDraw.Draw(card)
        w, h = size
        draw.rectangle((12, 12, w - 12, h - 12), outline=(255, 255, 255), width=1)
        title_font = font(22, self.font_path)
        lines = _wrap_lines(draw, title, title_font, w - 36, max_lines=3)
        y = max(72, (h - len(lines) * 32) // 2)
        for line in lines:
            tw = draw.textlength(line, font=title_font)
            draw.text(((w - tw) / 2, y), line, fill="#F8FAFC", font=title_font)
            y += 32
        if year:
            yr_font = font(15, self.font_path)
            yw = draw.textlength(year, font=yr_font)
            draw.text(((w - yw) / 2, h - 42), year, fill="#CBD5E1", font=yr_font)
        return card

    def compose(self, entries: list[dict], title: str, target: Path, subtitle: str = "") -> Path:
        """生成固定 1175×500（2.35:1）暗黑影院风横幅拼图，微信封面零裁切。"""
        width, height = 1175, 500
        canvas = _vertical_gradient((width, height), (13, 17, 23), (22, 27, 34))
        draw = ImageDraw.Draw(canvas)

        # 顶部标题栏
        margin_x = 32
        draw.rounded_rectangle((margin_x, 22, margin_x + 7, 54), radius=3, fill="#F59E0B")
        header_font = font(28, self.font_path)
        draw.text((margin_x + 18, 20), _truncate(draw, title, header_font, 760), fill="#F8FAFC", font=header_font)
        if subtitle:
            sub_font = font(16, self.font_path)
            sw = draw.textlength(subtitle, font=sub_font)
            pill_x = width - margin_x - int(sw) - 24
            draw.rounded_rectangle((pill_x, 23, width - margin_x, 53), radius=14, fill="#1F2937", outline="#374151")
            draw.text((pill_x + 12, 28), subtitle, fill="#CBD5E1", font=sub_font)

        # 海报网格（最多横向 5 张，少于 5 张居中排布）
        visible = entries[:5]
        count = max(1, len(visible))
        gap = 20
        poster_w = 206
        poster_h = 310
        total_w = count * poster_w + (count - 1) * gap
        start_x = (width - total_w) // 2
        top_y = 74

        rank_font = font(18, self.font_path)
        score_font = font(14, self.font_path)
        name_font = font(18, self.font_path)
        meta_font = font(14, self.font_path)

        for idx, entry in enumerate(visible):
            x = start_x + idx * (poster_w + gap)
            r = entry["selected"]
            img = self.image(r.get("poster", ""))
            if img is not None:
                poster = ImageOps.fit(img, (poster_w, poster_h), method=Image.Resampling.LANCZOS)
            else:
                poster = self._placeholder_poster((poster_w, poster_h), r.get("title", ""), str(r.get("year") or ""), idx)

            rounded = _round_corners(poster, radius=10)
            canvas.paste(rounded, (x, top_y), rounded)
            draw.rounded_rectangle((x, top_y, x + poster_w, top_y + poster_h), radius=10, outline="#30363D", width=1)

            # 左上角排名角标（前 3 名流金色，其余深灰）
            rank_num = int(entry.get("rank", idx + 1))
            badge_fill = "#F59E0B" if rank_num <= 3 else "#334155"
            badge_text = "#111827" if rank_num <= 3 else "#F8FAFC"
            rank_label = f"TOP {rank_num}" if rank_num <= 3 else f"#{rank_num}"
            rw = int(draw.textlength(rank_label, font=rank_font)) + 16
            draw.rounded_rectangle((x + 8, top_y + 8, x + 8 + rw, top_y + 36), radius=6, fill=badge_fill)
            draw.text((x + 16, top_y + 11), rank_label, fill=badge_text, font=rank_font)

            # 右上角评分角标
            rating = r.get("rating")
            if rating:
                rate_label = f"★{float(rating):.1f}"
                sw = int(draw.textlength(rate_label, font=score_font)) + 14
                rx = x + poster_w - sw - 8
                draw.rounded_rectangle((rx, top_y + 8, x + poster_w - 8, top_y + 32), radius=6, fill="#0F172A", outline="#475569")
                draw.text((rx + 7, top_y + 12), rate_label, fill="#FBBF24", font=score_font)

            # 底部片名与规格摘要
            title_text = _truncate(draw, r.get("title", ""), name_font, poster_w)
            draw.text((x, top_y + poster_h + 12), title_text, fill="#F8FAFC", font=name_font)

            meta_parts = []
            if r.get("year"):
                meta_parts.append(str(r["year"]))
            if r.get("kind") == "tv" and r.get("season") is not None:
                meta_parts.append(f"第{r['season']}季")
            if r.get("resolution"):
                meta_parts.append(str(r["resolution"]))
            elif r.get("quality"):
                meta_parts.append(str(r["quality"]))
            if entry.get("site_count", 1) >= 2:
                meta_parts.append(f"{entry['site_count']}站")
            meta_text = _truncate(draw, " · ".join(meta_parts), meta_font, poster_w)
            draw.text((x, top_y + poster_h + 40), meta_text, fill="#94A3B8", font=meta_font)

            badge = entry.get("badge")
            if badge:
                badge_text_short = _truncate(draw, badge, meta_font, poster_w - 12)
                bw = int(draw.textlength(badge_text_short, font=meta_font)) + 12
                draw.rounded_rectangle((x, top_y + poster_h + 66, x + bw, top_y + poster_h + 88), radius=4, fill="#1E293B")
                draw.text((x + 6, top_y + poster_h + 69), badge_text_short, fill="#FBBF24", font=meta_font)

        target.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(target, "JPEG", quality=90)
        return target
