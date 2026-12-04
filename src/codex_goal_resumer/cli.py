"""Command-line interface for codex-goal-resumer."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import AppConfig, load_config
from .parser import is_forbidden_button, parse_limit_status, select_resume_button
from .runner import GoalResumerRunner
from .uia_client import PowerShellUIABackend, UIAError


def _setup_logging(log_file: str | None, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-goal-resumer",
        description=(
            "Lightweight Windows UI Automation watcher that waits for OpenAI Codex / ChatGPT "
            "Desktop 5-hour rate-limit resets and safely resumes paused Goals."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=str, default=None, help="Path to JSON config file.")
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Read-only inspection: dump matched windows, parsed limit status, and visible buttons.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single poll/decision cycle and exit.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="Log intended clicks without invoking any UI buttons.",
    )
    parser.add_argument(
        "--process-pattern",
        type=str,
        default=None,
        help="Regex matching target process names (default: ^(ChatGPT|Codex)$).",
    )
    parser.add_argument(
        "--title-pattern",
        type=str,
        default=None,
        help="Optional regex that window title must also match (default: empty / any title).",
    )
    parser.add_argument(
        "--button-pattern",
        type=str,
        default=None,
        help="Custom regex to match the Resume Goal button Name/HelpText/AutomationId.",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=None,
        help="Polling interval in seconds (default: 30).",
    )
    parser.add_argument(
        "--reset-buffer",
        type=int,
        default=None,
        help="Extra wait buffer in seconds after reset timestamp (default: 120).",
    )
    parser.add_argument(
        "--max-resumes",
        type=int,
        default=None,
        help="Maximum confirmed automatic resumes before exiting; 0 means unlimited (default: 0).",
    )
    parser.add_argument(
        "--allow-mouse-fallback",
        action="store_true",
        default=None,
        help="Allow falling back to coordinate click if UIA InvokePattern is unsupported.",
    )
    parser.add_argument(
        "--auto-restore-window",
        action="store_true",
        default=None,
        help="Restore minimized target windows in the background (SW_SHOWNOACTIVATE) so Chromium updates UIA.",
    )
    parser.add_argument(
        "--keep-awake",
        action="store_true",
        default=None,
        help="Suppress Windows system sleep while running (allows display to turn off).",
    )
    parser.add_argument(
        "--keep-display-awake",
        action="store_true",
        default=None,
        help="Also force the display to stay on (adds ES_DISPLAY_REQUIRED).",
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=None,
        help="Optional log file path.",
    )
    parser.add_argument(
        "--lock-file",
        type=str,
        default=None,
        help="Optional single-instance lock file path.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def apply_cli_overrides(cfg: AppConfig, args: argparse.Namespace) -> AppConfig:
    if args.process_pattern is not None:
        cfg.process_pattern = args.process_pattern
    if args.title_pattern is not None:
        cfg.title_pattern = args.title_pattern
    if args.button_pattern is not None:
        cfg.button_name_pattern = args.button_pattern
    if args.poll_interval is not None:
        cfg.poll_interval_seconds = args.poll_interval
    if args.reset_buffer is not None:
        cfg.reset_buffer_seconds = args.reset_buffer
    if args.max_resumes is not None:
        cfg.max_resumes = args.max_resumes
    if args.allow_mouse_fallback is not None:
        cfg.allow_mouse_fallback = args.allow_mouse_fallback
    if args.auto_restore_window is not None:
        cfg.auto_restore_window = args.auto_restore_window
    if args.keep_awake is not None:
        cfg.keep_awake = args.keep_awake
    if args.keep_display_awake is not None:
        cfg.keep_display_awake = args.keep_display_awake
    if args.dry_run is not None:
        cfg.dry_run = args.dry_run
    if args.log_file is not None:
        cfg.log_file = args.log_file
    if args.lock_file is not None:
        cfg.lock_file = args.lock_file
    cfg.validate()
    return cfg


def run_inspect(cfg: AppConfig, backend: PowerShellUIABackend) -> int:
    try:
        windows = backend.snapshot(
            process_pattern=cfg.process_pattern,
            title_pattern=cfg.title_pattern,
            max_elements=cfg.max_elements,
            auto_restore_window=cfg.auto_restore_window,
        )
    except UIAError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if not windows:
        print(
            f"No matching top-level windows found "
            f"(process~/{cfg.process_pattern}/, title~/{cfg.title_pattern}/)."
        )
        print("Tip: ensure the ChatGPT / Codex window is open and not minimized to the system tray.")
        return 0

    now = datetime.now()
    for idx, win in enumerate(windows, start=1):
        status = parse_limit_status(
            win.texts,
            now=now,
            buttons=win.buttons,
            max_reset_horizon_hours=cfg.max_reset_horizon_hours,
        )
        candidate, reason = select_resume_button(win.buttons, custom_pattern=cfg.button_name_pattern)

        print(
            f"=== Window #{idx}: '{win.window_title}' "
            f"(PID={win.process_id}, Proc={win.process_name}, Minimized={win.is_minimized}) ==="
        )
        if win.is_minimized:
            print("WARNING: Window is minimized! Restore it on desktop so Chromium exposes its UI tree.")
        print(f"Texts collected: {len(win.texts)} | Buttons collected: {len(win.buttons)}")
        print(f"Rate limited   : {status.is_limited}")
        if status.matched_indicators:
            print(f"Indicators     : {', '.join(status.matched_indicators)}")
        if status.reset_at:
            print(
                f"Parsed reset   : {status.reset_at.strftime('%Y-%m-%d %H:%M:%S')} "
                f"(source={status.source}, raw='{status.raw_reset_text}')"
            )
        elif status.source == "stale_clock_time":
            print(f"Ignored stale  : raw='{status.raw_reset_text}' (exceeds max_reset_horizon_hours={cfg.max_reset_horizon_hours}h)")
        print(
            f"Resume button  : "
            f"{candidate.searchable_label or candidate.runtime_id if candidate else 'NONE'} ({reason})"
        )

        print("\nRelevant text snippets:")
        shown_texts = 0
        for text in win.texts:
            if any(k in text.lower() for k in ("目标", "目標", "上限", "限制", "重置", "重试", "重試", "额度", "額度", "limit", "reset", "goal", "resume")):
                print(f"  - {text}")
                shown_texts += 1
                if shown_texts >= 20:
                    break
        if shown_texts == 0:
            print("  (none matched rate-limit/goal keywords)")

        print("\nDetected buttons:")
        for btn in win.buttons:
            flags = []
            if not btn.is_enabled:
                flags.append("DISABLED")
            if btn.is_offscreen:
                flags.append("OFFSCREEN")
            if btn.supports_invoke:
                flags.append("INVOKE")
            if is_forbidden_button(btn):
                flags.append("FORBIDDEN")
            if candidate and btn.runtime_id == candidate.runtime_id:
                flags.append("SELECTED")
            flag_str = ",".join(flags) if flags else "-"
            print(
                f"  - [{flag_str}] Name='{btn.name}' Help='{btn.help_text}' "
                f"AutoId='{btn.automation_id}' Rect=({btn.rect.x},{btn.rect.y},{btn.rect.width}x{btn.rect.height}) "
                f"Id={btn.runtime_id}"
            )
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config)
        cfg = apply_cli_overrides(cfg, args)
    except Exception as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        return 2

    backend = PowerShellUIABackend(timeout_seconds=cfg.uia_timeout_seconds)
    if args.inspect:
        return run_inspect(cfg, backend)

    _setup_logging(cfg.log_file, args.verbose)
    runner = GoalResumerRunner(config=cfg, backend=backend)
    try:
        return runner.run_forever(once=args.once)
    except RuntimeError as exc:
        logging.getLogger("codex_goal_resumer").error("%s", exc)
        return 1
