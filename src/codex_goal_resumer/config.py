"""Configuration schema and JSON loader."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class AppConfig:
    """Runtime settings for the Goal resumer watcher."""

    process_pattern: str = "^(ChatGPT|Codex)$"
    title_pattern: str = ""
    poll_interval_seconds: int = 30
    reset_buffer_seconds: int = 120
    fallback_wait_seconds: int = 600
    min_click_interval_seconds: int = 60
    post_click_settle_seconds: int = 20
    max_retries_per_window: int = 5
    max_reset_horizon_hours: float = 6.5
    max_resumes: int = 0
    button_name_pattern: str | None = None
    allow_mouse_fallback: bool = False
    auto_restore_window: bool = False
    keep_awake: bool = False
    keep_display_awake: bool = False
    dry_run: bool = False
    max_elements: int = 2500
    uia_timeout_seconds: int = 20
    log_file: str | None = None
    lock_file: str | None = None

    def validate(self) -> None:
        if self.poll_interval_seconds < 5:
            raise ValueError("poll_interval_seconds must be >= 5")
        if self.reset_buffer_seconds < 0:
            raise ValueError("reset_buffer_seconds must be >= 0")
        if self.fallback_wait_seconds < 30:
            raise ValueError("fallback_wait_seconds must be >= 30")
        if self.min_click_interval_seconds < 10:
            raise ValueError("min_click_interval_seconds must be >= 10")
        if self.post_click_settle_seconds < 0:
            raise ValueError("post_click_settle_seconds must be >= 0")
        if self.max_retries_per_window < 1:
            raise ValueError("max_retries_per_window must be >= 1")
        if self.max_reset_horizon_hours < 0:
            raise ValueError("max_reset_horizon_hours must be >= 0 (0 disables horizon guard)")
        if self.max_resumes < 0:
            raise ValueError("max_resumes must be >= 0 (0 means unlimited)")
        if self.max_elements < 100:
            raise ValueError("max_elements must be >= 100")
        if self.uia_timeout_seconds < 5:
            raise ValueError("uia_timeout_seconds must be >= 5")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_config(path: Path | str | None) -> AppConfig:
    """Load configuration from a JSON file if provided, returning defaults otherwise."""
    if path is None:
        cfg = AppConfig()
        cfg.validate()
        return cfg

    config_path = Path(path)
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Config file must contain a JSON object: {config_path}")

    valid_fields = set(AppConfig.__dataclass_fields__.keys())
    unknown = sorted(set(raw.keys()) - valid_fields)
    if unknown:
        raise ValueError(f"Unknown config fields: {', '.join(unknown)}")

    cfg = AppConfig(**raw)
    cfg.validate()
    return cfg
