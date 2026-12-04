"""Windows UI Automation bridge client backed by PowerShell 7 (`pwsh`)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .parser import UIAButton, UIARect, WindowSnapshot


class UIAError(RuntimeError):
    """Raised when the Windows UI Automation bridge fails."""


@dataclass(frozen=True)
class InvokeResult:
    ok: bool
    method: str = ""
    button_name: str = ""
    error: str = ""


class UIABackend(Protocol):
    def snapshot(
        self,
        process_pattern: str,
        title_pattern: str,
        max_elements: int = 2500,
        auto_restore_window: bool = False,
    ) -> list[WindowSnapshot]: ...

    def invoke_button(
        self,
        process_pattern: str,
        title_pattern: str,
        target_runtime_id: str,
        allow_mouse_fallback: bool = False,
    ) -> InvokeResult: ...


def _default_bridge_script() -> Path:
    return Path(__file__).resolve().parent / "scripts" / "uia_bridge.ps1"


def _resolve_powershell_exe() -> str:
    # Require PowerShell 7+ (pwsh); never fall back to Windows PowerShell 5.1.
    for candidate in ("pwsh.exe", "pwsh"):
        found = shutil.which(candidate)
        if found:
            return found
    raise UIAError("PowerShell 7 (`pwsh`) was not found on PATH. Please install PowerShell 7+.")


def _parse_snapshot_payload(payload: dict) -> list[WindowSnapshot]:
    windows: list[WindowSnapshot] = []
    for raw_win in payload.get("windows", []):
        buttons: list[UIAButton] = []
        for raw_btn in raw_win.get("buttons", []):
            raw_rect = raw_btn.get("rect") or {}
            buttons.append(
                UIAButton(
                    runtime_id=str(raw_btn.get("runtime_id") or ""),
                    name=str(raw_btn.get("name") or ""),
                    help_text=str(raw_btn.get("help_text") or ""),
                    automation_id=str(raw_btn.get("automation_id") or ""),
                    class_name=str(raw_btn.get("class_name") or ""),
                    is_enabled=bool(raw_btn.get("is_enabled", False)),
                    is_offscreen=bool(raw_btn.get("is_offscreen", False)),
                    supports_invoke=bool(raw_btn.get("supports_invoke", False)),
                    rect=UIARect(
                        x=int(raw_rect.get("x", 0)),
                        y=int(raw_rect.get("y", 0)),
                        width=int(raw_rect.get("width", 0)),
                        height=int(raw_rect.get("height", 0)),
                    ),
                )
            )
        windows.append(
            WindowSnapshot(
                window_title=str(raw_win.get("window_title") or ""),
                process_name=str(raw_win.get("process_name") or ""),
                process_id=int(raw_win.get("process_id") or 0),
                texts=tuple(str(t) for t in raw_win.get("texts", []) if str(t).strip()),
                buttons=tuple(buttons),
                is_minimized=bool(raw_win.get("is_minimized", False)),
            )
        )
    return windows


class PowerShellUIABackend:
    """Executes uia_bridge.ps1 via PowerShell 7 (`pwsh`) to inspect and invoke UIA controls."""

    def __init__(
        self,
        script_path: Path | None = None,
        powershell_exe: str | None = None,
        timeout_seconds: int = 20,
    ) -> None:
        self.script_path = script_path or _default_bridge_script()
        self.powershell_exe = powershell_exe
        self.timeout_seconds = timeout_seconds

    def _run_bridge(self, args: list[str]) -> dict:
        if sys.platform != "win32":
            raise UIAError("Windows UI Automation is only supported on Windows.")
        if not self.script_path.is_file():
            raise UIAError(f"UIA bridge script not found: {self.script_path}")

        pwsh_exe = self.powershell_exe or _resolve_powershell_exe()
        cmd = [
            pwsh_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.script_path),
            *args,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise UIAError(f"UIA bridge timed out after {self.timeout_seconds}s") from exc
        except OSError as exc:
            raise UIAError(f"Failed to launch PowerShell UIA bridge: {exc}") from exc

        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise UIAError(f"UIA bridge exited with code {proc.returncode}: {stderr or stdout}")
        if not stdout:
            raise UIAError(f"UIA bridge returned empty output. stderr={stderr}")

        # Extract the last JSON object line in case PowerShell printed preamble text.
        json_line = stdout.splitlines()[-1]
        try:
            data = json.loads(json_line)
        except json.JSONDecodeError as exc:
            raise UIAError(f"Invalid JSON from UIA bridge: {exc}; output={stdout[:300]}") from exc

        if not isinstance(data, dict):
            raise UIAError("UIA bridge returned non-object JSON payload.")
        return data

    def snapshot(
        self,
        process_pattern: str,
        title_pattern: str,
        max_elements: int = 2500,
        auto_restore_window: bool = False,
    ) -> list[WindowSnapshot]:
        args = [
            "-Action",
            "snapshot",
            "-ProcessPattern",
            process_pattern,
            "-TitlePattern",
            title_pattern,
            "-MaxElements",
            str(max_elements),
        ]
        if auto_restore_window:
            args.append("-AutoRestoreMinimized")
        payload = self._run_bridge(args)
        return _parse_snapshot_payload(payload)

    def invoke_button(
        self,
        process_pattern: str,
        title_pattern: str,
        target_runtime_id: str,
        allow_mouse_fallback: bool = False,
    ) -> InvokeResult:
        args = [
            "-Action",
            "invoke",
            "-ProcessPattern",
            process_pattern,
            "-TitlePattern",
            title_pattern,
            "-TargetRuntimeId",
            target_runtime_id,
        ]
        if allow_mouse_fallback:
            args.append("-AllowMouseFallback")

        payload = self._run_bridge(args)
        return InvokeResult(
            ok=bool(payload.get("ok", False)),
            method=str(payload.get("method") or ""),
            button_name=str(payload.get("button_name") or ""),
            error=str(payload.get("error") or ""),
        )
