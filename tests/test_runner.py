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

    def snapshot(
        self,
        process_pattern: str,
        title_pattern: str,
        max_elements: int = 2500,
    ) -> list[WindowSnapshot]:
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

        # At 04:48 (buffer reached)
        clock.advance(60)
        r3 = runner.run_cycle()
        self.assertEqual(r3.action, "resumed")
        self.assertEqual(backend.invoked_runtime_ids, ["20"])
        self.assertEqual(runner.resumes_performed, 1)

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
        cfg = AppConfig(reset_buffer_seconds=60, min_click_interval_seconds=180, max_resumes=1)
        runner = GoalResumerRunner(cfg, backend, clock=clock, sleeper=lambda _: None)

        r1 = runner.run_cycle()
        self.assertEqual(r1.action, "resumed")
        self.assertEqual(runner.resumes_performed, 1)

        # Immediately still showing limit -> max_resumes reached
        clock.advance(10)
        r2 = runner.run_cycle()
        self.assertEqual(r2.action, "max_resumes_reached")
        self.assertEqual(len(backend.invoked_runtime_ids), 1)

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
