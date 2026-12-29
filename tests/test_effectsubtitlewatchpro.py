"""特效字幕监控 Pro（EffectSubtitleWatchPro）全量离线测试。"""
from __future__ import annotations

import logging
from pathlib import Path
import sys
import types

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "plugins.v3" / "effectsubtitlewatchpro"
if "effectsubtitlewatchpro" not in sys.modules:
    mod = types.ModuleType("effectsubtitlewatchpro")
    mod.__path__ = [str(PACKAGE)]
    sys.modules["effectsubtitlewatchpro"] = mod

from effectsubtitlewatchpro.banner import render_collage_banner
from effectsubtitlewatchpro.core import (
    build_plan_b_messages,
    filter_candidates,
    group_by_work,
    group_releases,
)
from effectsubtitlewatchpro.forms import form


@pytest.fixture
def esw_plugin(monkeypatch, tmp_path):
    class PluginBase:
        def __init__(self):
            self._store = {}
            self.sent = []

        def get_data(self, key):
            return self._store.get(key)

        def save_data(self, key, val):
            self._store[key] = val

        def get_data_path(self):
            return tmp_path

        def post_message(self, **kwargs):
            self.sent.append(kwargs)

    class MessageType:
        Plugin = "Plugin"

    class Host:
        def __init__(self):
            self.sites = [{"id": 1, "name": "彩虹岛", "domain": "chdbits.co", "pri": 1},
                          {"id": 2, "name": "观众", "domain": "audiences.me", "pri": 2}]
            self.browse_map = {}
            self.media_map = {}

        def list_sites(self):
            return list(self.sites)

        def browse_site(self, domain, keyword):
            return list(self.browse_map.get(domain, []))

        def recognize_media(self, title):
            for key, val in self.media_map.items():
                if key.lower() in title.lower():
                    return dict(val)
            return {}

        def download_image(self, url, timeout=12):
            return None

    compat = types.ModuleType("effectsubtitlewatchpro.compat")
    for name, item in dict(
        PluginBase=PluginBase,
        Host=Host,
        MessageType=MessageType,
        MetaInfo=None,
        add_plugin_once_job=None,
        logger=logging.getLogger("esw-pro-test"),
        settings=types.SimpleNamespace(MOVIEPILOT_URL="https://mp.example.com", TMDB_IMAGE_DOMAIN="image.tmdb.org"),
    ).items():
        setattr(compat, name, item)

    monkeypatch.setitem(sys.modules, "effectsubtitlewatchpro.compat", compat)
    sys.modules.pop("effectsubtitlewatchpro.plugin", None)
    import effectsubtitlewatchpro.plugin as entry
    p = entry.EffectSubtitleWatchPro()
    yield p
    sys.modules.pop("effectsubtitlewatchpro.plugin", None)


def test_filter_group_and_plan_b_single_vs_collage(tmp_path):
    raw = [
        {"title": "Dune.Part.Two.2024.2160p.UHD.BluRay.DoVi-CHDBits", "subtitle": "沙丘2 官方特效字幕", "size": 50 * 1024**3,
         "seeders": 40, "site_name": "彩虹岛", "site_pri": 1, "link": "https://chd/1", "downloadvolumefactor": 0.0},
        {"title": "Dune.Part.Two.2024.1080p.BluRay-CHDBits", "subtitle": "沙丘2 官方特效字幕", "size": 18 * 1024**3,
         "seeders": 25, "site_name": "观众", "site_pri": 2, "link": "https://aud/2", "downloadvolumefactor": 0.5},
        {"title": "求片 沙丘2 特效字幕", "subtitle": "求字幕", "size": 100, "site_name": "彩虹岛", "site_pri": 1},
    ]
    filtered = filter_candidates(raw, ["特效"], ["求片", "求字幕"])
    assert len(filtered) == 2

    grouped = group_releases(filtered)
    for entry in grouped.values():
        entry["media"] = {
            "cn_title": "沙丘2", "year": "2024", "tmdb_id": "693134", "rating": 8.3,
            "overview": "保罗·厄崔迪与弗雷曼人联手踏上复仇之路，揭开宇宙命运的终极篇章。",
            "poster": "/poster.jpg", "backdrop": "/backdrop.jpg",
        }
    works = group_by_work(list(grouped.values()))
    # 同一部作品的 2160p 和 1080p 自动聚合成 1 部作品，站点合并
    assert len(works) == 1
    assert works[0]["sites"] == ["彩虹岛", "观众"]

    # 1~3 部：方案 B 逐部发送独立图文卡片（带剧照、评分、剧情、版本与站点）
    msgs = build_plan_b_messages(works, single_card_limit=3)
    assert len(msgs) == 1 and msgs[0]["mode"] == "single"
    assert "沙丘2 (2024) · ★8.3" in msgs[0]["title"]
    assert "image.tmdb.org/t/p/w780/backdrop.jpg" in msgs[0]["image"]
    assert "保罗·厄崔迪" in msgs[0]["text"] and "彩虹岛、观众" in msgs[0]["text"]

    # >3 部：方案 B 自动切换为 1 条多海报拼图汇总卡片
    many_works = [dict(works[0], work_key=f"tmdb:{i}", display_name=f"测试电影{i}") for i in range(5)]
    banner_path = render_collage_banner(many_works, tmp_path / "banners", downloader=None, badge_text="5 部作品")
    assert banner_path.is_file()
    with Image.open(banner_path) as img:
        assert img.size == (1175, 500)

    collage_msgs = build_plan_b_messages(many_works, single_card_limit=3, banner_url="https://mp.example.com/banner?key=abc")
    assert len(collage_msgs) == 1 and collage_msgs[0]["mode"] == "collage"
    assert collage_msgs[0]["image"] == "https://mp.example.com/banner?key=abc"
    assert "5 部新作品" in collage_msgs[0]["title"]


def test_plugin_lifecycle_baseline_single_and_collage(esw_plugin):
    components, defaults = form([{"title": "彩虹岛", "value": 1}])
    assert components[0]["component"] == "VForm" and defaults["single_card_limit"] == 3
    assert len(components[0]["content"]) == 2
    assert components[0]["content"][0]["content"][0]["content"][0]["text"] == "基础设置"

    esw_plugin.init_plugin({"enabled": True, "notify": True, "baseline_on_first_run": True, "single_card_limit": 3})
    esw_plugin.host.browse_map["chdbits.co"] = [
        {"title": "Old.Movie.2020.1080p-TEAM", "description": "老片特效字幕", "size": 10**10, "seeders": 5, "page_url": "https://chd/old"}
    ]
    # 第 1 轮：仅建基线，不推送
    r1 = esw_plugin.run_round("manual")
    assert r1["baseline"] == 1 and r1["sent"] == 0 and len(esw_plugin.sent) == 0

    # 第 2 轮：新增 2 部作品（≤3），每部独立发 1 条图文卡片
    esw_plugin.host.media_map = {
        "MovieA": {"cn_title": "电影甲", "year": "2026", "tmdb_id": "101", "rating": 8.1, "overview": "精彩剧情甲", "backdrop": "/a.jpg"},
        "MovieB": {"cn_title": "电影乙", "year": "2026", "tmdb_id": "102", "rating": 7.9, "overview": "精彩剧情乙", "backdrop": "/b.jpg"},
    }
    esw_plugin.host.browse_map["chdbits.co"].extend([
        {"title": "MovieA.2026.2160p.WEB-DL-GRP", "description": "官方特效字幕", "size": 12 * 10**9, "seeders": 30, "page_url": "https://chd/a"},
        {"title": "MovieB.2026.1080p.BluRay-GRP", "description": "中英特效字幕", "size": 8 * 10**9, "seeders": 20, "page_url": "https://chd/b"},
    ])
    r2 = esw_plugin.run_round("manual")
    assert r2["works"] == 2 and r2["sent"] == 2 and len(esw_plugin.sent) == 2
    assert "电影甲" in esw_plugin.sent[0]["title"] and esw_plugin.sent[0]["image"].endswith("/a.jpg")

    # 第 3 轮：一次新增 4 部作品（>3），自动合并为 1 条多海报拼图汇总消息
    esw_plugin.sent.clear()
    for i in range(1, 5):
        esw_plugin.host.media_map[f"Burst{i}"] = {
            "cn_title": f"大片{i}", "year": "2026", "tmdb_id": f"20{i}", "rating": 8.0, "overview": f"剧情{i}", "poster": f"/p{i}.jpg"
        }
        esw_plugin.host.browse_map["chdbits.co"].append(
            {"title": f"Burst{i}.2026.2160p.BluRay-GRP", "description": "特效字幕", "size": (10 + i) * 10**9, "seeders": 50, "page_url": f"https://chd/{i}"}
        )
    r3 = esw_plugin.run_round("manual")
    assert r3["works"] == 4 and r3["sent"] == 1 and len(esw_plugin.sent) == 1
    assert "/api/v1/plugin/EffectSubtitleWatchPro/banner?key=" in esw_plugin.sent[0]["image"]
    assert esw_plugin.sent[0]["link"] == "https://mp.example.com/#/plugins?tab=installed&id=EffectSubtitleWatchPro"
    # 汇总摘要紧凑单行，绝不超过微信摘要长度限制
    assert len(esw_plugin.sent[0]["text"].splitlines()) == 4
    # 第 4 轮：仅通过 [特效] 标签命中的资源（标题与副标题都不含“特效”二字，模拟彩虹岛《虎胆龙威》）也能通过首页最新扫描被抓到
    esw_plugin.sent.clear()
    esw_plugin.host.media_map["Die.Hard"] = {
        "cn_title": "虎胆龙威", "year": "1988", "tmdb_id": "562", "rating": 7.8, "overview": "纽约警探孤身营救人质。", "backdrop": "/dh.jpg"
    }
    esw_plugin.host.browse_map["chdbits.co"].append(
        {"title": "Die.Hard.1988.REPACK.V2.2160p.BluRay-LINMENG@CHDBits",
         "description": "虎胆龙威 国配简繁双语字幕", "labels": ["官方", "独占", "特效"],
         "size": 57 * 10**9, "seeders": 20, "page_url": "https://chd/dh"}
    )
    r4 = esw_plugin.run_round("manual")
    assert r4["works"] == 1 and r4["sent"] == 1 and "虎胆龙威" in esw_plugin.sent[0]["title"]
