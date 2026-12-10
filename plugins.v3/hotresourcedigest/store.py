"""插件自有 SQLite 快照、榜单归档和执行状态。"""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .core import Resource


class Store:
    """每次操作使用短连接及事务，不接触宿主数据库。"""

    def __init__(self, path: Path):
        """创建插件目录与独立数据表。"""
        path.mkdir(parents=True, exist_ok=True)
        self.path = path / "hotrank.sqlite3"
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS resources (id TEXT PRIMARY KEY, published REAL, observed REAL, body TEXT);
                CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, expires REAL, body TEXT);
                CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, body TEXT);
                CREATE TABLE IF NOT EXISTS subscriptions (work TEXT PRIMARY KEY, body TEXT);
            """)
            db.execute("INSERT OR IGNORE INTO state VALUES ('secret', ?)", (json.dumps(secrets.token_hex(32)),))

    @contextmanager
    def connection(self):
        """提供提交成功、异常回滚并始终关闭的连接。"""
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_resources(self, resources: list[Resource], now: float, days: int) -> None:
        """按资源键更新快照，并对旧资源和容量执行有界清理。"""
        with self.connection() as db:
            for resource in resources:
                old = db.execute("SELECT body FROM resources WHERE id=?", (resource.id,)).fetchone()
                if old:
                    previous = json.loads(old[0])
                    # 同一资源 RSS 快照不能抹掉已有 spider 人数与媒体评分。
                    for field in ("seeders", "peers", "grabs", "rating", "popularity", "vote_count"):
                        if getattr(resource, field) is None and previous.get(field) is not None:
                            setattr(resource, field, previous[field])
                db.execute("INSERT OR REPLACE INTO resources VALUES (?,?,?,?)", (
                    resource.id, resource.published, resource.observed, json.dumps(asdict(resource), ensure_ascii=False)))
            db.execute("DELETE FROM resources WHERE COALESCE(published, observed) < ?", (now - days * 86400,))
            db.execute("DELETE FROM resources WHERE id NOT IN (SELECT id FROM resources ORDER BY observed DESC, id LIMIT 50000)")
            db.execute("DELETE FROM batches WHERE expires < ?", (now,))
            db.execute("DELETE FROM state WHERE (key LIKE 'scheduled:%' OR key LIKE 'manual:%') "
                       "AND key NOT IN (SELECT key FROM state WHERE key LIKE 'scheduled:%' OR key LIKE 'manual:%' "
                       "ORDER BY rowid DESC LIMIT 2000)")

    def resources(self) -> list[Resource]:
        """读取规范化快照，不读取宿主缓存文件；兼容历史字段集合。"""
        allowed = set(Resource.__dataclass_fields__)
        with self.connection() as db:
            return [Resource(**{k: v for k, v in json.loads(row[0]).items() if k in allowed})
                    for row in db.execute("SELECT body FROM resources")]

    def put(self, key: str, body) -> None:
        """事务保存插件运行状态。"""
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(body, ensure_ascii=False)))

    def get(self, key: str, default=None):
        """读取插件状态或返回默认值。"""
        with self.connection() as db:
            row = db.execute("SELECT body FROM state WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def save_batch(self, body: dict) -> None:
        """归档当前通知对应的完整榜单，避免排名变化导致操作错片。"""
        with self.connection() as db:
            db.execute("INSERT INTO batches VALUES (?,?,?)", (body["id"], body["expires"], json.dumps(body, ensure_ascii=False)))

    def batch(self, batch_id: str, now: float) -> dict:
        """只返回尚未过期的归档。"""
        with self.connection() as db:
            row = db.execute("SELECT body FROM batches WHERE id=? AND expires>=?", (batch_id, now)).fetchone()
            if not row:
                raise LookupError("榜单不存在或已过期，请打开最新一期榜单")
            return json.loads(row[0])

    def subscription(self, work: str, result=None):
        """持久化订阅尝试；真实订阅存在性仍由宿主确认。"""
        with self.connection() as db:
            if result is not None:
                db.execute("INSERT OR REPLACE INTO subscriptions VALUES (?,?)", (work, json.dumps(result, ensure_ascii=False)))
            row = db.execute("SELECT body FROM subscriptions WHERE work=?", (work,)).fetchone()
            return json.loads(row[0]) if row else None
