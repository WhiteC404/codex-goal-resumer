"""Core state machine, single-instance lock, keep-awake guard, and main loop."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .config import AppConfig
from .parser import (
    LimitStatus,
    UIAButton,
    WindowSnapshot,
    extract_goal_bar_label,
    parse_limit_status,
    select_resume_button,
)
from .uia_client import UIABackend, UIAError

logger = logging.getLogger("codex_goal_resumer")

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class InstanceLock:
    """File-based single-instance guard with automatic stale-PID cleanup."""

    def __init__(self, lock_path: Path | None = None) -> None:
        default_path = Path(tempfile.gettempdir()) / "codex-goal-resumer.lock"
        self.lock_path = lock_path or default_path
        self._acquired = False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.lock_path.exists():
            raw = self.lock_path.read_text(encoding="utf-8", errors="ignore").strip()
            existing_pid = int(raw) if raw.isdigit() else 0
            if existing_pid and existing_pid != os.getpid() and _is_pid_running(existing_pid):
                raise RuntimeError(
                    f"Another instance is already running (PID {existing_pid}, lock={self.lock_path})."
                )
            try:
                self.lock_path.unlink()
            except OSError:
                pass

        self.lock_path.write_text(str(os.getpid()), encoding="utf-8")
        self._acquired = True

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            if self.lock_path.exists():
                raw = self.lock_path.read_text(encoding="utf-8", errors="ignore").strip()
                if raw == str(os.getpid()):
                    self.lock_path.unlink()
        except OSError:
            pass
        finally:
            self._acquired = False

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


class KeepAwakeGuard:
    """Prevents Windows system sleep (and optionally display sleep) while waiting for quota reset."""

    def __init__(self, enabled: bool, keep_display: bool = False) -> None:
        self.enabled = (enabled or keep_display) and sys.platform == "win32"
        self.keep_display = keep_display

    def __enter__(self) -> KeepAwakeGuard:
        if self.enabled:
            flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            if self.keep_display:
                flags |= ES_DISPLAY_REQUIRED
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(flags)
                if self.keep_display:
                    logger.info("Keep-awake enabled (system sleep & display sleep suppressed).")
                else:
                    logger.info("Keep-awake enabled (system sleep suppressed; display can turn off normally).")
            except Exception as exc:  # pragma: no cover - platform API guard
                logger.warning("Failed to enable keep-awake: %s", exc)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.enabled:
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            except Exception:  # pragma: no cover - platform API guard
                pass


@dataclass(frozen=True)
class CycleResult:
    action: str
    message: str
    sleep_seconds: int
    limit_status: LimitStatus | None = None
    target_resume_at: datetime | None = None
    button: UIAButton | None = None


class GoalResumerRunner:
    """Stateful watcher that polls the desktop UI and resumes Goals after quota resets."""

    def __init__(
        self,
        config: AppConfig,
        backend: UIABackend,
        clock: Callable[[], datetime] = datetime.now,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.backend = backend
        self.clock = clock
        self.sleeper = sleeper

        self.resumes_performed = 0
        self._last_click_at: datetime | None = None
        self._first_limited_at: datetime | None = None
        self._scheduled_resume_at: datetime | None = None
        self._last_raw_reset_text: str | None = None
        self._awaiting_resume_confirmation = False
        self._window_click_attempts = 0
        self._scheduled_from_popup = False
        self._popup_missing_polls = 0

    def _clear_limit_tracking(self) -> None:
        self._first_limited_at = None
        self._scheduled_resume_at = None
        self._last_raw_reset_text = None
        self._awaiting_resume_confirmation = False
        self._window_click_attempts = 0
        self._scheduled_from_popup = False
        self._popup_missing_polls = 0

    def _select_active_window(self, windows: list[WindowSnapshot], now: datetime) -> tuple[WindowSnapshot, LimitStatus]:
        """Prefer a window currently showing a rate-limit banner; otherwise return the first window."""
        best_win = windows[0]
        best_status = parse_limit_status(
            best_win.texts,
            now=now,
            buttons=best_win.buttons,
            max_reset_horizon_hours=self.config.max_reset_horizon_hours,
        )
        if best_status.is_limited:
            return best_win, best_status

        for win in windows[1:]:
            status = parse_limit_status(
                win.texts,
                now=now,
                buttons=win.buttons,
                max_reset_horizon_hours=self.config.max_reset_horizon_hours,
            )
            if status.is_limited:
                return win, status
        return best_win, best_status

    def run_cycle(self) -> CycleResult:
        now = self.clock()
        try:
            windows = self.backend.snapshot(
                process_pattern=self.config.process_pattern,
                title_pattern=self.config.title_pattern,
                max_elements=self.config.max_elements,
                auto_restore_window=self.config.auto_restore_window,
            )
        except UIAError as exc:
            return CycleResult(
                action="uia_error",
                message=f"UIA snapshot failed: {exc}",
                sleep_seconds=self.config.poll_interval_seconds,
            )

        if not windows:
            self._clear_limit_tracking()
            return CycleResult(
                action="no_window",
                message=(
                    f"No matching window found (process~/{self.config.process_pattern}/, "
                    f"title~/{self.config.title_pattern}/)."
                ),
                sleep_seconds=self.config.poll_interval_seconds,
            )

        window, status = self._select_active_window(windows, now)
        if window.is_minimized:
            return CycleResult(
                action="window_minimized",
                message=(
                    f"Matched window '{window.window_title}' is minimized; Chromium freezes UIA "
                    f"updates while minimized. Restore the window or pass --auto-restore-window."
                ),
                sleep_seconds=self.config.poll_interval_seconds,
            )

        if not window.buttons and len(window.texts) <= 1:
            return CycleResult(
                action="uia_empty",
                message=(
                    f"Matched window '{window.window_title}' exposed no UI buttons "
                    f"(Minimized={window.is_minimized}); skipping state change."
                ),
                sleep_seconds=self.config.poll_interval_seconds,
            )

        goal_label = extract_goal_bar_label(window.buttons)
        goal_hint = f" | goal='{goal_label}'" if goal_label else ""

        if not status.is_limited:
            confirmed_note = ""
            if self._awaiting_resume_confirmation:
                self.resumes_performed += 1
                confirmed_note = f" (confirmed resume #{self.resumes_performed})"
            self._clear_limit_tracking()
            return CycleResult(
                action="watching",
                message=(
                    f"Goal running normally on '{window.window_title}' "
                    f"(no rate-limit banner detected){confirmed_note}{goal_hint}."
                ),
                sleep_seconds=self.config.poll_interval_seconds,
                limit_status=status,
            )

        # Rate limit or paused Goal detected. Establish or update the target resume timestamp.
        if self._first_limited_at is None:
            self._first_limited_at = now

        if status.reset_at is not None:
            self._popup_missing_polls = 0
            candidate_target = status.reset_at + timedelta(seconds=self.config.reset_buffer_seconds)
            if self._scheduled_resume_at is None or status.raw_reset_text != self._last_raw_reset_text:
                self._scheduled_resume_at = candidate_target
                self._last_raw_reset_text = status.raw_reset_text
                self._scheduled_from_popup = True
        else:
            # If a previously captured long popup countdown disappears for 2 consecutive polls
            # while the Resume button is still available, release the stale schedule to probe now.
            if self._scheduled_from_popup and self._scheduled_resume_at is not None and now < self._scheduled_resume_at:
                self._popup_missing_polls += 1
                if self._popup_missing_polls >= 2:
                    self._scheduled_resume_at = now
                    self._scheduled_from_popup = False
                    self._last_raw_reset_text = None
            elif self._scheduled_resume_at is None:
                # Stale cached clock time (already past) or paused Goal without active quota card:
                # wait a short grace interval instead of sleeping 10 minutes or 18 hours.
                wait_sec = (
                    self.config.min_click_interval_seconds
                    if status.source == "stale_clock_time"
                    else min(self.config.min_click_interval_seconds, self.config.fallback_wait_seconds)
                )
                self._scheduled_resume_at = self._first_limited_at + timedelta(seconds=wait_sec)
                self._scheduled_from_popup = False

        target_at = self._scheduled_resume_at
        if now < target_at:
            remaining = int((target_at - now).total_seconds())
            next_sleep = max(1, min(self.config.poll_interval_seconds, remaining))
            if status.source == "stale_clock_time" and status.raw_reset_text:
                raw_hint = f" | ignored_stale_raw='{status.raw_reset_text}'"
            elif status.raw_reset_text:
                raw_hint = f" | raw='{status.raw_reset_text}'"
            else:
                raw_hint = ""
            return CycleResult(
                action="waiting_reset",
                message=(
                    f"Rate limit active ({', '.join(status.matched_indicators)}). "
                    f"Scheduled resume at {target_at.strftime('%Y-%m-%d %H:%M:%S')} "
                    f"({remaining}s remaining){raw_hint}."
                ),
                sleep_seconds=next_sleep,
                limit_status=status,
                target_resume_at=target_at,
            )

        # Reset window has elapsed. Apply safety guards before clicking.
        if self.config.max_resumes > 0 and self.resumes_performed >= self.config.max_resumes:
            return CycleResult(
                action="max_resumes_reached",
                message=f"Reached max_resumes limit ({self.config.max_resumes}). Stopping auto-resume.",
                sleep_seconds=0,
                limit_status=status,
                target_resume_at=target_at,
            )

        if self._window_click_attempts >= self.config.max_retries_per_window:
            # Back off after repeated unconfirmed clicks in the same limit window.
            self._window_click_attempts = 0
            self._scheduled_resume_at = now + timedelta(seconds=self.config.fallback_wait_seconds)
            return CycleResult(
                action="waiting_reset",
                message=(
                    f"Goal still rate-limited after {self.config.max_retries_per_window} click attempts; "
                    f"backing off until {self._scheduled_resume_at.strftime('%Y-%m-%d %H:%M:%S')}."
                ),
                sleep_seconds=min(self.config.poll_interval_seconds, self.config.fallback_wait_seconds),
                limit_status=status,
                target_resume_at=self._scheduled_resume_at,
            )

        if self._last_click_at is not None:
            elapsed_since_click = (now - self._last_click_at).total_seconds()
            if elapsed_since_click < self.config.min_click_interval_seconds:
                cooldown_left = int(self.config.min_click_interval_seconds - elapsed_since_click) + 1
                return CycleResult(
                    action="click_cooldown",
                    message=(
                        f"Skipping click due to min_click_interval_seconds "
                        f"({cooldown_left}s remaining)."
                    ),
                    sleep_seconds=min(self.config.poll_interval_seconds, cooldown_left),
                    limit_status=status,
                    target_resume_at=target_at,
                )

        button, reason = select_resume_button(
            window.buttons,
            custom_pattern=self.config.button_name_pattern,
        )
        if button is None:
            return CycleResult(
                action="button_not_found",
                message=f"Reset window reached, but could not locate Resume button: {reason}",
                sleep_seconds=self.config.poll_interval_seconds,
                limit_status=status,
                target_resume_at=target_at,
            )

        if self.config.dry_run:
            self._last_click_at = now
            return CycleResult(
                action="dry_run_resume",
                message=(
                    f"[DRY-RUN] Would invoke button '{button.searchable_label or button.runtime_id}' "
                    f"({reason})."
                ),
                sleep_seconds=self.config.poll_interval_seconds,
                limit_status=status,
                target_resume_at=target_at,
                button=button,
            )

        try:
            invoke_res = self.backend.invoke_button(
                process_pattern=self.config.process_pattern,
                title_pattern=self.config.title_pattern,
                target_runtime_id=button.runtime_id,
                allow_mouse_fallback=self.config.allow_mouse_fallback,
            )
        except UIAError as exc:
            return CycleResult(
                action="invoke_failed",
                message=f"Failed to invoke Resume button: {exc}",
                sleep_seconds=self.config.poll_interval_seconds,
                limit_status=status,
                target_resume_at=target_at,
                button=button,
            )

        if not invoke_res.ok:
            return CycleResult(
                action="invoke_failed",
                message=f"Resume button invocation rejected: {invoke_res.error}",
                sleep_seconds=self.config.poll_interval_seconds,
                limit_status=status,
                target_resume_at=target_at,
                button=button,
            )

        # Keep _scheduled_resume_at intact until the next poll confirms the Goal actually resumed,
        # so if Click #1 only dismissed the quota card, Click #2 retries after min_click_interval_seconds
        # instead of falling back to a 600s wait or double-counting resumes_performed.
        self._last_click_at = now
        self._awaiting_resume_confirmation = True
        self._window_click_attempts += 1
        return CycleResult(
            action="resumed",
            message=(
                f"Invoked Resume Goal via {invoke_res.method} on button "
                f"'{invoke_res.button_name or button.searchable_label}' "
                f"({reason}; attempt {self._window_click_attempts}/{self.config.max_retries_per_window}, "
                f"confirmed resumes so far: {self.resumes_performed})."
            ),
            sleep_seconds=max(self.config.post_click_settle_seconds, 5),
            limit_status=status,
            target_resume_at=target_at,
            button=button,
        )

    def run_forever(self, once: bool = False) -> int:
        lock_path = Path(self.config.lock_file) if self.config.lock_file else None
        with InstanceLock(lock_path), KeepAwakeGuard(self.config.keep_awake, self.config.keep_display_awake):
            logger.info(
                "Started codex-goal-resumer (poll=%ss, buffer=%ss, max_resumes=%s, dry_run=%s).",
                self.config.poll_interval_seconds,
                self.config.reset_buffer_seconds,
                self.config.max_resumes or "unlimited",
                self.config.dry_run,
            )
            try:
                while True:
                    result = self.run_cycle()
                    if result.action in (
                        "uia_error",
                        "uia_empty",
                        "window_minimized",
                        "invoke_failed",
                        "button_not_found",
                    ):
                        logger.warning("[%s] %s", result.action, result.message)
                    else:
                        logger.info("[%s] %s", result.action, result.message)

                    if once or result.action == "max_resumes_reached":
                        return 0
                    if result.sleep_seconds > 0:
                        self.sleeper(result.sleep_seconds)
            except KeyboardInterrupt:
                logger.info("Interrupted by user (Ctrl+C). Exiting cleanly.")
                return 0
