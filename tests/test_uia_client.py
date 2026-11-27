"""Unit tests for UIA payload deserialization and configuration validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_goal_resumer.config import AppConfig, load_config
from codex_goal_resumer.uia_client import UIAError, _parse_snapshot_payload, _resolve_powershell_exe


class UIAClientAndConfigTests(unittest.TestCase):
    def test_parses_bridge_snapshot_payload(self) -> None:
        payload = {
            "windows": [
                {
                    "window_title": "ChatGPT",
                    "process_name": "ChatGPT",
                    "process_id": 4321,
                    "texts": ["目标使用受限", "   ", "你的速率限制将于 04:46 重置。"],
                    "buttons": [
                        {
                            "runtime_id": "42,100,1",
                            "name": "继续目标",
                            "help_text": "Resume goal",
                            "automation_id": "goal-resume-btn",
                            "class_name": "Button",
                            "is_enabled": True,
                            "is_offscreen": False,
                            "supports_invoke": True,
                            "rect": {"x": 10, "y": 20, "width": 30, "height": 30},
                        }
                    ],
                }
            ]
        }
        windows = _parse_snapshot_payload(payload)
        self.assertEqual(len(windows), 1)
        win = windows[0]
        self.assertEqual(win.window_title, "ChatGPT")
        self.assertEqual(win.texts, ("目标使用受限", "你的速率限制将于 04:46 重置。"))
        self.assertEqual(len(win.buttons), 1)
        self.assertTrue(win.buttons[0].supports_invoke)
        self.assertEqual(win.buttons[0].rect.width, 30)

    def test_config_loads_example_and_rejects_unknown_fields(self) -> None:
        example_path = Path(__file__).resolve().parents[1] / "config.example.json"
        cfg = load_config(example_path)
        self.assertIsInstance(cfg, AppConfig)
        self.assertEqual(cfg.reset_buffer_seconds, 120)

        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"unknown_option": 123}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad)

    def test_requires_pwsh_and_never_falls_back_to_powershell5(self) -> None:
        with patch("codex_goal_resumer.uia_client.shutil.which", return_value=None):
            with self.assertRaises(UIAError):
                _resolve_powershell_exe()

        with patch("codex_goal_resumer.uia_client.shutil.which", side_effect=lambda name: "C:/pwsh.exe" if name == "pwsh.exe" else None):
            self.assertEqual(_resolve_powershell_exe(), "C:/pwsh.exe")


if __name__ == "__main__":
    unittest.main()
