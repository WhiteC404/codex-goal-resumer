"""Rate-limit text parsing and safe Resume Goal button selection."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Sequence

LIMIT_INDICATORS: tuple[str, ...] = (
    "目标使用受限",
    "目標使用受限",
    "已达到使用上限",
    "已達到使用上限",
    "额度已用完",
    "額度已用完",
    "速率限制",
    "使用上限",
    "goal rate limited",
    "reached your usage limit",
    "usage limit",
    "rate limit",
    "out of usage",
    "limit reached",
)

# Safety denylist: never click destructive, billing, upgrade, quota-reset, or window-chrome buttons.
FORBIDDEN_BUTTON_KEYWORDS: tuple[str, ...] = (
    "重置使用量",
    "重置用量",
    "重置额度",
    "重置額度",
    "reset usage",
    "instant reset",
    "升级",
    "升級",
    "upgrade",
    "删除",
    "刪除",
    "delete",
    "remove",
    "trash",
    "充值",
    "儲值",
    "top up",
    "add credits",
    "buy",
    "purchase",
    "billing",
    "cancel",
    "取消",
    "close",
    "关闭",
    "關閉",
    "最小化",
    "最大化",
    "向下还原",
    "向下還原",
    "还原",
    "還原",
    "minimize",
    "maximize",
    "restore",
    "sign out",
    "log out",
    "退出",
)

# Exact window-chrome button labels that must never be treated as a Goal resume button.
FORBIDDEN_EXACT_NAMES: frozenset[str] = frozenset({"恢复", "恢復"})

# Priority tiers for locating the Resume Goal button.
RESUME_BUTTON_TIERS: tuple[tuple[str, ...], ...] = (
    (
        "继续目标",
        "恢复目标",
        "繼續目標",
        "恢復目標",
        "resume goal",
        "continue goal",
        "restart goal",
    ),
    (
        "继续",
        "繼續",
        "resume",
        "continue",
        "play",
    ),
)

# Clock-time patterns paired with reset/retry phrasing (CN / TW / EN).
_CLOCK_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    # e.g. "在 04:46后重试", "将于 04:46 重置", "將於 04:46 重置", "在 04:46 后恢复"
    re.compile(
        r"(?:将于|將於|在|until|after|at|resets?\s+at|try\s+again\s+at|available\s+at)\s*"
        r"(?P<hour>\d{1,2})[:：](?P<minute>\d{2})\s*(?P<ampm>AM|PM|am|pm)?"
        r"(?:\s*(?:后重试|後重試|重置|后恢复|後恢復|后继续|後繼續))?",
        re.IGNORECASE,
    ),
    # e.g. "04:46 重置", "04:46后重试", "4:46 AM reset"
    re.compile(
        r"(?P<hour>\d{1,2})[:：](?P<minute>\d{2})\s*(?P<ampm>AM|PM|am|pm)?\s*"
        r"(?:后重试|後重試|重置|后恢复|後恢復|后继续|後繼續|reset)",
        re.IGNORECASE,
    ),
)

# Relative duration patterns ONLY when explicitly tied to reset/retry wording
# (avoids misreading Goal elapsed runtime such as "• 4h 43m 49s").
_RELATIVE_DURATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # e.g. "resets in 2h 15m", "try again in 1 hour 30 minutes", "in 45m"
    re.compile(
        r"(?:resets?\s+in|try\s+again\s+in|available\s+in)\s*"
        r"(?:(?P<hours>\d+)\s*(?:h|hr|hrs|hours?)\s*)?"
        r"(?:(?P<minutes>\d+)\s*(?:m|min|mins|minutes?)\s*)?"
        r"(?:(?P<seconds>\d+)\s*(?:s|sec|secs|seconds?))?",
        re.IGNORECASE,
    ),
    # e.g. "2小时30分钟后重试", "45分钟后重置", "1 小時 20 分鐘後重試"
    re.compile(
        r"(?:(?P<hours>\d+)\s*(?:小时|小時)\s*)?"
        r"(?:(?P<minutes>\d+)\s*(?:分钟|分鐘|分)\s*)?"
        r"(?:(?P<seconds>\d+)\s*秒\s*)?"
        r"(?:后重试|後重試|后重置|後重置|后恢复|後恢復)",
        re.IGNORECASE,
    ),
)

PAST_GRACE_MINUTES = 15


@dataclass(frozen=True)
class UIARect:
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @property
    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0


@dataclass(frozen=True)
class UIAButton:
    runtime_id: str
    name: str = ""
    help_text: str = ""
    automation_id: str = ""
    class_name: str = ""
    is_enabled: bool = True
    is_offscreen: bool = False
    supports_invoke: bool = False
    rect: UIARect = field(default_factory=UIARect)

    @property
    def searchable_label(self) -> str:
        parts = [p.strip() for p in (self.name, self.help_text, self.automation_id) if p and p.strip()]
        return " | ".join(parts)


@dataclass(frozen=True)
class WindowSnapshot:
    window_title: str
    process_name: str
    process_id: int
    texts: tuple[str, ...]
    buttons: tuple[UIAButton, ...]
    is_minimized: bool = False


@dataclass(frozen=True)
class LimitStatus:
    is_limited: bool
    matched_indicators: tuple[str, ...] = ()
    reset_at: datetime | None = None
    raw_reset_text: str | None = None
    source: str = "none"


def resolve_clock_time(hour: int, minute: int, ampm: str | None, now: datetime) -> datetime | None:
    """Convert an extracted HH:MM (+ optional AM/PM) into the next plausible local datetime."""
    if minute < 0 or minute > 59:
        return None

    if ampm:
        if hour < 1 or hour > 12:
            return None
        marker = ampm.upper()
        if marker == "AM":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if hour < 0 or hour > 23:
            return None

    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < now - timedelta(minutes=PAST_GRACE_MINUTES):
        candidate += timedelta(days=1)
    return candidate


def parse_limit_status(texts: Sequence[str], now: datetime | None = None) -> LimitStatus:
    """Detect whether the desktop UI indicates a Goal/Codex rate limit and parse its reset time."""
    current_time = now or datetime.now()
    matched: list[str] = []
    seen_indicators: set[str] = set()

    for text in texts:
        lowered = text.lower()
        for indicator in LIMIT_INDICATORS:
            if indicator in lowered and indicator not in seen_indicators:
                seen_indicators.add(indicator)
                matched.append(indicator)

    if not matched:
        return LimitStatus(is_limited=False)

    # 1. Prefer explicit clock time (e.g. "04:46").
    for text in texts:
        for pattern in _CLOCK_TIME_PATTERNS:
            m = pattern.search(text)
            if not m:
                continue
            reset_dt = resolve_clock_time(
                hour=int(m.group("hour")),
                minute=int(m.group("minute")),
                ampm=m.group("ampm"),
                now=current_time,
            )
            if reset_dt is not None:
                return LimitStatus(
                    is_limited=True,
                    matched_indicators=tuple(matched),
                    reset_at=reset_dt,
                    raw_reset_text=text.strip(),
                    source="clock_time",
                )

    # 2. Fall back to explicit relative countdown tied to reset wording.
    for text in texts:
        for pattern in _RELATIVE_DURATION_PATTERNS:
            m = pattern.search(text)
            if not m:
                continue
            hours = int(m.group("hours") or 0)
            minutes = int(m.group("minutes") or 0)
            seconds = int(m.group("seconds") or 0)
            total_seconds = hours * 3600 + minutes * 60 + seconds
            if total_seconds > 0:
                return LimitStatus(
                    is_limited=True,
                    matched_indicators=tuple(matched),
                    reset_at=current_time + timedelta(seconds=total_seconds),
                    raw_reset_text=text.strip(),
                    source="relative_duration",
                )

    return LimitStatus(
        is_limited=True,
        matched_indicators=tuple(matched),
        reset_at=None,
        raw_reset_text=None,
        source="none",
    )


def is_forbidden_button(button: UIAButton) -> bool:
    """Return True if the button matches any destructive, upgrade, instant-reset, or window-chrome label."""
    if button.name.strip().lower() in FORBIDDEN_EXACT_NAMES:
        return True
    combined = f"{button.name} {button.help_text} {button.automation_id}".lower()
    return any(keyword in combined for keyword in FORBIDDEN_BUTTON_KEYWORDS)


def select_resume_button(
    buttons: Sequence[UIAButton],
    custom_pattern: str | None = None,
) -> tuple[UIAButton | None, str]:
    """Select the safest matching Resume Goal button from a UIA snapshot."""
    eligible: list[UIAButton] = []
    for btn in buttons:
        if not btn.is_enabled:
            continue
        if btn.is_offscreen and not btn.supports_invoke:
            continue
        if is_forbidden_button(btn):
            continue
        eligible.append(btn)

    if not eligible:
        return None, "no enabled, non-forbidden buttons found"

    if custom_pattern:
        regex = re.compile(custom_pattern, re.IGNORECASE)
        for btn in eligible:
            if regex.search(btn.name) or regex.search(btn.help_text) or regex.search(btn.automation_id):
                return btn, f"matched custom pattern /{custom_pattern}/"
        return None, f"no button matched custom pattern /{custom_pattern}/"

    for tier_idx, keywords in enumerate(RESUME_BUTTON_TIERS, start=1):
        for btn in eligible:
            label = f"{btn.name} {btn.help_text}".strip().lower()
            if not label:
                continue
            for kw in keywords:
                if kw in label:
                    return btn, f"matched tier-{tier_idx} keyword '{kw}'"

    return None, "no button matched built-in resume keywords (run --inspect and set --button-pattern if needed)"
