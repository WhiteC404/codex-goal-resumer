"""Unit tests for rate-limit parsing and safe Resume Goal button selection."""

from __future__ import annotations

import unittest
from datetime import datetime

from codex_goal_resumer.parser import (
    UIAButton,
    UIARect,
    extract_goal_bar_label,
    is_forbidden_button,
    parse_limit_status,
    select_resume_button,
)


class ParserTests(unittest.TestCase):
    def test_parses_zh_cn_codex_desktop_banner_and_popup(self) -> None:
        now = datetime(2026, 11, 28, 2, 3, 0)
        texts = [
            "你已达到使用上限。升级套餐或充值额度以继续，或在 04:46后重试。",
            "目标使用受限 繼續自我檢查和迭代，每次迭代前請做好備份和git提交 • 4h 43m 49s",
            "Codex 和工作使用额度已用完",
            "你的速率限制将于 04:46 重置。立即升级，或使用一次速率限制重置机会。",
        ]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertEqual(status.source, "clock_time")
        self.assertEqual(status.reset_at, datetime(2026, 11, 28, 4, 46, 0))

    def test_rolls_clock_time_across_midnight(self) -> None:
        now = datetime(2026, 11, 28, 23, 50, 0)
        texts = ["你的速率限制将于 04:46 重置。"]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertEqual(status.reset_at, datetime(2026, 11, 29, 4, 46, 0))

    def test_keeps_recent_past_reset_time_within_grace_window(self) -> None:
        now = datetime(2026, 11, 28, 4, 50, 0)
        texts = ["目标使用受限", "你的速率限制将于 04:46 重置。"]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertEqual(status.reset_at, datetime(2026, 11, 28, 4, 46, 0))

    def test_parses_english_12h_clock_time(self) -> None:
        now = datetime(2026, 11, 28, 12, 10, 0)
        texts = ["You've reached your usage limit. Try again at 4:46 PM."]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertEqual(status.reset_at, datetime(2026, 11, 28, 16, 46, 0))

    def test_does_not_misread_goal_elapsed_runtime_as_reset_countdown(self) -> None:
        now = datetime(2026, 11, 28, 2, 3, 0)
        texts = [
            "目标使用受限 繼續自我檢查和迭代 • 4h 43m 49s",
        ]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertIsNone(status.reset_at)
        self.assertEqual(status.source, "none")

    def test_parses_explicit_relative_reset_duration(self) -> None:
        now = datetime(2026, 11, 28, 2, 0, 0)
        texts = ["Goal rate limited. Resets in 2h 15m."]
        status = parse_limit_status(texts, now=now)
        self.assertTrue(status.is_limited)
        self.assertEqual(status.source, "relative_duration")
        self.assertEqual(status.reset_at, datetime(2026, 11, 28, 4, 15, 0))

    def test_ignores_timestamps_when_not_rate_limited(self) -> None:
        now = datetime(2026, 11, 28, 2, 0, 0)
        texts = ["Build finished at 04:46", "Commit pushed successfully"]
        status = parse_limit_status(texts, now=now)
        self.assertFalse(status.is_limited)
        self.assertIsNone(status.reset_at)

    def test_selects_resume_goal_and_blocks_forbidden_buttons(self) -> None:
        buttons = [
            UIAButton(runtime_id="1", name="删除目标", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="2", name="重置使用量", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="3", name="升级", is_enabled=True, supports_invoke=True),
            UIAButton(
                runtime_id="4",
                name="继续目标",
                is_enabled=True,
                supports_invoke=True,
                rect=UIARect(100, 200, 32, 32),
            ),
            UIAButton(runtime_id="5", name="继续", is_enabled=True, supports_invoke=True),
        ]
        self.assertTrue(is_forbidden_button(buttons[0]))
        self.assertTrue(is_forbidden_button(buttons[1]))
        self.assertTrue(is_forbidden_button(buttons[2]))

        selected, reason = select_resume_button(buttons)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.runtime_id, "4")
        self.assertIn("tier-1", reason)

    def test_custom_pattern_still_respects_safety_denylist(self) -> None:
        buttons = [
            UIAButton(runtime_id="1", name="重置使用量", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="2", name="Play Goal", is_enabled=True, supports_invoke=True),
        ]
        selected, _ = select_resume_button(buttons, custom_pattern="重置|Play")
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.runtime_id, "2")

    def test_never_selects_windows_title_bar_restore_or_caption_buttons(self) -> None:
        buttons = [
            UIAButton(runtime_id="1", name="最小化", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="2", name="恢复", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="3", name="关闭", is_enabled=True, supports_invoke=True),
        ]
        self.assertTrue(is_forbidden_button(buttons[0]))
        self.assertTrue(is_forbidden_button(buttons[1]))
        self.assertTrue(is_forbidden_button(buttons[2]))
        selected, _ = select_resume_button(buttons)
        self.assertIsNone(selected)

        # Goal-specific "恢复目标" must still remain selectable.
        goal_btn = UIAButton(runtime_id="4", name="恢复目标", is_enabled=True, supports_invoke=True)
        self.assertFalse(is_forbidden_button(goal_btn))
        selected2, _ = select_resume_button([*buttons, goal_btn])
        self.assertIsNotNone(selected2)
        assert selected2 is not None
        self.assertEqual(selected2.runtime_id, "4")

    def test_running_goal_overrides_stale_history_banner_and_never_matches_goal_prompt_text(self) -> None:
        now = datetime(2026, 11, 28, 15, 18, 0)
        texts = [
            "你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",
            "目標已暫停，測試程序與本輪啟動的本機服務皆已停止。",
        ]
        buttons = [
            UIAButton(
                runtime_id="1",
                name="进行中的目标 繼續自我檢查和迭代，每次迭代前請做好備份和git提交 7h 9m 55s",
                is_enabled=True,
                supports_invoke=True,
            ),
            UIAButton(runtime_id="2", name="清除目标", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="3", name="暂停目标", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="4", name="编辑目标", is_enabled=True, supports_invoke=True),
        ]

        status = parse_limit_status(texts, now=now, buttons=buttons)
        self.assertFalse(status.is_limited)

        selected, _ = select_resume_button(buttons)
        self.assertIsNone(selected)

    def test_detects_rate_limit_from_goal_bar_button_when_paused(self) -> None:
        now = datetime(2026, 11, 28, 2, 22, 0)
        texts = ["你的速率限制将于 04:46 重置。立即升级，或使用一次速率限制重置机会。"]
        buttons = [
            UIAButton(
                runtime_id="1",
                name="目标使用受限 繼續自我檢查和迭代 4h 43m 49s",
                is_enabled=True,
                supports_invoke=True,
            ),
            UIAButton(runtime_id="2", name="清除目标", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="3", name="恢复目标", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="4", name="编辑目标", is_enabled=True, supports_invoke=True),
        ]
        status = parse_limit_status(texts, now=now, buttons=buttons)
        self.assertTrue(status.is_limited)
        self.assertIn("目标使用受限", status.matched_indicators)
        self.assertEqual(status.reset_at, datetime(2026, 11, 28, 4, 46, 0))

        selected, _ = select_resume_button(buttons)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.runtime_id, "3")

    def test_ignores_stray_clock_times_in_chat_history_and_prefers_bottom_quota_popup(self) -> None:
        now = datetime(2026, 11, 29, 6, 21, 0)
        buttons = [
            UIAButton(runtime_id="1", name="目标使用受限 迭代 5h 0m", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="2", name="恢复目标", is_enabled=True, supports_invoke=True),
        ]

        # Stray chat history timestamp with no reset context must NEVER produce a 17-hour wait.
        stray_only = [
            "在 23:46 完成了上一轮备份，at 23:46 ran tests",
            "你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",
        ]
        s1 = parse_limit_status(stray_only, now=now, buttons=buttons)
        self.assertTrue(s1.is_limited)
        self.assertIsNone(s1.reset_at)

        # When bottom quota popup is present alongside an older reset message above, bottom wins.
        with_popup = [
            "你的速率限制将于 23:46 重置。",
            "在 23:46 完成了上一轮备份",
            "你的速率限制将于 11:20 重置。立即升级，或使用一次速率限制重置机会。",
        ]
        s2 = parse_limit_status(with_popup, now=now, buttons=buttons)
        self.assertTrue(s2.is_limited)
        self.assertEqual(s2.reset_at, datetime(2026, 11, 29, 11, 20, 0))

    def test_ignores_stale_cached_clock_time_rolling_18_hours_to_tomorrow(self) -> None:
        # Exact reproduction of 2026-12-03 10:13 seeing stale 04:08 popup from the prior window.
        now = datetime(2026, 12, 3, 10, 13, 35)
        texts = [
            "你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",
            "你的速率限制将于 04:08 重置。立即升级，或使用一次速率限制重置机会。",
        ]
        buttons = [
            UIAButton(runtime_id="1", name="已暂停的目标 繼續自我檢查和迭代 14h 28m 43s", is_enabled=True, supports_invoke=True),
            UIAButton(runtime_id="2", name="恢复目标", is_enabled=True, supports_invoke=True),
        ]
        status = parse_limit_status(texts, now=now, buttons=buttons)
        self.assertTrue(status.is_limited)
        self.assertIsNone(status.reset_at)
        self.assertEqual(status.source, "stale_clock_time")

        self.assertTrue(is_forbidden_button(buttons[0]))
        self.assertEqual(extract_goal_bar_label(buttons), buttons[0].name)
        selected, _ = select_resume_button(buttons)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected.runtime_id, "2")


if __name__ == "__main__":
    unittest.main()
