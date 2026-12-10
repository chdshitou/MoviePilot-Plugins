"""验证图文推送、鉴权、过期链接、预览和订阅幂等。"""
import json
import functools
import time
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from hotresourcedigest.security import public_image_url, sign, verify
from hotresourcedigest.store import Store


def client_for(plugin):
    """按实际插件路由声明建立隔离 FastAPI 应用。"""
    app = FastAPI()
    for route in plugin.get_api():
        route = dict(route)
        route.pop("auth", None)
        route.pop("allow_anonymous", None)
        route["path"] = plugin.api_path() + route["path"]
        app.add_api_route(**route)
    return TestClient(app)


def batch_for(plugin, resource):
    """写入当前时间的示例资源，仅用于隔离测试。"""
    now = time.time()
    plugin.store.save_resources([resource(published=now - 3600)], now, 7)
    return plugin.build_batch()


def test_read_tickets_are_scoped_and_expire():
    ticket = sign("secret", "a", 100)
    assert verify("secret", "a", ticket, 99)
    assert not verify("secret", "b", ticket, 99)
    assert not verify("secret", "a", ticket, 101)
    assert not verify("secret", "a", ticket + "bad", 99)
    assert not public_image_url("http://127.0.0.1/a")
    assert not public_image_url("https://image.tmdb.org.evil.test/a")
    assert public_image_url("https://image.tmdb.org/t/p/w500/test.jpg")


def test_store_upserts_without_adding_counters_and_prunes(tmp_path, resource):
    store = Store(tmp_path)
    store.save_resources([resource(peers=20)], 1_800_000_000, 7)
    store.save_resources([resource(peers=21)], 1_800_000_000, 7)
    assert len(store.resources()) == 1 and store.resources()[0].peers == 21
    store.save_resources([], 1_800_000_000 + 8 * 86400, 7)
    assert not store.resources()


def test_http_read_does_not_subscribe_and_post_requires_login(plugin, resource):
    batch = batch_for(plugin, resource)
    client = client_for(plugin)
    work = batch["boards"][0]["entries"][0]["work_id"]
    data = dict(batch=batch["id"], token=plugin.ticket(batch), work=work)
    response = client.get(plugin.api_path() + "/view", params={**data, "action": "subscribe"})
    assert response.status_code == 200 and "确认订阅" in response.text
    assert not plugin.host.calls
    assert client.post(plugin.api_path() + "/subscribe", json=data).status_code == 401
    response = client.post(plugin.api_path() + "/subscribe", json=data, headers={"Authorization": "Bearer admin-test"})
    assert response.status_code == 200 and response.json()["status"] == "created"
    again = client.post(plugin.api_path() + "/subscribe", json=data, headers={"Authorization": "Bearer admin-test"})
    assert again.json()["status"] == "existing" and len(plugin.host.subscriptions) == 1
    assert client.get(plugin.api_path() + "/subscribe", params=data).status_code == 405


def test_invalid_tickets_and_unknown_work_are_rejected(plugin, resource):
    batch = batch_for(plugin, resource)
    client = client_for(plugin)
    assert client.get(plugin.api_path() + "/view", params=dict(batch=batch["id"], token="bad")).status_code == 403
    assert client.get(plugin.api_path() + "/view", params=dict(batch=batch["id"], token=plugin.ticket(batch), work="bad")).status_code == 404
    assert client.get(plugin.api_path() + "/image", params=dict(batch=batch["id"], token=plugin.ticket(batch), asset="../secret")).status_code == 404


def test_preview_has_no_notification_or_subscription_side_effects(plugin, resource):
    batch_for(plugin, resource)
    plugin.cfg.auto_subscribe = True
    response = client_for(plugin).post(plugin.api_path() + "/preview", headers={"Authorization": "Bearer admin-test"})
    assert response.status_code == 200
    assert not plugin.messages and not plugin.host.calls
    assert "score" not in response.text


def test_push_submits_collage_and_has_fixed_identity_links(plugin, resource):
    batch_for(plugin, resource)
    result = plugin.push("scheduled:test")
    assert result["status"] == "submitted" and len(plugin.messages) == 1
    message = plugin.messages[0]
    assert "活跃度" not in message["text"] and "score" not in message["text"]
    assert "1080p" in message["text"] and "示例电影(2026)" in message["text"]
    assert len(message["text"].encode("utf-8")) < 500
    assert "token=" in message["image"] and "apikey" not in message["image"]
    batch = plugin.store.batch(result["batch"], time.time())
    file = plugin.get_data_path() / "collages" / batch["assets"][0]
    with Image.open(file) as collage:
        assert collage.width == 1175 and collage.height == 500
    assert "https://" not in message["text"]
    assert "token=" in message["link"]
    assert plugin.push("scheduled:test")["status"] == "duplicate"
    assert len(plugin.messages) == 1


def test_max_messages_limits_output_and_merges_when_set_to_one(plugin, resource):
    now = time.time()
    rows = [
        resource("m1", kind="movie", media_id="m1", published=now - 600),
        resource("m2", kind="movie", media_id="m2", published=now - 500),
        resource("t1", kind="tv", media_id="t1", season=1, published=now - 400),
        resource("t2", kind="tv", media_id="t2", season=1, published=now - 300),
    ]
    plugin.store.save_resources(rows, now, 7)
    plugin.cfg.max_messages = 1
    plugin.cfg.page_size = 4
    result = plugin.push("scheduled:single")
    assert result["status"] == "submitted" and len(plugin.messages) == 1
    assert "今日影视热榜精选" in plugin.messages[0]["title"]
    assert "https://" not in plugin.messages[0]["text"]


def test_hide_existing_filters_library_and_subscribed(plugin, resource):
    now = time.time()
    rows = [
        resource("keep", media_id="100", published=now - 600),
        resource("skip", media_id="200", published=now - 500),
    ]
    plugin.store.save_resources(rows, now, 7)
    plugin.host.media_status = lambda r: "library" if r["media_id"] == "200" else ""
    plugin.cfg.hide_existing = True
    batch = plugin.build_batch()
    entries = batch["boards"][0]["entries"]
    assert len(entries) == 1 and entries[0]["selected"]["media_id"] == "100"


def test_compact_message_stays_under_wechat_limit_for_five_entries(plugin, resource):
    now = time.time()
    rows = [
        resource(f"m{i}", media_id=f"m{i}", title=f"超级热门大片第{i}部副标题很长", year="2026",
                 resolution="2160p", effect="HDR10 DoVi", subtitle="中字", rating=8.2, published=now - i * 60)
        for i in range(1, 6)
    ]
    plugin.store.save_resources(rows, now, 7)
    plugin.push("scheduled:five")
    text = plugin.messages[0]["text"]
    assert len(text.encode("utf-8")) < 460
    assert "3站热种" not in text
    assert "4K DoVi 中字" in text


def test_onlyonce_triggers_immediate_push_and_resets_flag(plugin, resource):
    now = time.time()
    plugin.store.save_resources([resource(published=now - 300)], now, 7)
    saved = {}
    plugin.update_config = lambda cfg: saved.update(cfg)
    plugin.init_plugin(dict(enabled=True, onlyonce=True, sites=[1, 2]))
    for _ in range(50):
        if plugin.messages:
            break
        time.sleep(0.02)
    assert len(plugin.messages) == 1
    assert saved.get("onlyonce") is False
    assert plugin.cfg.onlyonce is False


def test_push_failure_is_not_recorded_as_delivered_or_retried(plugin, resource):
    batch_for(plugin, resource)
    def fail(**kwargs):
        raise RuntimeError("simulated channel failure")
    plugin.post_message = fail
    with pytest.raises(RuntimeError):
        plugin.push("scheduled:failure")
    assert plugin.store.get("scheduled:failure")["status"] == "failed_or_uncertain"
    assert plugin.push("scheduled:failure")["status"] == "duplicate"


def test_auto_subscribe_is_deduplicated_and_bounded(plugin, resource):
    now = time.time()
    rows = [resource(str(i), media_id=str(i), published=now - 60) for i in range(8)]
    rows.append(resource("other-site", media_id="0", site=2, published=now - 60))
    plugin.store.save_resources(rows, now, 7)
    plugin.cfg.scope = "site"
    plugin.cfg.auto_limit = 2
    plugin.cfg.auto_top = 8
    result = plugin.auto_subscribe(plugin.build_batch())
    assert sum(x["status"] == "created" for x in result) == 2
    assert len(plugin.host.subscriptions) == 2


def test_callbacks_require_explicit_channel_user_pair(plugin, resource):
    batch = batch_for(plugin, resource)
    work = batch["boards"][0]["entries"][0]["work_id"]
    data = dict(plugin_id="HotResourceDigest", text=f"s|{batch['id']}|{work}", channel="Telegram", userid="123")
    plugin.on_message(types.SimpleNamespace(event_data=data))
    assert not plugin.host.calls
    plugin.cfg.callback_users = ["Telegram:123"]
    plugin.on_message(types.SimpleNamespace(event_data=data))
    assert len(plugin.host.calls) == 1
    assert plugin.messages[-1]["text"] == "订阅成功"
    # 同一个数字 ID 不能跨渠道复用授权。
    plugin.on_message(types.SimpleNamespace(event_data={**data, "channel": "微信"}))
    assert len(plugin.host.calls) == 1


def test_callback_payload_fits_telegram_limit(plugin, resource):
    batch = batch_for(plugin, resource)
    plugin.cfg.callback_users = ["Telegram:123"]
    _, buttons = plugin.message(batch, batch["boards"][0]["entries"])
    assert max(len(b["callback_data"].encode()) for row in buttons for b in row) <= 64


def test_untrusted_title_is_not_executable_html(plugin, resource):
    batch = batch_for(plugin, lambda **kw: resource(title='</script><script>alert(1)</script>', **kw))
    response = client_for(plugin).get(plugin.api_path() + "/view", params=dict(batch=batch["id"], token=plugin.ticket(batch)))
    assert response.status_code == 200
    assert "</script><script>alert(1)</script>" not in response.text
    assert "frame-ancestors 'self'" in response.headers["content-security-policy"]


def test_host_logging_wrapper_can_register_typed_post_endpoint(plugin, resource):
    """较新宿主会跨模块包装端点，不能留下依赖插件 globals 的类型字符串。"""
    batch = batch_for(plugin, resource)
    namespace = {"functools": functools, "origin": plugin.api_subscribe}
    exec("@functools.wraps(origin)\ndef wrapped(*args, **kwargs):\n    return origin(*args, **kwargs)", namespace)
    app = FastAPI()
    app.add_api_route("/subscribe", namespace["wrapped"], methods=["POST"])
    response = TestClient(app).post("/subscribe", json=dict(batch=batch["id"], token=plugin.ticket(batch),
        work=batch["boards"][0]["entries"][0]["work_id"]), headers={"Authorization": "Bearer admin-test"})
    assert response.status_code == 200 and response.json()["status"] == "created"
