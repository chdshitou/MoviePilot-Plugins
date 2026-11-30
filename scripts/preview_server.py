"""仅本地验证页面与交互，使用明确标注的示例数据，不连接 MoviePilot。"""
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


def main():
    """运行隔离开发服务器；所有订阅和通知均为内存模拟。"""
    import uvicorn
    import conftest
    from fastapi import FastAPI, Form, HTTPException
    from fastapi.responses import RedirectResponse
    from pytest import MonkeyPatch
    from hotresourcedigest.core import Resource

    temporary = tempfile.TemporaryDirectory(prefix="hotrank-preview-")
    monkeypatch = MonkeyPatch()
    fixture = conftest.plugin.__wrapped__(Path(temporary.name), monkeypatch)
    plugin = next(fixture)
    now = time.time()
    data = [Resource(id=f"demo-{i}", site=1, site_name="示例站点", kind="movie" if i < 3 else "tv",
        title=f"示例{'电影' if i < 3 else '剧集'} {i + 1}", resource_title=f"Preview {i + 1} WEB-DL 2160p",
        source="themoviedb", media_id=str(i + 100), year="2026", season=None if i < 3 else 2,
        published=now - 600 * (i + 1), observed=now, peers=20, seeders=80, grabs=10,
        quality="WEB-DL", resolution="2160p", effect="HDR10", subtitle="内嵌中字", group="示例制作组",
        overview="这是本地页面验证使用的示例内容，不是真实影片资料。") for i in range(5)]
    plugin.store.save_resources(data, now, 7)
    batch = plugin.build_batch()
    app = FastAPI()
    for route in plugin.get_api():
        route = dict(route)
        route.pop("auth", None)
        route.pop("allow_anonymous", None)
        route["path"] = plugin.api_path() + route["path"]
        app.add_api_route(**route)

    @app.get("/")
    def index():
        """将本地入口定向到示例榜单。"""
        return RedirectResponse(plugin.link(batch).replace(plugin.base_url(), ""))

    @app.post("/api/v1/login/access-token")
    def login(username: str = Form(), password: str = Form()):
        """仅接受页面测试专用账号，不是 MoviePilot 账号。"""
        if username != "demo" or password != "demo":
            raise HTTPException(status_code=401, detail="本地测试账号为 demo / demo")
        return dict(access_token="admin-test", super_user=True)

    try:
        uvicorn.run(app, host="127.0.0.1", port=8765)
    finally:
        plugin.stop_service()
        monkeypatch.undo()
        temporary.cleanup()


if __name__ == "__main__":
    main()
