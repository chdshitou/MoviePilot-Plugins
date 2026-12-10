"""验证作品合并、跨站评分及代表版本选择的业务行为。"""
from dataclasses import asdict
from datetime import timezone

import pytest

from hotresourcedigest.core import Config, normalize, rank, timestamp

NOW = 1_800_000_000


def test_combined_deduplicates_across_sites_and_separates_seasons(resource):
    rows = [resource(), resource("two", site=2),
        resource("tv1", kind="tv", media_id="9", season=1),
        resource("tv2", kind="tv", media_id="9", season=2)]
    boards = rank(rows, Config(sites=[1, 2]), NOW)
    assert len(boards) == 2
    assert len(boards[0]["entries"]) == 1
    assert boards[0]["entries"][0]["version_count"] == 2
    assert len(boards[1]["entries"]) == 2


def test_site_mode_keeps_each_site(resource):
    boards = rank([resource(), resource("b", site=2)], Config(sites=[1, 2], scope="site"), NOW)
    assert len(boards) == 4
    assert [len(b["entries"]) for b in boards] == [1, 0, 1, 0]


def test_preferred_version_does_not_lower_work_rank(resource):
    hot = resource("hot", peers=500, resolution="1080p")
    preferred = resource("preferred", peers=1, resolution="2160p", site=2)
    other = resource("other", media_id="456", peers=100)
    cfg = Config(sites=[1, 2], weights=dict(peers=100, seeders=0, grabs=0, freshness=0), preferences=["resolution"])
    entries = rank([hot, preferred, other], cfg, NOW)[0]["entries"]
    assert entries[0]["selected"]["id"] == "preferred"
    assert entries[0]["selected"]["media_id"] == "123"
    assert "score" not in str(entries)


def test_defaults_choose_highest_activity(resource):
    rows = [resource("cold", peers=1, seeders=1, grabs=1), resource("hot", peers=400, seeders=500, grabs=600)]
    assert rank(rows, Config(sites=[1]), NOW)[0]["entries"][0]["selected"]["id"] == "hot"


def test_global_pool_compares_absolute_counts_not_site_percentiles(resource):
    rows = [resource("large", site=1, peers=1000), resource("small", site=2, peers=10, media_id="2")]
    cfg = Config(sites=[1, 2], weights=dict(peers=1, seeders=0, grabs=0, freshness=0))
    assert rank(rows, cfg, NOW)[0]["entries"][0]["selected"]["id"] == "large"


def test_missing_metrics_degrade_the_whole_pool(resource):
    rows = [resource("a", peers=None, published=NOW - 10), resource("b", peers=1000, media_id="2", published=NOW - 7200)]
    cfg = Config(sites=[1], weights=dict(peers=50, seeders=0, grabs=0, freshness=50))
    board = rank(rows, cfg, NOW)[0]
    assert board["metrics"] == ["freshness"]
    assert board["entries"][0]["selected"]["id"] == "a"


def test_rss_falls_back_to_newest_when_all_configured_metrics_are_missing(resource):
    rows = [resource("old", peers=None, published=NOW - 7200),
            resource("new", peers=None, media_id="456", published=NOW - 60)]
    cfg = Config(sites=[1], weights=dict(peers=1, seeders=0, grabs=0, freshness=0))
    board = rank(rows, cfg, NOW)[0]
    assert board["metrics"] == ["freshness"]
    assert board["entries"][0]["selected"]["id"] == "new"


def test_window_site_filter_limit_and_invalid_dates(resource):
    rows = [resource(), resource("old", media_id="2", published=NOW - 100000),
            resource("future", media_id="3", published=NOW + 100000),
            resource("missing", media_id="4", published=None), resource("unselected", site=9, media_id="5")]
    cfg = Config(sites=[1], movie_limit=1)
    assert len(rank(rows, cfg, NOW)[0]["entries"]) == 1
    assert not rank(rows, Config(sites=[]), NOW)[0]["entries"]


def test_unidentified_resources_do_not_merge_on_similar_titles(resource):
    rows = [resource("a", source="", media_id=""), resource("b", source="", media_id="")]
    assert len(rank(rows, Config(sites=[1]), NOW)[0]["entries"]) == 2


def test_preferences_apply_lexicographically_and_keep_labels_coherent(resource):
    cfg = Config(sites=[1, 2], preferences=["subtitle", "resolution", "site"],
        orders=dict(subtitle=["中字"], resolution=["2160p", "1080p"], site=["站点 B"]))
    rows = [resource("a", subtitle="", resolution="2160p"),
            resource("b", subtitle="中字", resolution="1080p", site=2, site_name="站点 B", group="GroupB")]
    selected = rank(rows, cfg, NOW)[0]["entries"][0]["selected"]
    assert selected["id"] == "b"
    assert selected["labels"] == "WEB-DL｜1080p｜中字｜GroupB｜站点 B"


def test_normalize_uses_host_metadata_and_does_not_mislabel_description():
    context = dict(torrent_info=dict(site=1, title="Example", description="剧情介绍，不是字幕", seeders=0,
        peers=0, grabs=0, pubdate="2026-11-30 20:00:00", labels=["内嵌中字"],
        page_url="https://pt.example/details.php?id=12&passkey=SECRET", enclosure="PRIVATE"),
        media_info=dict(type="电影", title="示例", tmdb_id=123),
        meta_info=dict(resource_type="WEB-DL", resource_pix="2160p", resource_effect="HDR10", resource_team="Test"))
    r = normalize(context, "pt.example", "rss", NOW, timezone.utc)
    assert r.subtitle == "内嵌中字"
    assert r.seeders is None and r.peers is None
    assert r.source == "themoviedb" and r.media_id == "123"
    assert "SECRET" not in str(asdict(r)) and "PRIVATE" not in str(asdict(r))


@pytest.mark.parametrize("bad", [{"weight_peers": -1}, {"weights": dict.fromkeys(("peers", "seeders", "grabs", "freshness"), 0)},
    {"window_hours": 0}, {"preferences": "unknown"}, {"metrics_disabled": '{"1":"grabs"}'}, {"enabled": "false"}])
def test_invalid_config_is_rejected(bad):
    with pytest.raises((ValueError, TypeError)):
        Config.parse(bad)


def test_long_windows_expand_retention_and_form_parses():
    cfg = Config.parse(dict(window_hours=240, retention_days=1, preferences="subtitle,resolution,activity",
        order_subtitle="中英,中字", sites=["2", 1, 2], metrics_disabled='{"1":["grabs"]}'))
    assert cfg.retention_days == 10 and cfg.sites == [1, 2]
    assert cfg.orders["subtitle"] == ["中英", "中字"]
    assert timestamp("bad") is None


def test_year_decay_demotes_old_remasters_below_new_releases(resource):
    old_movie = resource("old", media_id="old1", year="1998", peers=120, seeders=120, grabs=100, rating=7.2)
    new_movie = resource("new", media_id="new1", year="2026", peers=80, seeders=80, grabs=60, rating=7.5)
    entries = rank([old_movie, new_movie], Config(sites=[1]), NOW)[0]["entries"]
    assert entries[0]["selected"]["id"] == "new"
    assert entries[1]["selected"]["id"] == "old"


def test_classic_4k_remaster_gets_badge_and_cross_site_boost_works(resource):
    classic = resource("classic", media_id="c1", year="1999", resolution="2160p", effect="HDR10", rating=8.8)
    multi_a = resource("m1", media_id="m1", site=1, year="2026", peers=50, seeders=50, grabs=50)
    multi_b = resource("m2", media_id="m1", site=2, site_name="站点 B", year="2026", peers=40, seeders=40, grabs=40)
    multi_c = resource("m3", media_id="m1", site=3, site_name="站点 C", year="2026", peers=30, seeders=30, grabs=30)
    single = resource("s1", media_id="s1", site=1, year="2026", peers=60, seeders=60, grabs=60)
    entries = rank([classic, multi_a, multi_b, multi_c, single], Config(sites=[1, 2, 3]), NOW)[0]["entries"]
    assert entries[0]["selected"]["media_id"] == "m1"
    assert entries[0]["site_count"] == 3 and entries[0]["badge"] == "3站热种"
    classic_entry = next(e for e in entries if e["selected"]["media_id"] == "c1")
    assert classic_entry["badge"] == "经典洗版"


def test_min_rating_and_min_sites_filters(resource):
    low = resource("low", media_id="low", site=1, rating=4.5)
    high_single = resource("hs", media_id="hs", site=1, rating=8.2)
    high_multi_1 = resource("hm1", media_id="hm", site=1, rating=8.0)
    high_multi_2 = resource("hm2", media_id="hm", site=2, rating=8.0)
    cfg = Config(sites=[1, 2], min_rating=6.0, min_sites=2)
    entries = rank([low, high_single, high_multi_1, high_multi_2], cfg, NOW)[0]["entries"]
    assert len(entries) == 1 and entries[0]["selected"]["media_id"] == "hm"


def test_rank_presets_and_relative_poster_path():
    cfg = Config.parse(dict(preset="rating", sites=[1]))
    assert cfg.rating_weight == 45.0 and cfg.weights["peers"] == 20.0
    context = dict(
        torrent_info=dict(site=1, title="Test 2026", pubdate="2026-11-30 20:00:00", seeders=10, peers=5, grabs=3),
        media_info=dict(type="电影", title="测试片", tmdb_id=99, poster_path="/abc123.jpg", vote_average=8.3),
        meta_info=dict(resource_type="WEB-DL", resource_pix="2160p"),
    )
    r = normalize(context, "pt.example", "spider", NOW, timezone.utc, image_domain="image.tmdb.org")
    assert r.poster == "https://image.tmdb.org/t/p/w500/abc123.jpg"
    assert r.rating == 8.3
