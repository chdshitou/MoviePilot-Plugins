"""站号安全第一：每站独立串行锁、滑动窗口限频、异常自动熔断与凭据脱敏。"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import threading
import time
from typing import Iterable, Optional


@dataclass(frozen=True)
class SitePolicy:
    """单站不可突破的硬安全基线。"""
    tier: str  # tier1_api | tier2_api | tier3_html
    min_interval_sec: float
    max_per_hour: int
    cooldown_sec: int
    allow_refresh: bool = False
    api_only: bool = True
    max_per_10s: int = 0  # RED 等站点额外的短窗口限频（0 表示不启用）


class SafetyBlockedError(RuntimeError):
    """请求被安全护栏主动拦截（限频或熔断冷却中），调用方不得重试。"""


def redact(text: str, secrets: Iterable[str]) -> str:
    """将错误文案或日志中可能出现的凭据替换为脱敏占位符。"""
    result = str(text or "")
    for secret in secrets:
        s = str(secret or "").strip()
        if len(s) >= 4:
            result = result.replace(s, "***")
    return result


def is_cloudflare_or_block_html(body: str, status_code: int) -> bool:
    """识别 Cloudflare 盾、封禁页或限流响应，触发熔断而非重试。"""
    if status_code in (401, 403, 429) or status_code >= 500:
        return True
    sample = (body or "")[:4096].lower()
    markers = (
        "just a moment...",
        "cf-browser-verification",
        "challenge-platform",
        "attention required! | cloudflare",
        "rate limit exceeded",
        "call limit exceeded",
        "too many requests",
    )
    return any(m in sample for m in markers)


class _SiteGuardState:
    def __init__(self, policy: SitePolicy):
        self.policy = policy
        self.lock = threading.Lock()
        self.timestamps: deque[float] = deque()
        self.last_request: float = 0.0
        self.cooldown_until: float = 0.0
        self.last_error: str = ""
        self.total_requests: int = 0
        self.blocked_count: int = 0


class SafetyGuard:
    """统一管理全部接入站点的串行调度、速率限制与熔断状态。"""

    def __init__(self, policies: dict[str, SitePolicy], clock=time.monotonic, wall_clock=time.time, sleeper=time.sleep):
        self._states = {key: _SiteGuardState(policy) for key, policy in policies.items()}
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleeper = sleeper

    def policy_for(self, site_key: str) -> SitePolicy:
        return self._states[site_key].policy

    def allow_refresh(self, site_key: str) -> bool:
        """大站与官方 API 站一律禁止后台自动扫首页（refresh_torrents）。"""
        state = self._states.get(site_key)
        return bool(state and state.policy.allow_refresh)

    @contextmanager
    def acquire(self, site_key: str):
        """串行获取单站请求槽位；超限或熔断时立刻拒绝，绝不盲目重试。"""
        state = self._states.get(site_key)
        if not state:
            raise SafetyBlockedError(f"未注册站点策略：{site_key}")
        with state.lock:
            now = self._clock()
            if state.cooldown_until > now:
                remaining = int(state.cooldown_until - now) + 1
                state.blocked_count += 1
                raise SafetyBlockedError(f"{site_key} 处于安全熔断冷却中（剩余 {remaining}s）：{state.last_error or '触发风控保护'}")

            # 清理 1 小时窗口外的时间戳
            hour_cutoff = now - 3600.0
            while state.timestamps and state.timestamps[0] <= hour_cutoff:
                state.timestamps.popleft()

            if len(state.timestamps) >= state.policy.max_per_hour:
                state.blocked_count += 1
                state.last_error = f"已达每小时安全上限（{state.policy.max_per_hour} 次）"
                raise SafetyBlockedError(f"{site_key} {state.last_error}，已主动拦截本次请求")

            # 短窗口限频（例如 RED 官方要求 10 秒内最多 5 次，插件保守限 4 次）
            if state.policy.max_per_10s > 0:
                recent = [t for t in state.timestamps if t > now - 10.0]
                if len(recent) >= state.policy.max_per_10s:
                    wait = max(0.0, 10.1 - (now - recent[0]))
                    if wait > 0:
                        self._sleeper(wait)
                        now = self._clock()

            # 强制最小请求间隔（串行节流）
            elapsed = now - state.last_request
            if state.last_request > 0 and elapsed < state.policy.min_interval_sec:
                self._sleeper(state.policy.min_interval_sec - elapsed)
                now = self._clock()

            state.last_request = now
            state.timestamps.append(now)
            state.total_requests += 1
            yield state

    def trip_cooldown(self, site_key: str, reason: str, secrets: Iterable[str] = (), duration: Optional[int] = None) -> None:
        """触发单站熔断冷却，冷却期内拒绝一切发往该站的请求。"""
        state = self._states.get(site_key)
        if not state:
            return
        safe_reason = redact(reason, secrets)
        cool = duration if duration is not None else state.policy.cooldown_sec
        state.cooldown_until = self._clock() + max(60, int(cool))
        state.last_error = safe_reason

    def clear_cooldown(self, site_key: str) -> bool:
        """管理员确认修复凭据或代理后，手动解除单站冷却。"""
        state = self._states.get(site_key)
        if not state:
            return False
        state.cooldown_until = 0.0
        state.last_error = ""
        return True

    def status_snapshot(self) -> dict[str, dict]:
        """返回各站脱敏安全状态，供管理页与诊断 API 展示。"""
        now = self._clock()
        result = {}
        for key, state in self._states.items():
            hour_cutoff = now - 3600.0
            used = sum(1 for t in state.timestamps if t > hour_cutoff)
            cooldown_left = max(0, int(state.cooldown_until - now))
            result[key] = dict(
                tier=state.policy.tier,
                api_only=state.policy.api_only,
                allow_refresh=state.policy.allow_refresh,
                used_last_hour=used,
                max_per_hour=state.policy.max_per_hour,
                min_interval_sec=state.policy.min_interval_sec,
                cooldown_remaining_sec=cooldown_left,
                total_requests=state.total_requests,
                blocked_count=state.blocked_count,
                last_error=state.last_error,
            )
        return result
