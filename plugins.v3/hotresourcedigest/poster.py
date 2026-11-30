"""从真实媒体海报生成带排名的拼图，不在图上绘制虚假按钮。"""
from __future__ import annotations

import hashlib
import io
import logging
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .security import resolve_public

logger = logging.getLogger(__name__)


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


class PosterMaker:
    """限量下载并缓存海报，缺失时保留带片名的占位单元。"""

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
            logger.info("海报不可用，使用作品标题占位")
            return None

    def compose(self, entries: list[dict], title: str, target: Path) -> Path:
        """生成白底拼图，海报编号与文字榜单一致。"""
        columns = min(4, max(1, len(entries)))
        cell_w, cell_h, gap, margin = 240, 408, 16, 24
        rows = (len(entries) + columns - 1) // columns
        canvas = Image.new("RGB", (margin * 2 + columns * cell_w + (columns - 1) * gap,
                                   92 + rows * cell_h + max(0, rows - 1) * gap + margin), "#F7F7F8")
        draw = ImageDraw.Draw(canvas)
        draw.text((margin, 24), title, fill="#111111", font=font(29, self.font_path))
        for index, entry in enumerate(entries):
            x = margin + index % columns * (cell_w + gap)
            y = 92 + index // columns * (cell_h + gap)
            resource = entry["selected"]
            image = self.image(resource.get("poster", ""))
            if image is not None:
                canvas.paste(ImageOps.fit(image, (cell_w, 344)), (x, y))
            else:
                draw.rectangle((x, y, x + cell_w, y + 344), fill="#E6E7EB")
                draw.text((x + 16, y + 140), resource["title"][:12], fill="#30333D", font=font(18, self.font_path))
            draw.rectangle((x, y, x + 48, y + 44), fill="#002FA7")
            draw.text((x + 10, y + 5), str(entry["rank"]), fill="white", font=font(27, self.font_path))
            draw.text((x, y + 356), resource["title"][:13], fill="#111111", font=font(18, self.font_path))
            detail = str(resource.get("year") or "")
            if resource.get("kind") == "tv" and resource.get("season") is not None:
                detail += f" · 第 {resource['season']} 季"
            draw.text((x, y + 384), detail, fill="#585C67", font=font(15, self.font_path))
        target.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(target, "JPEG", quality=88)
        return target
