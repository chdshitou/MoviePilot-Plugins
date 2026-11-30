"""隔离插件包与宿主依赖，测试不会连接用户的 MoviePilot。"""
import logging
import sys
import types
from enum import Enum
from pathlib import Path

import pytest
from fastapi import Header, HTTPException

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "plugins.v3" / "hotresourcedigest"
module = types.ModuleType("hotresourcedigest")
module.__path__ = [str(PACKAGE)]
sys.modules["hotresourcedigest"] = module


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """提供拒绝未认证请求的宿主边界，以及可观察的通知和订阅。"""
    import hotresourcedigest.core as core

    class PluginBase:
        """测试用最小插件公开契约。"""
        def __init__(self):
            self.messages = []

        def get_data_path(self):
            return tmp_path

        def post_message(self, **kwargs):
            self.messages.append(kwargs)

    class EventType(Enum):
        """宿主插件消息事件。"""
        MessageAction = "message.action"

    class MediaType(Enum):
        """测试用媒体类型。"""
        MOVIE = "电影"
        TV = "电视剧"

    class MessageType(Enum):
        """测试用插件通知类型。"""
        Plugin = "插件"

    class Channel(Enum):
        """模拟可交互与单向渠道。"""
        Telegram = "Telegram"
        Wechat = "微信"

    class EventManager:
        """事件装饰器不启动后台线程。"""
        def register(self, event):
            return lambda func: func

    def require_admin(authorization: str = Header(default="")):
        """测试真实 HTTP 认证边界，避免把只读票据当管理员凭据。"""
        if authorization != "Bearer admin-test":
            raise HTTPException(status_code=401, detail="未登录")
        return types.SimpleNamespace(name="admin")

    class Host:
        """测试期间不访问真实站点、通知服务或宿主数据库。"""
        def __init__(self):
            self.cache = {}
            self.subscriptions = {}
            self.calls = []

        def sites(self):
            return [dict(id=1, name="站点 A"), dict(id=2, name="站点 B")]

        def caches(self, mode):
            return [("spider", self.cache)]

        def base_url(self):
            return "https://mp.example.test"

        def details(self, resource):
            return dict(overview="用于本地测试的示例剧情简介", actors=["示例演员"])

        def download_image(self, url):
            raise AssertionError("测试不允许联网")

        def subscribe(self, resource):
            self.calls.append(resource["id"])
            if not resource["source"] or (resource["kind"] == "tv" and resource["season"] is None):
                return dict(status="skipped", message="身份或季号不明确")
            key = core.Resource(**{k: v for k, v in resource.items() if k in core.Resource.__dataclass_fields__}).work_id
            if key in self.subscriptions:
                return dict(status="existing", id=1, message="已订阅")
            self.subscriptions[key] = resource
            return dict(status="created", id=len(self.subscriptions), message="订阅成功")

        def capabilities(self):
            return dict(cache=True, channels=[c.value for c in Channel])

    compat = types.ModuleType("hotresourcedigest.compat")
    for name, item in dict(Host=Host, PluginBase=PluginBase, EventType=EventType, MediaType=MediaType,
        MessageType=MessageType, NotificationChannel=Channel, eventmanager=EventManager(),
        logger=logging.getLogger("hotrank-test"), require_admin=require_admin,
        settings=types.SimpleNamespace(TZ="Asia/Shanghai", API_V1_STR="/api/v1")).items():
        setattr(compat, name, item)
    monkeypatch.setitem(sys.modules, "hotresourcedigest.compat", compat)
    sys.modules.pop("hotresourcedigest.plugin", None)
    import hotresourcedigest.plugin as entry
    p = entry.HotResourceDigest()
    p.init_plugin(dict(enabled=True, sites=[1, 2]))
    yield p
    p.stop_service()
    sys.modules.pop("hotresourcedigest.plugin", None)


@pytest.fixture
def resource():
    """生成有明确身份及发布时间的独立资源。"""
    from hotresourcedigest.core import Resource
    def make(id="one", **kwargs):
        values = dict(id=id, site=1, site_name="站点 A", kind="movie", title="示例电影",
            resource_title="Example Movie WEB-DL", year="2026", source="themoviedb", media_id="123",
            published=1_800_000_000 - 3600, observed=1_800_000_000, seeders=100, peers=20, grabs=30,
            quality="WEB-DL", resolution="1080p")
        values.update(kwargs)
        return Resource(**values)
    return make
