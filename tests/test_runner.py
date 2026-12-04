"""Unit tests for GoalResumerRunner state transitions and safety guards."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from codex_goal_resumer.config import AppConfig
from codex_goal_resumer.parser import UIAButton, UIARect, WindowSnapshot
from codex_goal_resumer.runner import GoalResumerRunner, InstanceLock
from codex_goal_resumer.uia_client import InvokeResult


class FakeBackend:
    def __init__(self, windows: list[WindowSnapshot], invoke_ok: bool = True) -> None:
        self.windows = windows
        self.invoke_ok = invoke_ok
        self.invoked_runtime_ids: list[str] = []
        self.last_auto_restore_window = False

    def snapshot(
        self,
        process_pattern: str,
        title_pattern: str,
        max_elements: int = 2500,
        auto_restore_window: bool = False,
    ) -> list[WindowSnapshot]:
        self.last_auto_restore_window = auto_restore_window
        return list(self.windows)

    def invoke_button(
        self,
        process_pattern: str,
        title_pattern: str,
        target_runtime_id: str,
        allow_mouse_fallback: bool = False,
    ) -> InvokeResult:
        self.invoked_runtime_ids.append(target_runtime_id)
        if not self.invoke_ok:
            return InvokeResult(ok=False, error="simulated invoke failure")
        return InvokeResult(ok=True, method="uia_invoke", button_name="继续目标")


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class RunnerTests(unittest.TestCase):
    def _limited_window(self) -> WindowSnapshot:
        return WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=(
                "目标使用受限",
                "你的速率限制将于 04:46 重置。",
            ),
            buttons=(
                UIAButton(runtime_id="10", name="重置使用量", is_enabled=True, supports_invoke=True),
                UIAButton(
                    runtime_id="20",
                    name="继续目标",
                    is_enabled=True,
                    supports_invoke=True,
                    rect=UIARect(800, 300, 28, 28),
                ),
            ),
        )

    def test_waits_until_reset_plus_buffer_then_resumes(self) -> None:
        clock = FakeClock(datetime(2026, 11, 28, 4, 40, 0))
        backend = FakeBackend([self._limited_window()])
        cfg = AppConfig(reset_buffer_seconds=120, min_click_interval_seconds=180, max_resumes=3)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        # Before reset (04:40 < 04:48)
        r1 = runner.run_cycle()
        self.assertEqual(r1.action, "waiting_reset")
        self.assertEqual(r1.target_resume_at, datetime(2026, 11, 28, 4, 48, 0))
        self.assertEqual(backend.invoked_runtime_ids, [])

        # At 04:47 (after 04:46 reset, but still inside 120s buffer)
        clock.advance(420)
        r2 = runner.run_cycle()
        self.assertEqual(r2.action, "waiting_reset")
        self.assertEqual(backend.invoked_runtime_ids, [])

        # At 04:48 (buffer reached) -> invokes button; resume count confirmed once Goal leaves limited state
        clock.advance(60)
        r3 = runner.run_cycle()
        self.assertEqual(r3.action, "resumed")
        self.assertEqual(backend.invoked_runtime_ids, ["20"])
        self.assertEqual(runner.resumes_performed, 0)

        # Next poll sees Goal actively running -> confirmed resume #1
        backend.windows = [self._running_window()]
        clock.advance(20)
        r4 = runner.run_cycle()
        self.assertEqual(r4.action, "watching")
        self.assertEqual(runner.resumes_performed, 1)

    def _running_window(self) -> WindowSnapshot:
        return WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",),
            buttons=(
                UIAButton(runtime_id="1", name="进行中的目标 繼續自我檢查 5h 0m", is_enabled=True, supports_invoke=True),
                UIAButton(runtime_id="2", name="暂停目标", is_enabled=True, supports_invoke=True),
            ),
        )

    def _limited_without_popup_window(self) -> WindowSnapshot:
        return WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",),
            buttons=(
                UIAButton(runtime_id="1", name="目标使用受限 繼續自我檢查 5h 0m", is_enabled=True, supports_invoke=True),
                UIAButton(
                    runtime_id="20",
                    name="恢复目标",
                    is_enabled=True,
                    supports_invoke=True,
                    rect=UIARect(800, 300, 28, 28),
                ),
            ),
        )

    def test_dry_run_never_invokes_backend(self) -> None:
        clock = FakeClock(datetime(2026, 11, 28, 4, 49, 0))
        backend = FakeBackend([self._limited_window()])
        cfg = AppConfig(reset_buffer_seconds=120, dry_run=True)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        res = runner.run_cycle()
        self.assertEqual(res.action, "dry_run_resume")
        self.assertEqual(backend.invoked_runtime_ids, [])
        self.assertEqual(runner.resumes_performed, 0)

    def test_respects_min_click_interval_and_max_resumes(self) -> None:
        clock = FakeClock(datetime(2026, 11, 28, 4, 49, 0))
        backend = FakeBackend([self._limited_window()])
        cfg = AppConfig(reset_buffer_seconds=60, min_click_interval_seconds=60, max_resumes=1)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        r1 = runner.run_cycle()
        self.assertEqual(r1.action, "resumed")

        # Transition to running confirms resume #1
        backend.windows = [self._running_window()]
        clock.advance(20)
        self.assertEqual(runner.run_cycle().action, "watching")
        self.assertEqual(runner.resumes_performed, 1)

        # Next rate-limit cycle hits max_resumes=1
        backend.windows = [self._limited_window()]
        clock.advance(60)
        r2 = runner.run_cycle()
        self.assertEqual(r2.action, "max_resumes_reached")
        self.assertEqual(len(backend.invoked_runtime_ids), 1)

    def test_unconfirmed_first_click_retries_fast_even_if_popup_disappears_and_counts_once(self) -> None:
        clock = FakeClock(datetime(2026, 12, 2, 18, 6, 0))
        win = WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("你的速率限制将于 18:04 重置。",),
            buttons=(
                UIAButton(runtime_id="1", name="目标使用受限 迭代 5h", is_enabled=True, supports_invoke=True),
                UIAButton(runtime_id="20", name="恢复目标", is_enabled=True, supports_invoke=True),
            ),
        )
        backend = FakeBackend([win])
        cfg = AppConfig(reset_buffer_seconds=120, min_click_interval_seconds=60, fallback_wait_seconds=600, max_resumes=3)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        # Click #1 only dismisses popup; Goal remains limited without popup.
        self.assertEqual(runner.run_cycle().action, "resumed")
        self.assertEqual(runner.resumes_performed, 0)

        backend.windows = [self._limited_without_popup_window()]
        clock.advance(20)
        # Must hit short click_cooldown (60s), NOT 600s fallback wait.
        r_cool = runner.run_cycle()
        self.assertEqual(r_cool.action, "click_cooldown")

        clock.advance(45)
        # Click #2 fires after 65s total and actually resumes the Goal.
        self.assertEqual(runner.run_cycle().action, "resumed")
        self.assertEqual(len(backend.invoked_runtime_ids), 2)

        backend.windows = [self._running_window()]
        clock.advance(20)
        self.assertEqual(runner.run_cycle().action, "watching")
        # Both clicks belong to a single reset cycle -> confirmed resumes == 1.
        self.assertEqual(runner.resumes_performed, 1)

    def test_backs_off_after_max_retries_per_window(self) -> None:
        clock = FakeClock(datetime(2026, 11, 28, 4, 49, 0))
        backend = FakeBackend([self._limited_window()])
        cfg = AppConfig(
            reset_buffer_seconds=60,
            min_click_interval_seconds=10,
            max_retries_per_window=2,
            fallback_wait_seconds=600,
            max_resumes=0,
        )
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        self.assertEqual(runner.run_cycle().action, "resumed")
        clock.advance(15)
        self.assertEqual(runner.run_cycle().action, "resumed")
        clock.advance(15)
        r_backoff = runner.run_cycle()
        self.assertEqual(r_backoff.action, "waiting_reset")
        self.assertEqual(len(backend.invoked_runtime_ids), 2)

    def test_releases_long_wait_when_quota_popup_disappears_for_two_polls(self) -> None:
        clock = FakeClock(datetime(2026, 12, 3, 10, 0, 0))
        popup_win = WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("你的速率限制将于 14:00 重置。",),
            buttons=(
                UIAButton(runtime_id="1", name="目标使用受限 迭代 5h", is_enabled=True, supports_invoke=True),
                UIAButton(runtime_id="20", name="恢复目标", is_enabled=True, supports_invoke=True),
            ),
        )
        backend = FakeBackend([popup_win])
        cfg = AppConfig(reset_buffer_seconds=120, min_click_interval_seconds=60)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        # Initial poll schedules 14:02
        r1 = runner.run_cycle()
        self.assertEqual(r1.action, "waiting_reset")
        self.assertEqual(r1.target_resume_at, datetime(2026, 12, 3, 14, 2, 0))

        # Popup vanishes while Goal stays paused with "恢复目标"
        backend.windows = [self._limited_without_popup_window()]
        clock.advance(30)
        self.assertEqual(runner.run_cycle().action, "waiting_reset")  # 1st missing poll keeps schedule

        clock.advance(30)
        # 2nd consecutive missing poll releases stale schedule and triggers resume immediately
        r3 = runner.run_cycle()
        self.assertEqual(r3.action, "resumed")
        self.assertEqual(backend.invoked_runtime_ids, ["20"])

    def test_empty_uia_snapshot_does_not_falsely_report_watching(self) -> None:
        clock = FakeClock(datetime(2026, 12, 3, 4, 15, 0))
        empty_win = WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("ChatGPT",),
            buttons=(),
            is_minimized=False,
        )
        backend = FakeBackend([empty_win])
        runner = GoalResumerRunner(AppConfig(), backend, clock=clock, sleeper=lambda _: None)
        res = runner.run_cycle()
        self.assertEqual(res.action, "uia_empty")

    def test_minimized_window_reports_warning_instead_of_watching(self) -> None:
        clock = FakeClock(datetime(2026, 12, 4, 13, 24, 0))
        minimized_win = WindowSnapshot(
            window_title="ChatGPT",
            process_name="ChatGPT",
            process_id=1234,
            texts=("你已达到使用上限。",),
            buttons=(
                UIAButton(runtime_id="1", name="进行中的目标 迭代 19h 3m 15s", is_enabled=True, supports_invoke=True),
                UIAButton(runtime_id="2", name="暂停目标", is_enabled=True, supports_invoke=True),
            ),
            is_minimized=True,
        )
        backend = FakeBackend([minimized_win])
        runner = GoalResumerRunner(
            AppConfig(auto_restore_window=True),
            backend,
            clock=clock,
            sleeper=lambda _: None,
        )
        res = runner.run_cycle()
        self.assertEqual(res.action, "window_minimized")
        self.assertTrue(backend.last_auto_restore_window)

    def test_watching_message_includes_live_goal_bar_label(self) -> None:
        clock = FakeClock(datetime(2026, 12, 4, 13, 30, 0))
        backend = FakeBackend([self._running_window()])
        runner = GoalResumerRunner(AppConfig(), backend, clock=clock, sleeper=lambda _: None)
        res = runner.run_cycle()
        self.assertEqual(res.action, "watching")
        self.assertIn("goal='进行中的目标 繼續自我檢查 5h 0m'", res.message)

    def test_click_cooldown_prevents_spam_clicks(self) -> None:
        clock = FakeClock(datetime(2026, 11, 28, 4, 49, 0))
        backend = FakeBackend([self._limited_window()])
        cfg = AppConfig(reset_buffer_seconds=60, min_click_interval_seconds=180, max_resumes=3)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        r1 = runner.run_cycle()
        self.assertEqual(r1.action, "resumed")

        clock.advance(30)
        r2 = runner.run_cycle()
        self.assertEqual(r2.action, "click_cooldown")
        self.assertEqual(len(backend.invoked_runtime_ids), 1)

    def test_instance_lock_cleans_stale_pid_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "test.lock"
            lock_path.write_text("99999999", encoding="utf-8")
            with InstanceLock(lock_path):
                self.assertTrue(lock_path.exists())
            self.assertFalse(lock_path.exists())


if __name__ == "__main__":
    unittest.main()
