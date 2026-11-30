"""只读取官方发布源码，检查插件依赖的接口合同；不代表完整宿主运行验收。"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

FILES = {
    "sdk_base": "app/sdk/plugin/base.py", "legacy_base": "app/plugins/__init__.py",
    "queries": "app/sdk/queries.py", "types": "app/schemas/types.py",
    "routes": "app/adapters/web/plugin/routes.py", "auth": "app/api/dependencies/auth.py",
    "torrents": "app/chain/torrents.py", "create": "app/chain/subscribe/create.py",
    "recognition": "app/chain/_recognition.py", "message": "app/schemas/message.py",
}


def fetch(job):
    """读取并缓存公开源码，对临时网络错误有限重试。"""
    tag, key, relative, cache = job
    path = cache / tag / relative
    if path.exists():
        return tag, key, path.read_text()
    url = f"https://raw.githubusercontent.com/jxxghp/MoviePilot/{tag}/{relative}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                text = response.read().decode()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            return tag, key, text
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return tag, key, ""
            if attempt == 2:
                return tag, key, f"FETCH_ERROR:{error.code}"
        except OSError as error:
            if attempt == 2:
                return tag, key, f"FETCH_ERROR:{type(error).__name__}"
        time.sleep(.5)


def inspect_contract(sources):
    """检查确实使用的公开方法和必要路由能力。"""
    base = sources.get("sdk_base") or sources.get("legacy_base", "")
    checks = dict(
        plugin_base="class _PluginBase" in base,
        plugin_post_message="def post_message(" in base,
        plugin_data_path="def get_data_path(" in base,
        cache_read="def get_torrents(" in sources["torrents"],
        subscription_query="def list_subscriptions(" in sources["queries"],
        subscription_create=bool(re.search(r"def add\([\s\S]*?media_source:[\s\S]*?media_id:", sources["create"])),
        identity_recognition="media_source:" in sources["recognition"] and "media_id:" in sources["recognition"],
        anonymous_signed_read="allow_anonymous" in sources["routes"],
        bearer_route='"bear"' in sources["routes"],
        current_admin_dependency="def get_current_active_superuser(" in sources["auth"],
        callback_event="MessageAction" in sources["types"],
        native_buttons="buttons:" in sources["message"],
    )
    return checks


def main():
    """生成明确标注为源码合同检查的版本报告。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tags", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("/private/tmp/hotrank-upstream-audit"))
    parser.add_argument("--output", type=Path, default=Path("docs/compatibility-source-audit.json"))
    args = parser.parse_args()
    tags = [r["name"] for r in json.loads(args.tags.read_text()) if re.fullmatch(r"v3\.\d+\.\d+(?:-\d+)?", r["name"])]
    sources = {tag: {} for tag in tags}
    jobs = [(tag, key, relative, args.cache) for tag in tags for key, relative in FILES.items()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for tag, key, text in pool.map(fetch, jobs):
            sources[tag][key] = text
    versions = [dict(version=tag, checks=inspect_contract(sources[tag]),
                     network_errors=[k for k, text in sources[tag].items() if text.startswith("FETCH_ERROR:")]) for tag in tags]
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(), kind="upstream_source_contract_only",
        runtime_tested=False, warning="源码检查不能证明完整宿主启动、真实通知送达或未来 V3 版本兼容。", versions=versions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for row in versions:
        failed = [key for key, passed in row["checks"].items() if not passed]
        print(row["version"], "OK" if not failed and not row["network_errors"] else f"REVIEW {failed} {row['network_errors']}")


if __name__ == "__main__":
    main()
