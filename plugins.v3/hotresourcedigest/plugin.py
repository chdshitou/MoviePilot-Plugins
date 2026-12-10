"""资源榜单插件的生命周期、通知与 HTTP/消息交互入口。"""
import hashlib
import json
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import web
from .compat import (EventType, Host, MessageType, NotificationChannel, PluginBase, eventmanager,
                     logger, require_admin, settings)
from .core import Config, normalize, rank, value
from .forms import form
from .poster import PosterMaker
from .security import sign, verify
from .store import Store


class SubscribeRequest(BaseModel):
    """显式 POST 的订阅请求；只读票据不能替代管理员认证。"""
    batch: str = Field(min_length=1, max_length=40)
    work: str = Field(min_length=1, max_length=40)
    token: str = Field(min_length=1, max_length=150)


class HotResourceDigest(PluginBase):
    """只消费系统缓存的综合或分站热门作品图文榜单。"""
    plugin_name = "资源榜单"
    plugin_desc = "复用站点缓存生成作品榜，支持版本优选、海报拼图、详情与订阅。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.2.1"
    plugin_author = "chdshitou"
    author_url = "https://github.com/chdshitou"
    plugin_config_prefix = "hotresourcedigest_"
    plugin_order = 30
    auth_level = 1

    def __init__(self):
        """初始化互斥锁；宿主启动后才访问配置和插件数据目录。"""
        super().__init__()
        self.cfg = Config()
        self.host = Host()
        self.store = None
        self.error = ""
        self._run_lock = threading.Lock()
        self._sample_lock = threading.Lock()
        self._subscribe_lock = threading.Lock()
        self._stopped = True
        self.timezone = ZoneInfo(str(getattr(settings, "TZ", "Asia/Shanghai")))

    def init_plugin(self, config: Optional[dict] = None):
        """校验配置、恢复状态；保存配置本身不会推送或自动订阅。"""
        self.stop_service()
        try:
            cfg = Config.parse(config)
            if cfg.schedule_mode == "cron":
                CronTrigger.from_crontab(cfg.cron, timezone=self.timezone)
            if cfg.enabled and not cfg.sites:
                raise ValueError("启用前至少选择一个站点")
            run_once = False
            # 先停止旧批次，再等待其退出，避免新配置混入正在生成的通知。
            with self._run_lock, self._sample_lock, self._subscribe_lock:
                run_once = cfg.enabled and cfg.onlyonce
                if run_once:
                    cfg.onlyonce = False
                self.cfg = cfg
                self.store = Store(Path(self.get_data_path()))
                self.error = ""
                self._stopped = not cfg.enabled
            if run_once:
                if config and hasattr(self, "update_config"):
                    try:
                        updated = dict(config)
                        updated["onlyonce"] = False
                        self.update_config(updated)
                    except Exception:
                        logger.warning("复位 onlyonce 开关失败")
                threading.Thread(target=self._run_once, daemon=True, name="HotResourceDigest-RunOnce").start()
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self.error = str(error)
            logger.error(f"资源榜单配置无效：{self.error}")

    def _run_once(self):
        """响应配置页“立即运行一次”开关，异步执行一次推送。"""
        try:
            self.push(f"manual:onlyonce:{int(time.time())}")
        except Exception:
            logger.exception("立即运行热门作品图文推送失败")

    def get_state(self) -> bool:
        """返回有效配置下的插件运行状态。"""
        return self.cfg.enabled and not self._stopped and not self.error

    def stop_service(self):
        """通知正在运行的任务停止，定时服务的注册和移除交由宿主管理。"""
        self._stopped = True

    def get_service(self) -> list[dict]:
        """使用宿主调度器，配置变更时由宿主替换注册项。"""
        if not self.get_state():
            return []
        common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 300}
        push = dict(id="HotResourceDigest.push", name="热门作品图文推送", func=self.scheduled_push,
                    trigger="interval", kwargs={**common, "hours": self.cfg.interval_hours})
        if self.cfg.schedule_mode == "cron":
            push.update(trigger=CronTrigger.from_crontab(self.cfg.cron, timezone=self.timezone), kwargs=common)
        return [dict(id="HotResourceDigest.sample", name="读取站点资源缓存", func=self.sample,
                     trigger="interval", kwargs={**common, "minutes": self.cfg.sample_minutes}), push]

    def get_command(self) -> list:
        """交互由榜单按钮触发，不注册会意外重复推送的聊天命令。"""
        return []

    def get_form(self):
        """复用宿主 Vuetify 表单及已配置站点。"""
        try:
            sites = self.host.sites()
        except Exception:
            logger.exception("读取站点选项失败")
            sites = []
        return form(sites)

    def get_page(self):
        """展示运行状态及最近一期只读榜单链接。"""
        state = self.store.get("last_run", {}) if self.store else {}
        content = [dict(component="VAlert", props={"type": "error" if self.error else "info", "variant": "tonal"},
                        text=self.error or "基于已缓存的新发资源生成作品榜；图片与页面需要接收端能访问 MoviePilot。"),
                   dict(component="VCardText", text=f"默认综合作品榜 · 最近 {self.cfg.window_hours} 小时 · "
                        f"电影 {self.cfg.movie_limit} 部 / 电视剧 {self.cfg.tv_limit} 部"),
                   dict(component="VCardText", text="最近运行：" + str(state.get("message", "尚未运行")))]
        content.append(dict(component="VBtn", props={"href": self.api_path() + "/manage", "target": "_blank", "color": "primary"},
                            text="预览与立即推送"))
        batch_id = self.store.get("latest") if self.store else None
        if batch_id:
            try:
                batch = self.store.batch(batch_id, time.time())
                content.append(dict(component="VBtn", props={"href": self.link(batch), "target": "_blank", "color": "primary"},
                                    text="查看最近榜单"))
            except LookupError:
                pass
        return [dict(component="VCard", content=content)]

    def api_path(self) -> str:
        """保留宿主 API 前缀，同时支持插件实例 ID。"""
        prefix = str(getattr(settings, "API_V1_STR", "/api/v1")).rstrip("/")
        return f"{prefix}/plugin/{self.__class__.__name__}"

    def base_url(self) -> str:
        """使用用户明确配置的可访问地址，或沿用宿主地址。"""
        return self.cfg.public_url or self.host.base_url()

    def browser_api_path(self) -> str:
        """为手机页面保留用户配置的反向代理路径前缀。"""
        return urlsplit(self.base_url()).path.rstrip("/") + self.api_path()

    def ticket(self, batch: dict) -> str:
        """签发此期只读榜单的有限期限票据。"""
        return sign(self.store.get("secret"), batch["id"], int(batch["expires"]))

    def link(self, batch: dict, work: str = "", action: str = "") -> str:
        """构造不含宿主 API Key 的只读榜单或订阅确认页地址。"""
        return self.base_url() + self.api_path() + "/view?" + urlencode(
            dict(batch=batch["id"], token=self.ticket(batch), work=work, action=action))

    def sample(self) -> dict:
        """读取并合并本地资源快照，绝不刷新站点或订阅。"""
        if not self.get_state() or not self._sample_lock.acquire(blocking=False):
            return dict(count=0, skipped=True)
        try:
            now = time.time()
            resources, errors = [], 0
            for source, cache in self.host.caches(self.cfg.cache_source):
                for domain, contexts in (cache or {}).items():
                    for context in contexts or []:
                        if self._stopped:
                            return dict(count=0, skipped=True)
                        try:
                            img_domain = self.host.image_domain() if hasattr(self.host, "image_domain") else "image.tmdb.org"
                            resource = normalize(context, domain, source, now, self.timezone, image_domain=img_domain)
                            if resource and resource.site in self.cfg.sites:
                                resources.append(resource)
                        except (ValueError, TypeError, AttributeError):
                            errors += 1
            self.store.save_resources(resources, now, self.cfg.retention_days)
            self.store.put("last_sample", dict(at=now, count=len(resources), malformed=errors))
            self._clean_assets(now)
            return dict(count=len(resources), malformed=errors)
        except Exception:
            logger.exception("读取热门榜资源缓存失败")
            self.store.put("last_run", dict(at=time.time(), message="缓存读取失败，详见日志"))
            raise
        finally:
            self._sample_lock.release()

    def _clean_assets(self, now: float):
        """删除过期拼图与长时间未更新的缩略图，保持磁盘有界。"""
        for directory in ("collages", "posters"):
            root = Path(self.get_data_path()) / directory
            if not root.exists():
                continue
            for path in root.glob("*.jpg"):
                if path.stat().st_mtime < now - (self.cfg.link_days + 1) * 86400:
                    path.unlink(missing_ok=True)

    def build_batch(self) -> dict:
        """计算并归档无副作用预览；旧消息始终绑定该期固定版本。"""
        now = time.time()
        boards = rank(self.store.resources(), self.cfg, now)
        if self.cfg.hide_existing and hasattr(self.host, "media_status"):
            for board in boards:
                kept = []
                for entry in board["entries"]:
                    if self.host.media_status(entry["selected"]) in ("library", "subscribed"):
                        continue
                    kept.append(entry)
                for n, entry in enumerate(kept, 1):
                    entry["rank"] = n
                board["entries"] = kept
        batch = dict(id=secrets.token_hex(6), created=now, expires=int(now + self.cfg.link_days * 86400),
                     window_hours=self.cfg.window_hours, scope=self.cfg.scope, boards=boards, assets=[])
        self.store.save_batch(batch)
        self.store.put("latest", batch["id"])
        return batch

    def scheduled_push(self):
        """同一调度时段只提交一次；失败或不确定状态不会自动盲目重发。"""
        if not self.get_state():
            return
        config_key = hashlib.sha256(json.dumps([self.cfg.cron, self.cfg.schedule_mode, self.cfg.interval_hours]).encode()).hexdigest()[:8]
        bucket = datetime.now(self.timezone).strftime("%Y%m%d%H%M") if self.cfg.schedule_mode == "cron" else str(
            int(time.time() // (self.cfg.interval_hours * 3600)))
        try:
            self.push(f"scheduled:{config_key}:{bucket}")
        except Exception:
            logger.exception("热门作品图文推送失败")

    def push(self, execution_key: Optional[str] = None) -> dict:
        """执行图文推送并记录各分页提交状态，通知失败不重复订阅。"""
        if not self.get_state():
            raise ValueError("插件未启用或配置无效")
        if not self.base_url():
            raise ValueError("请配置接收端可访问的 MoviePilot 地址，以提供拼图、详情和订阅入口")
        if not self._run_lock.acquire(blocking=False):
            return dict(status="busy", message="已有推送任务运行中")
        key = execution_key or f"manual:{secrets.token_hex(8)}"
        try:
            if self.store.get(key):
                return dict(status="duplicate", message="该批次已经执行")
            self.store.put(key, dict(status="running", at=time.time()))
            self.sample()
            batch = self.build_batch()
            signature = hashlib.sha256(json.dumps([
                (b["title"], [(e["work_id"], e["selected"]["id"], e["selected"]["labels"]) for e in b["entries"]])
                for b in batch["boards"]], ensure_ascii=False).encode()).hexdigest()
            if self.cfg.changed_only and self.store.get("last_signature") == signature:
                result = dict(status="unchanged", message="榜单及展示版本未变化")
                self.store.put(key, result)
                return result
            subscriptions = self.auto_subscribe(batch) if self.cfg.auto_subscribe else []
            img_domain = self.host.image_domain() if hasattr(self.host, "image_domain") else "image.tmdb.org"
            allow_proxy = self.host.has_proxy() if hasattr(self.host, "has_proxy") else False
            font_dl = getattr(self.host, "download_font", None)
            maker = PosterMaker(Path(self.get_data_path()) / "posters", self.host.download_image, self.cfg.font_path,
                                image_domain=img_domain, allow_proxy_dns=allow_proxy, font_downloader=font_dl)
            pages = []
            non_empty = [b for b in batch["boards"] if b["entries"]]
            cards: list[tuple[str, list[dict], int]] = []
            if self.cfg.max_messages == 1 and len(non_empty) > 1:
                # 单条总榜模式：按配额合并各榜头部作品，严格控制在 1 条推送内。
                merged: list[dict] = []
                total_works = sum(len(b["entries"]) for b in non_empty)
                per_board = max(1, self.cfg.page_size // len(non_empty))
                for board in non_empty:
                    merged.extend(board["entries"][:per_board])
                if len(merged) < self.cfg.page_size:
                    seen_ids = {e["work_id"] for e in merged}
                    for board in non_empty:
                        for entry in board["entries"]:
                            if len(merged) >= self.cfg.page_size:
                                break
                            if entry["work_id"] not in seen_ids:
                                merged.append(entry)
                                seen_ids.add(entry["work_id"])
                cards.append(("今日影视热榜精选", merged[:self.cfg.page_size], total_works))
            else:
                for board in non_empty[:self.cfg.max_messages]:
                    featured = board["entries"][:self.cfg.page_size]
                    cards.append((board["title"], featured, len(board["entries"])))

            for card_index, (card_title, entries, total_count) in enumerate(cards):
                if self._stopped:
                    raise RuntimeError("插件已停止")
                for entry in entries:
                    if not entry["selected"].get("poster") or not entry["selected"].get("rating"):
                        try:
                            details = self.host.details(entry["selected"])
                            if details.get("poster") and not entry["selected"].get("poster"):
                                entry["selected"]["poster"] = details["poster"]
                            if details.get("rating") and not entry["selected"].get("rating"):
                                entry["selected"]["rating"] = round(float(details["rating"]), 1)
                            if details.get("overview") and not entry["selected"].get("overview"):
                                entry["selected"]["overview"] = details["overview"]
                        except Exception:
                            logger.info("作品详情补充失败，保留现有信息")
                asset = f"{batch['id']}-{card_index}.jpg"
                subtitle = f"近 {self.cfg.window_hours}h · Top {len(entries)}"
                maker.compose(entries, card_title, Path(self.get_data_path()) / "collages" / asset, subtitle=subtitle)
                batch["assets"].append(asset)
                image = self.base_url() + self.api_path() + "/image?" + urlencode(dict(
                    batch=batch["id"], token=self.ticket(batch), asset=asset))
                # 图片链接必须在提交通知之前可读取。
                self._update_batch(batch)
                text, buttons = self.message(batch, entries, total_count=total_count)
                title = f"{card_title} · Top {len(entries)}"
                self.post_message(mtype=MessageType.Plugin, title=title, text=text, image=image,
                                  link=self.link(batch), buttons=buttons)
                pages.append(dict(title=title, status="submitted"))
                self.store.put(key, dict(status="running", pages=pages, batch=batch["id"]))
            result = dict(status="submitted" if pages else "empty", pages=pages, batch=batch["id"],
                          subscriptions=subscriptions, message=f"已提交 {len(pages)} 条图文通知" if pages else "暂无符合条件的作品")
            self.store.put(key, result)
            self.store.put("last_run", dict(at=time.time(), **result))
            self.store.put("last_signature", signature)
            return result
        except Exception:
            self.store.put(key, dict(status="failed_or_uncertain", at=time.time(), message="推送中断，请检查日志及已提交分页"))
            self.store.put("last_run", dict(at=time.time(), message="推送中断，未自动重发，请检查日志"))
            raise
        finally:
            self._run_lock.release()

    def _update_batch(self, batch: dict):
        """更新已归档榜单的图片映射和按需补充的信息。"""
        with self.store.connection() as db:
            db.execute("UPDATE batches SET body=? WHERE id=?", (json.dumps(batch, ensure_ascii=False), batch["id"]))

    @staticmethod
    def _compact_spec(r: dict) -> str:
        """压缩为单行短规格标签，避免微信图文摘要超出字节上限被截断。"""
        parts = []
        res = str(r.get("resolution") or "")
        if "2160" in res:
            parts.append("4K")
        elif res:
            parts.append(res)
        effect = str(r.get("effect") or "")
        if "DoVi" in effect or "Dolby" in effect:
            parts.append("DoVi")
        elif "HDR" in effect:
            parts.append("HDR")
        if r.get("subtitle"):
            parts.append("中字")
        if not parts and r.get("quality"):
            parts.append(str(r["quality"]))
        return " ".join(parts)

    def message(self, batch: dict, entries: list[dict], total_count: int = 0) -> tuple[str, list]:
        """生成无裸链接的单行紧凑摘要（总长可控在微信卡片限额内），完整详情由卡片链接承接。"""
        lines = []
        buttons = []
        for entry in entries:
            r = entry["selected"]
            title = str(r.get("title") or "")
            if len(title) > 14:
                title = title[:13] + "…"
            if r.get("kind") == "tv" and r.get("season") is not None:
                title += f" S{r['season']}"
            elif r.get("year"):
                title += f"({r['year']})"
            parts = [f"{entry['rank']}. {title}"]
            if r.get("rating"):
                parts.append(f"★{float(r['rating']):.1f}")
            spec = self._compact_spec(r)
            if spec:
                parts.append(spec)
            if entry.get("badge") == "经典洗版":
                parts.append("经典洗版")
            elif entry.get("site_count", 1) >= 2:
                parts.append(f"{entry['site_count']}站")
            lines.append(" · ".join(parts))
            row = []
            for action, label in (("d", f"{entry['rank']} 详情"), ("s", f"{entry['rank']} 订阅")):
                if self.cfg.callback_users:
                    row.append(dict(text=label, callback_data=f"[PLUGIN]{self.__class__.__name__}|{action}|{batch['id']}|{entry['work_id']}"))
                else:
                    row.append(dict(text=label, url=self.link(batch, entry["work_id"], "subscribe" if action == "s" else "")))
            buttons.append(row)
        remaining = max(0, total_count - len(entries))
        if remaining:
            lines.append(f"👉 还有 {remaining} 部，点击卡片查看海报墙与订阅")
        else:
            lines.append("👉 点击卡片查看海报墙、简介与一键订阅")
        return "\n".join(lines), buttons

    def entry(self, batch: dict, work: str) -> dict:
        """按固定作品标识定位条目，禁止用当前排名反查资源。"""
        for board in batch["boards"]:
            for entry in board["entries"]:
                if entry["work_id"] == work:
                    return entry
        raise LookupError("作品不在本期榜单中")

    def subscribe(self, batch: dict, work: str) -> dict:
        """串行执行订阅并在每次请求时查询宿主，处理重启及重复点击。"""
        if not self.get_state():
            raise ValueError("插件已停用")
        entry = self.entry(batch, work)
        with self._subscribe_lock:
            try:
                result = self.host.subscribe(entry["selected"])
            except Exception:
                logger.exception("热门作品订阅失败")
                result = dict(status="failed", message="订阅结果不确定，请检查系统订阅后重试")
            self.store.subscription(work, dict(at=time.time(), **result))
            return result

    def auto_subscribe(self, batch: dict) -> list[dict]:
        """按各榜前 N 名及全局新增上限执行，跨站点按作品去重。"""
        seen, results, created = set(), [], 0
        for board in batch["boards"]:
            if not (self.cfg.auto_movie if board["kind"] == "movie" else self.cfg.auto_tv):
                continue
            for entry in board["entries"][:self.cfg.auto_top]:
                work = entry["work_id"]
                if self._stopped or work in seen or created >= self.cfg.auto_limit:
                    continue
                seen.add(work)
                result = self.subscribe(batch, work)
                created += result["status"] == "created"
                results.append(dict(work=work, **result))
        return results

    def read_batch(self, batch: str, token: str) -> dict:
        """匿名只读入口必须持有有效的单期签名。"""
        if not self.store or not verify(self.store.get("secret"), batch, token, time.time()):
            raise HTTPException(status_code=403, detail="榜单链接无效或已过期")
        try:
            return self.store.batch(batch, time.time())
        except LookupError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error

    def api_view(self, batch: str, token: str, work: str = "", action: str = ""):
        """返回只读榜单或作品详情；action 只展开确认表单，不执行订阅。"""
        try:
            body = self.read_batch(batch, token)
            details = {}
            if work:
                entry = self.entry(body, work)
                try:
                    details = self.host.details(entry["selected"])
                except Exception:
                    logger.info("详情暂不可用，使用归档资料")
            return web.page(body, work, token, self.browser_api_path(), details, action == "subscribe")
        except HTTPException as error:
            return web.error_page(error.detail, error.status_code)
        except LookupError as error:
            return web.error_page(str(error), 404)

    def api_manage(self):
        """只提供管理页面外壳，预览及推送数据仍须管理员登录。"""
        return web.management_page(self.browser_api_path())

    def api_image(self, batch: str, token: str, asset: str):
        """仅允许读取签名榜单明确登记的拼图文件。"""
        body = self.read_batch(batch, token)
        if asset not in body["assets"] or Path(asset).name != asset:
            raise HTTPException(status_code=404, detail="图片不存在")
        path = Path(self.get_data_path()) / "collages" / asset
        if not path.is_file():
            raise HTTPException(status_code=404, detail="图片已过期")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300", "Referrer-Policy": "no-referrer"})

    def api_subscribe(self, body: SubscribeRequest, principal=Depends(require_admin)):
        """宿主管理员认证通过后，才允许提交订阅。"""
        batch = self.read_batch(body.batch, body.token)
        try:
            return self.subscribe(batch, body.work)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    def api_preview(self, principal=Depends(require_admin)):
        """只读取缓存并计算预览，不发消息、不创建订阅。"""
        if not self.get_state():
            raise HTTPException(status_code=409, detail="请先启用插件")
        self.sample()
        batch = self.build_batch()
        return dict(url=self.link(batch), batch=batch)

    def api_push(self, principal=Depends(require_admin)):
        """管理员显式请求后立即推送，可能按配置执行自动订阅。"""
        try:
            return self.push()
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    def api_status(self, principal=Depends(require_admin)):
        """提供运行记录和接口能力诊断，不声称实际通知已送达。"""
        return dict(enabled=self.get_state(), error=self.error, capabilities=self.host.capabilities(),
                    last_run=self.store.get("last_run", {}) if self.store else {})

    def get_api(self) -> list[dict]:
        """由宿主注册路由；只读链接自行验签，写操作保留宿主认证。"""
        return [dict(path="/view", endpoint=self.api_view, methods=["GET"], allow_anonymous=True, summary="查看热门作品榜单"),
                dict(path="/manage", endpoint=self.api_manage, methods=["GET"], allow_anonymous=True, summary="预览与立即推送页面"),
                dict(path="/image", endpoint=self.api_image, methods=["GET"], allow_anonymous=True, summary="获取榜单海报拼图"),
                *[dict(path="/" + name, endpoint=endpoint, methods=[method], auth="bear", summary=summary)
                  for name, endpoint, method, summary in (("subscribe", self.api_subscribe, "POST", "订阅榜单作品"),
                    ("preview", self.api_preview, "POST", "预览热门作品榜"), ("push", self.api_push, "POST", "立即推送热门榜"),
                    ("status", self.api_status, "GET", "查看运行状态"))]]

    @eventmanager.register(EventType.MessageAction)
    def on_message(self, event):
        """接收宿主已解析的插件回调，并再次检查渠道及用户白名单。"""
        data = event.event_data or {}
        if value(data, "plugin_id") != self.__class__.__name__ or not self.get_state():
            return
        channel = value(data, "channel")
        userid = str(value(data, "userid") or "")
        if not userid or f"{channel}:{userid}" not in self.cfg.callback_users:
            logger.warning("热门作品榜拒绝未授权的消息回调")
            return
        try:
            action, batch_id, work = str(value(data, "text") or "").split("|", 2)
            batch = self.store.batch(batch_id, time.time())
            entry = self.entry(batch, work)
            resource = entry["selected"]
            destination = dict(channel=NotificationChannel(channel), userid=userid, source=value(data, "source"))
            if action == "s":
                result = self.subscribe(batch, work)
                self.post_message(mtype=MessageType.Plugin, title=resource["display_title"], text=result["message"], **destination)
            elif action == "d":
                detail = self.host.details(resource)
                self.post_message(mtype=MessageType.Plugin, title=resource["display_title"],
                    text="\n\n".join(filter(None, [resource["labels"], detail.get("overview") or resource["overview"],
                        "导演：" + " / ".join(detail.get("directors", [])) if detail.get("directors") else "",
                        "主演：" + " / ".join(detail.get("actors", [])) if detail.get("actors") else "",
                        "详情与其他版本：" + self.link(batch, work)])),
                    image=detail.get("poster") or resource["poster"] or None, link=self.link(batch, work),
                    buttons=[[dict(text="订阅", callback_data=f"[PLUGIN]{self.__class__.__name__}|s|{batch_id}|{work}")]], **destination)
        except (ValueError, LookupError):
            logger.info("热门作品回调无效或榜单已过期")
        except Exception:
            logger.exception("处理热门作品按钮回调失败")
