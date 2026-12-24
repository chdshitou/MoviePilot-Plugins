"""外站索引扩展（ExternalIndexer）全量离线测试：15 站协议、安全护栏、限频熔断与 V3 挂钩。"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "plugins.v3" / "externalindexer"
if "externalindexer" not in sys.modules:
    mod = types.ModuleType("externalindexer")
    mod.__path__ = [str(PACKAGE)]
    sys.modules["externalindexer"] = mod

from externalindexer.adapters import AdapterError, SearchQuery, build_request, parse_response
from externalindexer.config import Config, SITE_MAP, SITE_SPECS, SiteCredential
from externalindexer.forms import form
from externalindexer.safety import SafetyBlockedError, SafetyGuard, SitePolicy, is_cloudflare_or_block_html, redact


@pytest.fixture
def ext_plugin(monkeypatch):
    """隔离宿主依赖的 ExternalIndexer 实例，绝不联网。"""
    class PluginBase:
        pass

    class MediaSource:
        IMDb = "imdb"
        TheMovieDb = "themoviedb"

    class TorrentInfo(dict):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    class Host:
        def __init__(self):
            self.registered = []
            self.synced = []
            self.notified = 0
            self.requests = []
            self.next_response = (200, "{}")

        def add_indexer(self, domain, indexer):
            self.registered.append((domain, indexer))

        def sync_site_record(self, domain, url, name, proxy, timeout, plugin_name, site_key, **kwargs):
            site_id = 100 + len(self.synced) + 1
            self.synced.append((site_id, domain, name, site_key, kwargs))
            return site_id, "created"

        def notify_sites_updated(self, plugin_name):
            self.notified += 1

        def execute_request(self, req, timeout=20, proxy_url=""):
            self.requests.append((req, timeout, proxy_url))
            return self.next_response

    compat = types.ModuleType("externalindexer.compat")
    for name, item in dict(
        PluginBase=PluginBase,
        Host=Host,
        MediaSource=MediaSource,
        TorrentInfo=TorrentInfo,
        build_site_userdata=lambda **kw: dict(kw),
        build_site_connection_result=lambda supported, success, message, cookie_verified=False: dict(
            supported=supported, success=success, message=message, cookie_verified=cookie_verified
        ),
        logger=logging.getLogger("ext-test"),
        require_admin=lambda: None,
        settings=types.SimpleNamespace(USER_AGENT="TestUA", PROXY=None),
    ).items():
        setattr(compat, name, item)
    monkeypatch.setitem(sys.modules, "externalindexer.compat", compat)
    sys.modules.pop("externalindexer.plugin", None)
    import externalindexer.plugin as entry
    p = entry.ExternalIndexer()
    yield p
    sys.modules.pop("externalindexer.plugin", None)


def test_catalog_contains_exact_15_sites_without_tl_or_zhuque():
    keys = {s.key for s in SITE_SPECS}
    expected = {"ptp", "btn", "hdb", "bhd", "blu", "acm", "fl", "ant", "ar", "red", "hdf", "hdspace", "hdt", "ipt", "bluebird"}
    assert keys == expected
    assert "tl" not in keys and "zhuque" not in keys


def test_forms_round_trip_and_strict_proxy_validation():
    components, defaults = form()
    assert components[0]["component"] == "VForm"
    # 基础卡片 + 15 站折叠面板卡片（不再有全选开关）
    assert len(components[0]["content"]) == 2
    assert "select_all_sites" not in defaults
    panels = components[0]["content"][1]["content"][1]["content"][0]["content"]
    assert len(panels) == 15
    # 已启用的站点自动排到最前并标明（已启用）
    ordered_form, _ = form(enabled_sites=["hdf", "bluebird"])
    ordered_panels = ordered_form[0]["content"][1]["content"][1]["content"][0]["content"]
    assert ordered_panels[0]["content"][0]["text"] == "HD-F（已启用）"
    assert ordered_panels[1]["content"][0]["text"] == "BlueBird（已启用）"
    cfg = Config.parse(defaults)
    assert not cfg.enabled and not cfg.enabled_sites and cfg.enrich_cn_info is True and cfg.tier1_browse_cache_hours == 24
    with pytest.raises(ValueError):
        Config.parse({"proxy_url": "ftp://bad.proxy"})
    valid = Config.parse({"enabled": True, "enabled_sites": ["ptp", "btn"], "proxy_url": "socks5://127.0.0.1:1080", "tier1_browse_cache_hours": 72})
    assert valid.proxy_url == "socks5://127.0.0.1:1080" and valid.tier1_browse_cache_hours == 72


def test_safety_guard_enforces_hourly_cap_short_window_and_cooldown():
    now = [1000.0]
    sleeps = []
    guard = SafetyGuard(
        {"btn": SitePolicy("tier1_api", 5.0, 2, 1800, allow_refresh=False, api_only=True),
         "red": SitePolicy("tier2_api", 0.0, 10, 1800, allow_refresh=False, api_only=True, max_per_10s=2)},
        clock=lambda: now[0],
        sleeper=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
    )
    assert not guard.allow_refresh("btn")
    with guard.acquire("btn"):
        pass
    with guard.acquire("btn"):
        pass
    assert sleeps and sleeps[0] >= 5.0
    # 第 3 次触发每小时 2 次硬上限
    with pytest.raises(SafetyBlockedError):
        with guard.acquire("btn"):
            pass
    # 熔断与脱敏
    guard.trip_cooldown("red", "secret=MY_API_KEY_999 failed", secrets=["MY_API_KEY_999"])
    snap = guard.status_snapshot()["red"]
    assert snap["cooldown_remaining_sec"] > 0 and "MY_API_KEY_999" not in snap["last_error"]
    with pytest.raises(SafetyBlockedError):
        with guard.acquire("red"):
            pass
    assert guard.clear_cooldown("red")
    assert guard.status_snapshot()["red"]["cooldown_remaining_sec"] == 0
    assert redact("key=ABCD1234", ["ABCD1234"]) == "key=***"
    assert is_cloudflare_or_block_html("<html>Just a moment...</html>", 200)
    assert is_cloudflare_or_block_html("ok", 429)


def test_tier1_api_adapters_request_and_parse():
    # PTP
    ptp_cred = SiteCredential(api_user="u1", api_key="k1")
    req = build_request(SITE_MAP["ptp"], ptp_cred, "https://passthepopcorn.me", SearchQuery(imdb_id="tt0133093"))
    assert req.headers["ApiUser"] == "u1" and "searchstr=tt0133093" in req.url
    ptp_body = json.dumps({
        "AuthKey": "AUTH", "PassKey": "PASS",
        "Movies": [{"GroupId": 10, "Title": "The Matrix", "Year": "1999", "ImdbId": "0133093", "Torrents": [{
            "Id": 99, "ReleaseName": "The.Matrix.1999.2160p.DoVi", "Resolution": "2160p", "Source": "Blu-ray",
            "Codec": "x265", "Container": "MKV", "Size": 2048, "Seeders": 50, "Leechers": 2, "Snatched": 300,
            "UploadTime": "2026-01-01 00:00:00", "GoldenPopcorn": True, "FreeleechType": "Freeleech",
        }]}],
    })
    rows = parse_response(SITE_MAP["ptp"], ptp_cred, "https://passthepopcorn.me", ptp_body)
    assert len(rows) == 1 and rows[0].downloadvolumefactor == 0.0 and "GoldenPopcorn" in rows[0].labels
    assert "authkey=AUTH" in rows[0].enclosure and rows[0].imdb_id == "tt0133093"

    # BTN
    btn_cred = SiteCredential(api_key="BTNKEY")
    req = build_request(SITE_MAP["btn"], btn_cred, "https://broadcasthe.net", SearchQuery(imdb_id="tt0903747"))
    assert req.method == "POST" and req.url == "https://api.broadcasthe.net/"
    assert req.json_body["method"] == "getTorrents" and req.json_body["params"][1] == {"imdb": "0903747"}
    btn_body = json.dumps({"result": {"torrents": {"1": {
        "GroupID": "5", "TorrentID": "6", "Series": "Breaking Bad", "GroupName": "Season 1",
        "ReleaseName": "Breaking.Bad.S01.1080p", "DownloadURL": "https://broadcasthe.net/dl/6",
        "Size": 5000, "Seeders": 20, "Leechers": 1, "Snatched": 100, "Time": 1700000000, "Origin": "Internal",
    }}}})
    rows = parse_response(SITE_MAP["btn"], btn_cred, "https://broadcasthe.net", btn_body)
    assert len(rows) == 1 and rows[0].downloadvolumefactor == 0.0 and "Internal" in rows[0].labels

    # HDB
    hdb_cred = SiteCredential(username="user", passkey="PK")
    req = build_request(SITE_MAP["hdb"], hdb_cred, "https://hdbits.org", SearchQuery(imdb_id="tt0133093"))
    assert req.json_body["imdb"] == {"id": 133093}
    hdb_body = json.dumps({"status": 0, "data": [{
        "id": 77, "name": "Matrix", "filename": "Matrix.1999.1080p.torrent", "size": 1000,
        "seeders": 12, "leechers": 1, "times_completed": 40, "freeleech": "yes", "type_category": 1, "type_origin": 1,
    }]})
    rows = parse_response(SITE_MAP["hdb"], hdb_cred, "https://hdbits.org", hdb_body)
    assert len(rows) == 1 and rows[0].title == "Matrix.1999.1080p" and rows[0].downloadvolumefactor == 0.0

    # BHD
    bhd_cred = SiteCredential(api_key="BHDK", rss_key="RSSK")
    req = build_request(SITE_MAP["bhd"], bhd_cred, "https://beyond-hd.me", SearchQuery(tmdb_id="603"))
    assert req.url.endswith("/api/torrents/BHDK") and req.json_body["tmdb_id"] == "603"
    bhd_body = json.dumps({"status_code": 1, "success": True, "results": [{
        "name": "Matrix.2160p", "download_url": "https://beyond-hd.me/dl/1", "url": "https://beyond-hd.me/t/1",
        "size": 9000, "seeders": 30, "leechers": 2, "times_completed": 80, "promo50": 1, "subtitles": "English, Chinese",
    }]})
    rows = parse_response(SITE_MAP["bhd"], bhd_cred, "https://beyond-hd.me", bhd_body)
    assert len(rows) == 1 and rows[0].downloadvolumefactor == 0.5 and rows[0].hit_and_run and "中字" in rows[0].labels


def test_tier2_api_adapters_unit3d_fl_ant_ar_red():
    # BLU & ACM (Unit3D)
    u_cred = SiteCredential(api_key="TOK")
    for key in ("blu", "acm"):
        req = build_request(SITE_MAP[key], u_cred, SITE_MAP[key].domain, SearchQuery(tmdb_id="123"))
        assert req.headers["Authorization"] == "Bearer TOK" and "tmdbId=123" in req.url
        body = json.dumps({"data": [{"id": 1, "attributes": {
            "name": "Film.2160p.HDR", "download_link": "https://ex/dl/1", "details_link": "https://ex/t/1",
            "size": 3000, "seeders": 10, "leechers": 1, "times_completed": 5, "freeleech": "100%", "double_upload": True,
        }}]})
        rows = parse_response(SITE_MAP[key], u_cred, SITE_MAP[key].domain, body)
        assert len(rows) == 1 and rows[0].downloadvolumefactor == 0.0 and rows[0].uploadvolumefactor == 2.0

    # FL
    fl_cred = SiteCredential(username="u", passkey="p")
    req = build_request(SITE_MAP["fl"], fl_cred, "https://filelist.io", SearchQuery(imdb_id="tt0133093"))
    assert "type=imdb" in req.url and "query=tt0133093" in req.url
    rows = parse_response(SITE_MAP["fl"], fl_cred, "https://filelist.io", json.dumps([{
        "id": 9, "name": "Matrix.1080p", "download_link": "https://filelist.io/dl/9", "size": 4000,
        "seeders": 15, "leechers": 0, "times_completed": 90, "freeleech": 1, "doubleup": 1, "imdb": "0133093",
    }]))
    assert len(rows) == 1 and rows[0].imdb_id == "tt0133093" and rows[0].downloadvolumefactor == 0.0

    # RED (music Gazelle JSON API)
    red_cred = SiteCredential(api_key="REDKEY")
    req = build_request(SITE_MAP["red"], red_cred, "https://redacted.sh", SearchQuery(keyword="Pink Floyd"))
    assert req.headers["Authorization"] == "REDKEY"
    red_body = json.dumps({"status": "success", "response": {"results": [{
        "groupId": 1, "groupName": "Dark Side", "artist": "Pink Floyd", "groupYear": 1973,
        "torrents": [{"torrentId": 2, "media": "CD", "format": "FLAC", "encoding": "Lossless",
                      "hasLog": True, "logScore": 100, "hasCue": True, "size": 500, "seeders": 80,
                      "leechers": 1, "snatches": 400, "isFreeleech": True}],
    }]}})
    rows = parse_response(SITE_MAP["red"], red_cred, "https://redacted.sh", red_body)
    assert len(rows) == 1 and "FLAC" in rows[0].labels and "Log 100%" in rows[0].labels

    # ANT & AR
    ant_cred = SiteCredential(api_key="ANTK")
    ar_cred = SiteCredential(cookie="session=abc")
    assert build_request(SITE_MAP["ant"], ant_cred, "https://anthelion.me", SearchQuery(keyword="Dune")).headers["Authorization"] == "ANTK"
    assert build_request(SITE_MAP["ar"], ar_cred, "https://alpharatio.cc", SearchQuery(keyword="Dune")).cookies == "session=abc"
    flat_body = json.dumps({"status": "success", "response": {"results": [
        {"groupId": 3, "torrentId": 4, "groupName": "Dune.2160p", "size": 8000, "seeders": 22, "leechers": 3, "snatches": 50, "isFreeleech": True}
    ]}})
    assert len(parse_response(SITE_MAP["ar"], ar_cred, "https://alpharatio.cc", flat_body)) == 1


@pytest.mark.parametrize("key", ["hdf", "hdspace", "hdt", "ipt", "bluebird"])
def test_tier3_html_adapters_parse_without_external_deps(key):
    cred = SiteCredential(cookie="uid=1; pass=abc")
    req = build_request(SITE_MAP[key], cred, SITE_MAP[key].domain, SearchQuery(keyword="Dune"))
    assert req.cookies == "uid=1; pass=abc"
    sample_html = """
    <table>
      <tr class="freeleech">
        <td><a href="/details.php?id=555">Dune.Part.Two.2024.2160p.HDR</a></td>
        <td><a href="/download.php?id=555">DL</a></td>
        <td>12.5 GB</td>
        <td>45</td>
        <td>18</td>
        <td>3</td>
      </tr>
    </table>
    """
    rows = parse_response(SITE_MAP[key], cred, SITE_MAP[key].domain, sample_html)
    assert len(rows) == 1
    assert rows[0].title == "Dune.Part.Two.2024.2160p.HDR"
    assert rows[0].seeders == 18 and rows[0].peers == 3 and rows[0].downloadvolumefactor == 0.0


def test_ipt_unclosed_html5_table_rows_parse_correctly():
    cred = SiteCredential(cookie="uid=1; pass=abc")
    ipt_html = """
    <table class="t1"><tbody>
      <tr><td><a href="/t?qf=all">search</a><td class="al"><a href="/t/7832490">The Odyssey 2026 2160p UHD Blu-ray Remux HDR</a><td><a href="/download.php/7832490/7832490.torrent">DL</a><td>2339<td>166
      <tr><td><a href="/t?qf=all">search</a><td class="al"><a href="/t/7830995">Musk (2026) 1080p WEBRip</a><td><a href="/download.php/7830995/7830995.torrent">DL</a><td>1980<td>11
    </tbody></table>
    """
    rows = parse_response(SITE_MAP["ipt"], cred, "https://iptorrents.com", ipt_html)
    assert len(rows) == 2
    assert rows[0].title == "The Odyssey 2026 2160p UHD Blu-ray Remux HDR"
    assert rows[0].seeders == 2339 and rows[0].peers == 166
    assert rows[1].title == "Musk (2026) 1080p WEBRip"


def test_hdf_gazelle_grouped_table_includes_parent_title_and_imdb():
    cred = SiteCredential(cookie="session=abc")
    hdf_html = """
    <table class="torrent_table cats browse_torrent_table grouping" id="torrent_table">
      <tr class="group">
        <td class="center"><div id="showimg_25877"></div></td>
        <td class="big_info">
          <div class="group_info clear">
            <a href="torrents.php?id=25877" title="Voir le groupe de torrents">Clayface</a> [2026] <span>[Film]</span>
            <div class="db-links-container">
              <a href="https://www.imdb.com/title/tt34890576/" data-imdb-id="tt34890576">IMDb</a>
            </div>
          </div>
        </td>
        <td class="number_column">19.82 GB (Max)</td>
        <td class="number_column">140</td>
        <td class="number_column">151</td>
        <td class="number_column">0</td>
      </tr>
      <tr class="group_torrent groupid_25877 edition_abc">
        <td colspan="2">
          <span>[
            <a href="torrents.php?action=download&amp;id=78518&amp;authkey=aaa&amp;torrent_pass=bbb" title="Télécharger">T</a>
            | <a href="torrents.php?action=download&amp;id=78518&amp;authkey=aaa&amp;torrent_pass=bbb&amp;usetoken=1" title="Jeton Freeleech">FL</a>
            | <a href="torrents.php?torrentid=78518" title="Permalien">P</a> ]
          </span>
          <span class="torrent_info">
            <a href="torrents.php?media=WEB-DL">WEB-DL</a> ►
            <a href="torrents.php?id=25877&amp;torrentid=78518#torrent78518">
              H265 / 2160p / VFF / VO / StFR / ATVP / HDR / HDR10+ / DV / -50%
            </a>
          </span>
        </td>
        <td class="number_column nobr">18.85 GB</td>
        <td class="number_column">50</td>
        <td class="number_column">45</td>
        <td class="number_column">0</td>
      </tr>
    </table>
    """
    rows = parse_response(SITE_MAP["hdf"], cred, "https://hdf.world", hdf_html)
    assert len(rows) == 1
    assert "Permalien" not in rows[0].title
    assert "Clayface (2026)" in rows[0].title
    assert "WEB-DL" in rows[0].title and "H265 / 2160p" in rows[0].title
    assert rows[0].imdb_id == "tt34890576"
    assert rows[0].downloadvolumefactor == 0.5
    assert rows[0].grabs == 50 and rows[0].seeders == 45 and rows[0].peers == 0


def test_bluebird_aria_div_rows_parse_correctly():
    cred = SiteCredential(cookie="session=abc")
    bb_html = """
    <div class="tt-r pin" role="row">
      <div role="cell" class="tn">
        <a href="https://bluebird-hd.org/details.php?id=19149&amp;hit=1" class="ttl">Paper Tiger (2026) WEB-DL 1080p -BLUEBIRD</a>
        <button type="button" class="ct" aria-label="Категория: Фильмы"></button>
        <button type="button" class="fl gold"></button>
      </div>
      <div role="cell" class="num sd up"><a href="https://bluebird-hd.org/details.php?id=19149&amp;toseeders=1">58</a></div>
      <div role="cell" class="num opt zero">2</div>
      <div role="cell" class="num sz"><span>4.4&nbsp;GB</span></div>
      <div role="cell" class="num opt"><a href="https://bluebird-hd.org/details.php?id=19149&amp;snatched=1#snatched">66</a></div>
      <div role="cell" class="act"><a href="https://bluebird-hd.org/download.php?id=19149" class="dlb"></a></div>
    </div>
    <div class="tt-r" role="row">
      <div role="cell" class="tn">
        <a href="https://bluebird-hd.org/details.php?id=19150&amp;hit=1" class="ttl">Sample Show (Season 1) 1080p WEB</a>
        <button type="button" class="fl silver"></button>
      </div>
      <div role="cell" class="num sd up"><a>28</a></div>
      <div role="cell" class="num opt zero">1</div>
      <div role="cell" class="num sz"><span>16.5 GB</span></div>
      <div role="cell" class="num opt"><a href="https://bluebird-hd.org/details.php?id=19150&amp;snatched=1#snatched">31</a></div>
      <div role="cell" class="act"><a href="https://bluebird-hd.org/download.php?id=19150" class="dlb"></a></div>
    </div>
    """
    rows = parse_response(SITE_MAP["bluebird"], cred, "https://bluebird-hd.org", bb_html)
    assert len(rows) == 2
    assert rows[0].title == "Paper Tiger (2026) WEB-DL 1080p -BLUEBIRD"
    assert rows[0].seeders == 58 and rows[0].peers == 2 and rows[0].grabs == 66 and rows[0].downloadvolumefactor == 0.0
    assert rows[0].category == "电影"
    assert rows[1].downloadvolumefactor == 0.5 and rows[1].category == "电视剧"


def test_forms_use_short_names_only():
    cards, _ = form(enabled_sites=["ptp", "hdf"])
    items = cards[0]["content"][0]["content"][1]["content"][0]["content"][4]["content"][0]["props"]["items"]
    assert all("·" not in item["title"] and "(" not in item["title"] for item in items)
    panels = cards[0]["content"][1]["content"][1]["content"][0]["content"]
    assert panels[0]["content"][0]["text"] == "PTP（已启用）"
    assert panels[1]["content"][0]["text"] == "HD-F（已启用）"


def test_native_subtitle_enricher_writes_cn_info_and_caches(tmp_path):
    from externalindexer.adapters import ParsedTorrent
    from externalindexer.enrich import NativeSubtitleEnricher

    calls = []

    def fake_lookup(imdb_id="", tmdb_id="", title="", kind=""):
        calls.append((imdb_id, title))
        return {"cn_title": "泥面人", "year": "2026", "rating": 8.1, "rating_source": "tmdb", "overview": "一个关于变身与复仇的科幻惊悚故事。"}

    enricher = NativeSubtitleEnricher(cache_path=tmp_path / "meta.json", lookup_fn=fake_lookup, sync_limit=5, bg_interval_sec=0)
    t1 = ParsedTorrent(title="Clayface (2026) · WEB-DL / 2160p", enclosure="https://ex/dl/1", imdb_id="tt34890576", category="电影")
    enricher.enrich([t1], now=1_000_000.0)
    assert "泥面人 (2026)｜★8.1｜一个关于变身与复仇的科幻惊悚故事。" in t1.description
    assert "TMDB 8.1" in t1.labels
    # 第二次直接命中 30 天缓存，不再调用 lookup_fn
    t2 = ParsedTorrent(title="Clayface (2026) · WEB-DL / 1080p", enclosure="https://ex/dl/2", imdb_id="tt34890576", category="电影")
    enricher.enrich([t2], now=1_000_120.0)
    assert "泥面人 (2026)" in t2.description
    assert len(calls) == 1


def test_plugin_hooks_only_managed_sites_and_blocks_refresh(ext_plugin):
    ext_plugin.init_plugin({
        "enabled": True,
        "enabled_sites": ["ptp", "btn"],
        "ptp_api_user": "u1",
        "ptp_api_key": "k1",
        "btn_api_key": "b1",
    })
    assert len(ext_plugin.host.registered) == 2

    # 非托管站点（如 MP 原生的朱雀或彩虹岛）必须返回 None 交还宿主处理
    assert ext_plugin.search_torrents(site={"id": 1, "domain": "https://zhuque.in/"}, keyword="test") is None
    assert ext_plugin.refresh_torrents(site={"id": 1, "domain": "https://chdbits.co/"}) is None

    # 托管大站的自动刷首页（refresh_torrents）必须被安全护栏拦截返回空列表，不发任何请求
    assert ext_plugin.refresh_torrents(site={"id": 2, "domain": "https://passthepopcorn.me/"}) == []
    assert not ext_plugin.host.requests

    # 托管大站遇 429 自动熔断，后续请求被护栏直接拦截且不再发请求
    ext_plugin.host.next_response = (429, "Too Many Requests")
    assert ext_plugin.search_torrents(site={"id": 2, "domain": "https://passthepopcorn.me/"}, keyword="tt0133093") == []
    assert len(ext_plugin.host.requests) == 1
    assert ext_plugin.search_torrents(site={"id": 2, "domain": "https://passthepopcorn.me/"}, keyword="tt0133093") == []
    assert len(ext_plugin.host.requests) == 1  # 未再次发请求！

    # 验证 SiteOper 站点表同步、凭据/流控透传、事件通知、内嵌日志与 V3 site=None 检索
    assert len(ext_plugin.host.synced) == 2 and ext_plugin.host.notified == 1
    assert ext_plugin.host.synced[0][4]["apikey"] == "k1" and ext_plugin.host.synced[0][4]["token"] == "u1"
    assert ext_plugin.host.synced[0][4]["limit_interval"] == 3600 and ext_plugin.host.synced[0][4]["limit_count"] == 60
    assert len(ext_plugin._recent_logs) >= 2
    assert len(ext_plugin.get_page()) == 2
    btn_id = ext_plugin._site_records["btn"]["id"]
    ext_plugin.host.next_response = (200, json.dumps({"result": {"torrents": {"1": {
        "GroupID": "5", "TorrentID": "6", "Series": "Test", "GroupName": "S01",
        "ReleaseName": "Test.S01.1080p", "DownloadURL": "https://broadcasthe.net/dl/6",
        "Size": 5000, "Seeders": 20, "Leechers": 1, "Snatched": 100, "Time": 1700000000,
    }}}}))
    v3_results = ext_plugin.search_torrents(site=None, keyword="Test", sites=[btn_id])
    assert len(v3_results) == 1 and v3_results[0]["title"] == "Test.S01.1080p"

    # MoviePilot V3 实际以 site={} 空字典调用插件资源源
    v3_empty_dict_results = ext_plugin.search_torrents(site={}, keyword="Test", sites=[btn_id])
    assert len(v3_empty_dict_results) == 1

    # Tier 2/3 允许第 0 页浏览站点资源，ACM 默认域名为 eiga.moi
    assert SITE_MAP["acm"].domain == "https://eiga.moi"
    ext_plugin.init_plugin({"enabled": True, "enabled_sites": ["acm"], "acm_api_key": "TOK"})
    ext_plugin.host.next_response = (200, json.dumps({"data": [{"id": 1, "attributes": {
        "name": "Asian.Film.2026.1080p", "download_link": "https://eiga.moi/dl/1", "details_link": "https://eiga.moi/t/1",
        "size": 1000, "seeders": 5, "leechers": 1, "times_completed": 2,
    }}]}))
    browsed = ext_plugin.refresh_torrents(site={"id": 101, "domain": "eiga.moi"}, page=0)
    assert len(browsed) == 1 and browsed[0]["title"] == "Asian.Film.2026.1080p"

    # Tier 1 大站：后台调用拦截，手动点开触发官方 API 并写入持久化缓存（再次访问直接命中缓存不发请求）
    ext_plugin.init_plugin({"enabled": True, "enabled_sites": ["btn"], "btn_api_key": "b1", "tier1_browse_cache_hours": 72})
    ext_plugin.host.requests.clear()
    ext_plugin.host.next_response = (200, json.dumps({"result": {"torrents": {"1": {
        "GroupID": "5", "TorrentID": "6", "Series": "CachedShow", "GroupName": "S01",
        "ReleaseName": "CachedShow.S01.1080p", "DownloadURL": "https://broadcasthe.net/dl/6",
        "Size": 5000, "Seeders": 20, "Leechers": 1, "Snatched": 100, "Time": 1700000000,
    }}}}))
    assert ext_plugin.refresh_torrents(site={"id": 101, "domain": "broadcasthe.net"}, _manual_browse=False) == []
    assert len(ext_plugin.host.requests) == 0
    first = ext_plugin.refresh_torrents(site={"id": 101, "domain": "broadcasthe.net"}, _manual_browse=True)
    assert len(first) == 1 and len(ext_plugin.host.requests) == 1
    second = ext_plugin.refresh_torrents(site={"id": 101, "domain": "broadcasthe.net"}, _manual_browse=True)
    assert len(second) == 1 and len(ext_plugin.host.requests) == 1  # 命中缓存，未再次请求！


def test_v3_search_respects_frame_selected_sites_and_translates_cn_keyword(ext_plugin):
    import asyncio
    from types import SimpleNamespace

    ext_plugin.init_plugin({
        "enabled": True,
        "enabled_sites": ["ptp", "fl", "ipt"],
        "ptp_api_user": "u1",
        "ptp_api_key": "k1",
        "fl_username": "fu1",
        "fl_passkey": "fp1",
        "ipt_cookie": "uid=1; pass=abc",
    })
    ptp_id = ext_plugin._site_records["ptp"]["id"]
    fl_id = ext_plugin._site_records["fl"]["id"]
    ext_plugin.host.requests.clear()
    ext_plugin.host.next_response = (200, "{}")

    # 模拟 MoviePilot V3 异步搜索权威帧 _iter_torrent_events：用户仅勾选 PTP 与 FL，未勾选 IPT
    async def _iter_torrent_events(sites, mediainfo):
        return await ext_plugin.async_search_torrents(site={}, keyword="我演洛奇")

    mi = SimpleNamespace(imdb_id="tt32376165", tmdb_id="1287742", en_title="I Play Rocky")
    asyncio.run(_iter_torrent_events(sites=[ptp_id, fl_id], mediainfo=mi))

    requested_urls = [req.url for req, _, _ in ext_plugin.host.requests]
    assert len(requested_urls) == 2
    assert any("passthepopcorn.me" in u and "tt32376165" in u for u in requested_urls)
    assert any("filelist.io" in u and "32376165" in u for u in requested_urls)
    # 未选中的 IPT 绝不能被请求！
    assert all("iptorrents.com" not in u for u in requested_urls)

    # 当调用栈不含 mediainfo 时，中文关键词自动通过 host.lookup_media 转译为 IMDb ID / 英文片名
    ext_plugin.host.requests.clear()
    ext_plugin.host.lookup_media = lambda title="", kind="": {
        "imdb_id": "tt32376165",
        "tmdb_id": "1287742",
        "en_title": "I Play Rocky",
    }
    ext_plugin.search_torrents(site={}, keyword="我演洛奇", sites=[ptp_id])
    assert len(ext_plugin.host.requests) == 1
    assert "tt32376165" in ext_plugin.host.requests[0][0].url
    assert "%E6%88%91%E6%BC%94" not in ext_plugin.host.requests[0][0].url


def test_search_priority_avoids_imdb_for_title_only_sites_and_isolates_stats_cookie():
    q = SearchQuery(keyword="I Play Rocky", imdb_id="tt32376165", tmdb_id="1287742")

    # AR / RED / BlueBird / HD-Space 必须直接使用英文片名，绝不发 tt...
    ar_req = build_request(SITE_MAP["ar"], SiteCredential(api_key="ak"), SITE_MAP["ar"].domain, q)
    assert "I+Play+Rocky" in ar_req.url and "tt32376165" not in ar_req.url

    red_req = build_request(SITE_MAP["red"], SiteCredential(api_key="rk"), SITE_MAP["red"].domain, q)
    assert "I+Play+Rocky" in red_req.url and "tt32376165" not in red_req.url

    bb_req = build_request(SITE_MAP["bluebird"], SiteCredential(cookie="c=1"), SITE_MAP["bluebird"].domain, q)
    assert "I+Play+Rocky" in bb_req.url and "tt32376165" not in bb_req.url

    hds_req = build_request(SITE_MAP["hdspace"], SiteCredential(cookie="c=1"), SITE_MAP["hdspace"].domain, q)
    assert "I+Play+Rocky" in hds_req.url and "tt32376165" not in hds_req.url

    # 即使 PTP 填了统计专用 Cookie，搜索请求仍 100% 走官方 API 且绝不携带 Cookie
    ptp_req = build_request(
        SITE_MAP["ptp"],
        SiteCredential(api_user="u1", api_key="k1", cookie="session=secret"),
        SITE_MAP["ptp"].domain,
        q,
    )
    assert "tt32376165" in ptp_req.url
    assert ptp_req.cookies == ""


def test_userdata_official_api_and_html_parsers():
    from externalindexer.userdata import build_userdata_request, parse_userdata_response

    # BTN 官方 RPC userInfo（JoinDate 为 Unix 时间戳自动转为标准日期）
    btn_req = build_userdata_request(SITE_MAP["btn"], SiteCredential(api_key="bk"), SITE_MAP["btn"].domain)
    assert btn_req.json_body["method"] == "userInfo" and btn_req.cookies == ""
    btn_data = parse_userdata_response(SITE_MAP["btn"], json.dumps({
        "result": {"Username": "demo", "UserID": "99", "Class": "Master", "JoinDate": "1609459200", "Upload": "2147483648", "Download": "1073741824", "Bonus": "50000"}
    }))
    assert btn_data.username == "demo" and btn_data.ratio == 2.0 and btn_data.bonus == 50000.0 and btn_data.join_at.startswith("2021-01-01")

    # IPT 剥离 tTip Profile 标签，用户名不含 Profile 前缀，并支持 /u/<uid> 补充等级与加入时间
    ipt_real = '<a href="/u/1980835" class="tTipWrap uname"><div class="tTip ttop">Profile</div>chdshitou</a> Uploaded: 323 GB Downloaded: 38.4 MB <a href="/mybonus.php">46572.8</a>'
    ipt_data = parse_userdata_response(SITE_MAP["ipt"], ipt_real)
    assert ipt_data.username == "chdshitou" and ipt_data.userid == "1980835" and ipt_data.bonus == 46572.8
    from externalindexer.userdata import parse_ipt_profile_supplement
    parse_ipt_profile_supplement(ipt_data, '<tr><th>Class</th><td>Power User</td></tr><tr><th>Join date</th><td>2022-05-01 12:00:00</td></tr>')
    assert ipt_data.user_level == "Power User" and ipt_data.join_at == "2022-05-01 12:00:00"

    # HDB userdetails 补充解析等级、加入时间与做种体积
    from externalindexer.userdata import ParsedUserData as _PUD, parse_hdb_profile_supplement
    hdb_prof = parse_hdb_profile_supplement(
        _PUD(username="chdshitou", userid="1"),
        '<tr><td class=rowhead>JOIN&nbsp;date</td><td>2021-01-10 18:13:06 (303 weeks ago)</td></tr>'
        '<tr><td class=rowhead>Class</td><td>1080i</td></tr>'
        '<tr><td class=rowhead>Seeding size (total)</td><td>1.5 TiB</td></tr>',
    )
    assert hdb_prof.user_level == "1080i" and hdb_prof.join_at == "2021-01-10 18:13:06" and hdb_prof.seeding_size > 10**12

    # BLU 官方 UNIT3D /api/user
    blu_req = build_userdata_request(SITE_MAP["blu"], SiteCredential(api_key="tok"), SITE_MAP["blu"].domain)
    assert blu_req.url.endswith("/api/user") and blu_req.cookies == ""
    blu_data = parse_userdata_response(SITE_MAP["blu"], json.dumps({
        "username": "blu_user", "group": "Seeder", "uploaded": "10 GiB", "downloaded": "2 GiB", "ratio": "5.0", "seedbonus": "1234.5", "seeding": 12
    }))
    assert blu_data.username == "blu_user" and blu_data.seeding == 12 and blu_data.ratio == 5.0

    # PTP 可选统计 Cookie HTML 解析
    ptp_req = build_userdata_request(SITE_MAP["ptp"], SiteCredential(api_user="u", api_key="k", cookie="session=abc"), SITE_MAP["ptp"].domain)
    assert ptp_req.cookies == "session=abc"
    ptp_html = '<div class="bar"><a href="user.php?id=777">alice</a> Uploaded: 5.5 TiB Downloaded: 1.1 TiB Ratio: 5.00 Points: 120,500 Seeding: 42</div>'
    ptp_data = parse_userdata_response(SITE_MAP["ptp"], ptp_html)
    assert ptp_data.username == "alice" and ptp_data.userid == "777" and ptp_data.ratio == 5.0 and ptp_data.seeding == 42

    # BlueBird 新版 id="pr-me" 个人面板解析（避免误取在线用户列表）
    bb_html = (
        '<div id="pr-onl"><a href="userdetails.php?id=99">lonew</a></div>'
        '<div id="pr-me"><a href="userdetails.php?id=75978">chdshitou</a>'
        '<span class="me-pill"><span>Новичок</span></span>'
        '<div class="bl"><span>Отдано</span><b>1,1&nbsp;ТБ</b></div>'
        '<div class="bl"><span>Скачано</span><b>0&nbsp;Б</b></div>'
        '<a href="mybonus.php"><b>127&nbsp;680</b><span>монет</span></a>'
        '<a href="userdetails.php?id=75978#seeding"><b>5</b><span>раздаёт</span></a></div>'
    )
    bb_data = parse_userdata_response(SITE_MAP["bluebird"], bb_html)
    assert bb_data.username == "chdshitou" and bb_data.userid == "75978"
    assert bb_data.user_level == "Новичок" and bb_data.upload > 10**12 and bb_data.bonus == 127680.0 and bb_data.seeding == 5

    # AR / Gazelle 无限分享率 ratio=-1 归一化为 0.0
    ar_data = parse_userdata_response(SITE_MAP["ar"], json.dumps({
        "status": "success",
        "response": {"username": "chdshitou", "id": 10, "userstats": {"uploaded": 12884901888, "downloaded": 0, "ratio": -1, "class": "Mortal"}}
    }))
    assert ar_data.ratio == 0.0 and ar_data.user_level == "Mortal"

    # HD-F 法语单位 To / Reçu 与千分位分享率
    hdf_html = '<a href="user.php?id=5">chdshitou</a> Envoyé: 151,37 To Reçu: 17,87 To Ratio: 8,47 <a href="bonus.php">50,000</a>'
    hdf_data = parse_userdata_response(SITE_MAP["hdf"], hdf_html)
    assert hdf_data.upload > 150 * 1024**4 and hdf_data.download > 17 * 1024**4 and abs(hdf_data.ratio - 8.47) < 0.05 and hdf_data.bonus == 50000.0

    # HD-T 真实 reelevo navus 模板（含无分号 &#8593/&#8595 实体与 Welcome back 文本）
    hdt_real = (
        '<td class=nav>Welcome back, chdshitou! (<a href=logout.php>Logout</a>)</td>'
        '<td class=nav>Rank: HD Daemon</td><td class=nav>Ratio: 133.97</td>'
        '<td class=hdgreen>&#8593&nbsp;21.831 TiB</td><td class=hdred>&#8595&nbsp;166.87 GiB</td>'
        '<td class=nav>Seeding <a href=usercp.php?uid=210448#actives><span>4</a></span> / Leeching <a href=usercp.php?uid=210448#activel><span>0</a></span></td>'
        '<td class="nav">Bonus Points: <a class="nav" href="seedbonus.php">394182</a></td>'
    )
    hdt_data = parse_userdata_response(SITE_MAP["hdt"], hdt_real)
    assert hdt_data.username == "chdshitou" and hdt_data.userid == "210448" and hdt_data.user_level == "HD Daemon"
    assert hdt_data.seeding == 4 and hdt_data.bonus == 394182.0 and hdt_data.upload > 21 * 1024**4

    # HD-Space 真实 reelevo lista 模板（含 Ratio: --- 与下方干扰数字）
    hds_real = (
        '<table class="lista"><tr><td>Welcome back <span>chdshitou</span> <a href="logout.php">(Logout)</a></td>'
        '<td>Site Free Leech: Not Active</td></tr></table>'
        '<table class="lista"><tr><td>Rank: Members</td><td> UP: 30.09 GB</td><td> DL: 0.00 KB</td>'
        '<td> Ratio: ---</td><td><a href=seedbonus>Bonus: 18,021.10</a></td>'
        '<td><a href="index.php?page=usercp&amp;uid=215264">My Panel</a></td></tr></table>'
        '<div>Required Ratio: 0.89</div>'
    )
    hds_real_data = parse_userdata_response(SITE_MAP["hdspace"], hds_real)
    assert hds_real_data.username == "chdshitou" and hds_real_data.userid == "215264"
    assert hds_real_data.user_level == "Members" and hds_real_data.ratio == 0.0 and hds_real_data.bonus == 18021.10

    # HD-Space 含嵌套 HTML 标签的状态栏也能准确提取 UP/DL/Rank/Bonus
    hds_nested = (
        '<td>Welcome back <font>chdshitou</font></td>'
        '<td>Rank: <b>Members</b></td><td>UP: <font color="green">30.09 GB</font></td>'
        '<td>DL: <font color="red">0.00 KB</font></td><td>Ratio: <b>---</b></td>'
        '<td>Bonus: <a href="seedbonus">18,021.10</a></td><td><a href="index.php?page=usercp&amp;uid=215264">Panel</a></td>'
    )
    hds_nested_data = parse_userdata_response(SITE_MAP["hdspace"], hds_nested)
    assert hds_nested_data.user_level == "Members" and hds_nested_data.upload > 30 * 1024**3 and hds_nested_data.bonus == 18021.10

    # HD-F 走 index.php HTML，且当 <head> 超过 35KB 时仍能穿透到 <body> 的 id="userinfo" 顶栏
    hdf_req = build_userdata_request(SITE_MAP["hdf"], SiteCredential(cookie="session=ok"), SITE_MAP["hdf"].domain)
    assert hdf_req.url.endswith("/index.php")
    hdf_big_head = (
        "<html><head><title>Accueil :: HD-F</title><style>" + ("a{color:#fff}" * 3000) + "</style></head>"
        '<body><div id="userinfo"><a href="user.php?id=5">chdshitou</a> '
        'Uploaded: 151.37 TB Ratio: 8.470,03 <a href="bonus.php">12,345</a></div></body></html>'
    )
    hdf_big_data = parse_userdata_response(SITE_MAP["hdf"], hdf_big_head)
    assert hdf_big_data.username == "chdshitou" and abs(hdf_big_data.ratio - 8470.03) < 0.01 and hdf_big_data.download > 17 * 1024**3

    # RED 自动剥离误贴的 Bearer/token 前缀
    red_req = build_userdata_request(SITE_MAP["red"], SiteCredential(api_key="Bearer abc.123"), SITE_MAP["red"].domain)
    assert red_req.headers["Authorization"] == "abc.123"

    # BHD 图标 class 状态栏（含 badge-user 等级与 /bonus 积分）
    bhd_html = (
        '<div><a href="/users/bhduser">bhduser</a> <span class="badge-user">Pro</span> '
        '<i class="fa fa-arrow-up"></i> 4.0 TiB <i class="fa fa-arrow-down"></i> 0.5 TiB '
        '<a href="/bonus"><i class="fa fa-coins"></i> 98,765</a></div>'
    )
    bhd_data = parse_userdata_response(SITE_MAP["bhd"], bhd_html)
    assert bhd_data.username == "bhduser" and bhd_data.ratio == 8.0 and bhd_data.user_level == "Pro" and bhd_data.bonus == 98765.0

    # HD-F 欧式千分位分享率 8.470,03（及由上传/分享率反推下载量）
    hdf_eu = '<a href="user.php?id=5">chdshitou</a> Uploaded: 151.37 TB Ratio: 8.470,03'
    hdf_eu_data = parse_userdata_response(SITE_MAP["hdf"], hdf_eu)
    assert abs(hdf_eu_data.ratio - 8470.03) < 0.01 and hdf_eu_data.download > 17 * 1024**3

    # HD-Space 与 PTP 用户等级不粘连 Logout / Site / Paranoia Level
    hds_html = '<div><a href="usercp.php">hds</a> Rank: <span>Members</span> <a href="logout.php">Logout</a> Site Freeleech Uploaded: 500 GB Downloaded: 100 GB Ratio: 0.89</div>'
    hds_data = parse_userdata_response(SITE_MAP["hdspace"], hds_html)
    assert hds_data.user_level == "Members" and hds_data.ratio == 5.0

    from externalindexer.userdata import ParsedUserData, parse_ptp_profile_supplement
    ptp_prof = parse_ptp_profile_supplement(
        ParsedUserData(username="alice", userid="777"),
        '<li>Class: Power User</li><li>Paranoia Level: Very Low</li><li>Seeding: 88</li><li>Seeding Size: 2.5 TiB</li>',
    )
    assert ptp_prof.user_level == "Power User" and ptp_prof.seeding == 88 and ptp_prof.seeding_size > 2 * 1024**4


def test_refresh_userdata_blocks_polling_and_keeps_permanent_cache(ext_plugin):
    ext_plugin.init_plugin({
        "enabled": True,
        "enabled_sites": ["btn"],
        "btn_api_key": "bk",
    })
    site = {"id": 101, "name": "BTN", "domain": "broadcasthe.net"}
    ext_plugin.host.requests.clear()
    ext_plugin.host.next_response = (200, json.dumps({
        "result": {"Username": "tester", "UserID": "12", "Class": "Guru", "Upload": "10737418240", "Download": "2147483648", "Bonus": "999"}
    }))

    # 1. 后台定时任务（无缓存时）：严禁发请求，返回 None
    assert ext_plugin.refresh_userdata(site=site, _manual_refresh=False) is None
    assert len(ext_plugin.host.requests) == 0

    # 2. 用户手动点击刷新：发 1 次请求并永久缓存
    first = ext_plugin.refresh_userdata(site=site, _manual_refresh=True)
    assert first is not None and first["username"] == "tester" and first["ratio"] == 5.0
    assert len(ext_plugin.host.requests) == 1

    # 3. 60 秒内再次手抖点击：直接返回防连点缓存，不发请求
    second = ext_plugin.refresh_userdata(site=site, _manual_refresh=True)
    assert second["username"] == "tester" and len(ext_plugin.host.requests) == 1

    # 4. 即使缓存已过 30 天，后台定时任务仍不发请求，直接永久返回上次缓存
    ext_plugin._userdata_cache["btn"]["at"] -= 30 * 86400
    cached_bg = ext_plugin.refresh_userdata(site=site, _manual_refresh=False)
    assert cached_bg is not None and cached_bg["username"] == "tester"
    assert len(ext_plugin.host.requests) == 1

    # 5. 非托管站点交还宿主
    assert ext_plugin.refresh_userdata(site={"id": 9, "domain": "zhuque.in"}, _manual_refresh=True) is None


def test_site_connectivity_and_non_empty_userid_and_clean_form(ext_plugin):
    # 1. 表单不再出现 TL/朱雀 提示
    components, _ = form()
    assert "TL" not in json.dumps(components, ensure_ascii=False) and "朱雀" not in json.dumps(components, ensure_ascii=False)

    # 2. UNIT3D 无 id 字段时自动以 username 兜底 userid，确保 MP V3 正常落库
    from externalindexer.userdata import parse_userdata_response
    blu = parse_userdata_response(SITE_MAP["blu"], json.dumps({"username": "blu_u", "uploaded": "1 GiB", "downloaded": "1 GiB"}))
    assert blu.userid == "blu_u"

    # 3. BTN 连通性测试走官方 API（无需 Cookie），Tier 3 交还宿主
    ext_plugin.init_plugin({"enabled": True, "enabled_sites": ["btn", "ipt"], "btn_api_key": "bk", "ipt_cookie": "c=1"})
    ext_plugin.host.next_response = (200, json.dumps({
        "result": {"Username": "btn_u", "UserID": "7", "Class": "Master", "Upload": "100", "Download": "50"}
    }))
    res = ext_plugin.test_site(site={"id": 101, "domain": "broadcasthe.net"})
    assert res["supported"] is True and res["success"] is True and res["cookie_verified"] is False
    assert ext_plugin.test_site(site={"id": 102, "domain": "iptorrents.com"}) is None
