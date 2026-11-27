#Requires -Version 7.0

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("snapshot", "invoke")]
    [string]$Action,

    [string]$ProcessPattern = "ChatGPT|Codex",
    [string]$TitlePattern = "ChatGPT|Codex",
    [string]$TargetRuntimeId = "",
    [int]$MaxElements = 2500,
    [switch]$AllowMouseFallback
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

$ForbiddenKeywords = @(
    "重置使用量", "重置用量", "重置额度", "重置額度", "reset usage", "instant reset",
    "升级", "升級", "upgrade",
    "删除", "刪除", "delete", "remove", "trash",
    "充值", "儲值", "top up", "add credits", "buy", "purchase", "billing",
    "cancel", "取消", "close", "关闭", "關閉", "sign out", "log out", "退出"
)

function Get-RuntimeIdString {
    param([System.Windows.Automation.AutomationElement]$Element)
    try {
        $rid = $Element.GetRuntimeId()
        if ($null -eq $rid) { return "" }
        return ($rid -join ",")
    } catch {
        return ""
    }
}

function Test-IsForbiddenLabel {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $false }
    $lower = $Text.ToLowerInvariant()
    foreach ($kw in $ForbiddenKeywords) {
        if ($lower.Contains(([string]$kw).ToLowerInvariant())) {
            return $true
        }
    }
    return $false
}

function Get-MatchingWindows {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Window
    )
    $allWindows = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
    $matched = New-Object System.Collections.Generic.List[object]

    if ($null -ne $allWindows) {
        foreach ($win in $allWindows) {
            if ($null -eq $win) { continue }
            try {
                $pidVal = $win.Current.ProcessId
                $title = [string]$win.Current.Name
                $proc = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
                $procName = if ($proc) { [string]$proc.ProcessName } else { "" }

                $procHit = ($ProcessPattern -ne "") -and ($procName -match $ProcessPattern)
                $titleHit = ($TitlePattern -ne "") -and ($title -match $TitlePattern)
                if ($procHit -or $titleHit) {
                    $matched.Add([pscustomobject]@{
                        Element     = $win
                        WindowTitle = $title
                        ProcessName = $procName
                        ProcessId   = $pidVal
                    })
                }
            } catch {
                continue
            }
        }
    }
    return ,$matched
}

function Get-SafeRect {
    param([System.Windows.Automation.AutomationElement]$Element)
    try {
        $r = $Element.Current.BoundingRectangle
        if ([double]::IsInfinity($r.X) -or [double]::IsNaN($r.X) -or
            [double]::IsInfinity($r.Y) -or [double]::IsNaN($r.Y) -or
            [double]::IsInfinity($r.Width) -or [double]::IsNaN($r.Width) -or
            [double]::IsInfinity($r.Height) -or [double]::IsNaN($r.Height)) {
            return @{ x = 0; y = 0; width = 0; height = 0 }
        }
        return @{
            x      = [int][Math]::Round($r.X)
            y      = [int][Math]::Round($r.Y)
            width  = [int][Math]::Round($r.Width)
            height = [int][Math]::Round($r.Height)
        }
    } catch {
        return @{ x = 0; y = 0; width = 0; height = 0 }
    }
}

function Invoke-MouseClickAt {
    param(
        [IntPtr]$WindowHandle,
        [int]$X,
        [int]$Y
    )
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class NativeInput {
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);

    public const int SW_RESTORE = 9;
    public const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    public const uint MOUSEEVENTF_LEFTUP = 0x0004;
}
"@
    if ($WindowHandle -ne [IntPtr]::Zero) {
        [void][NativeInput]::ShowWindow($WindowHandle, [NativeInput]::SW_RESTORE)
        [void][NativeInput]::SetForegroundWindow($WindowHandle)
        Start-Sleep -Milliseconds 150
    }

    $prev = New-Object NativeInput+POINT
    $hasPrev = [NativeInput]::GetCursorPos([ref]$prev)
    [void][NativeInput]::SetCursorPos($X, $Y)
    Start-Sleep -Milliseconds 50
    [NativeInput]::mouse_event([NativeInput]::MOUSEEVENTF_LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 40
    [NativeInput]::mouse_event([NativeInput]::MOUSEEVENTF_LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
    if ($hasPrev) {
        Start-Sleep -Milliseconds 50
        [void][NativeInput]::SetCursorPos($prev.X, $prev.Y)
    }
}

if ($Action -eq "snapshot") {
    $windowsOut = New-Object System.Collections.Generic.List[object]
    $matchedWindows = Get-MatchingWindows

    foreach ($mw in $matchedWindows) {
        if ($null -eq $mw) { continue }
        $texts = New-Object System.Collections.Generic.List[string]
        $seenTexts = New-Object System.Collections.Generic.HashSet[string]
        $buttons = New-Object System.Collections.Generic.List[object]

        try {
            $descendants = $mw.Element.FindAll(
                [System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.Condition]::TrueCondition
            )
            $limit = [Math]::Min($descendants.Count, $MaxElements)

            for ($i = 0; $i -lt $limit; $i++) {
                $el = $descendants[$i]
                try {
                    $ct = $el.Current.ControlType
                    $name = [string]$el.Current.Name

                    if ($ct -eq [System.Windows.Automation.ControlType]::Button) {
                        $helpText = [string]$el.Current.HelpText
                        $autoId = [string]$el.Current.AutomationId
                        $className = [string]$el.Current.ClassName
                        $isEnabled = [bool]$el.Current.IsEnabled
                        $isOffscreen = [bool]$el.Current.IsOffscreen

                        $supportsInvoke = $false
                        try {
                            $pat = $null
                            $supportsInvoke = $el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)
                        } catch {
                            $supportsInvoke = $false
                        }

                        $buttons.Add(@{
                            runtime_id      = (Get-RuntimeIdString -Element $el)
                            name            = $name
                            help_text       = $helpText
                            automation_id   = $autoId
                            class_name      = $className
                            is_enabled      = $isEnabled
                            is_offscreen    = $isOffscreen
                            supports_invoke = $supportsInvoke
                            rect            = (Get-SafeRect -Element $el)
                        })
                    } elseif (-not [string]::IsNullOrWhiteSpace($name)) {
                        $trimmed = $name.Trim()
                        if ($trimmed.Length -le 400 -and $seenTexts.Add($trimmed)) {
                            $texts.Add($trimmed)
                        }
                    }
                } catch {
                    continue
                }
            }
        } catch {
            # Ignore transient UIA tree refresh errors on a single window
        }

        $windowsOut.Add(@{
            window_title = $mw.WindowTitle
            process_name = $mw.ProcessName
            process_id   = $mw.ProcessId
            texts        = [string[]]@($texts.ToArray())
            buttons      = [object[]]@($buttons.ToArray())
        })
    }

    if ($windowsOut.Count -eq 0) {
        Write-Output '{"windows":[]}'
    } else {
        @{ windows = [object[]]@($windowsOut.ToArray()) } | ConvertTo-Json -Depth 6 -Compress
    }
    exit 0
}

if ($Action -eq "invoke") {
    if ([string]::IsNullOrWhiteSpace($TargetRuntimeId)) {
        @{ ok = $false; method = ""; button_name = ""; error = "TargetRuntimeId is required." } | ConvertTo-Json -Compress
        exit 0
    }

    $matchedWindows = Get-MatchingWindows
    $btnCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button
    )

    foreach ($mw in $matchedWindows) {
        if ($null -eq $mw) { continue }
        try {
            $buttons = $mw.Element.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
            foreach ($btn in $buttons) {
                $rid = Get-RuntimeIdString -Element $btn
                if ($rid -ne $TargetRuntimeId) { continue }

                $btnName = [string]$btn.Current.Name
                $btnHelp = [string]$btn.Current.HelpText
                $btnAutoId = [string]$btn.Current.AutomationId

                if ((Test-IsForbiddenLabel -Text "$btnName $btnHelp $btnAutoId")) {
                    @{ ok = $false; method = ""; button_name = $btnName; error = "Blocked by safety denylist." } | ConvertTo-Json -Compress
                    exit 0
                }
                if (-not $btn.Current.IsEnabled) {
                    @{ ok = $false; method = ""; button_name = $btnName; error = "Target button is disabled." } | ConvertTo-Json -Compress
                    exit 0
                }

                $pat = $null
                if ($btn.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
                    ([System.Windows.Automation.InvokePattern]$pat).Invoke()
                    @{ ok = $true; method = "uia_invoke"; button_name = $btnName; error = "" } | ConvertTo-Json -Compress
                    exit 0
                }

                if ($AllowMouseFallback) {
                    $rect = Get-SafeRect -Element $btn
                    if ($rect.width -le 0 -or $rect.height -le 0) {
                        @{ ok = $false; method = ""; button_name = $btnName; error = "Button has invalid bounding rectangle for mouse fallback." } | ConvertTo-Json -Compress
                        exit 0
                    }
                    $cx = [int]($rect.x + ($rect.width / 2))
                    $cy = [int]($rect.y + ($rect.height / 2))
                    $hwnd = [IntPtr]$mw.Element.Current.NativeWindowHandle
                    Invoke-MouseClickAt -WindowHandle $hwnd -X $cx -Y $cy
                    @{ ok = $true; method = "mouse_fallback"; button_name = $btnName; error = "" } | ConvertTo-Json -Compress
                    exit 0
                }

                @{ ok = $false; method = ""; button_name = $btnName; error = "Button does not support UIA InvokePattern (re-run with --allow-mouse-fallback to click coordinates)." } | ConvertTo-Json -Compress
                exit 0
            }
        } catch {
            continue
        }
    }

    @{ ok = $false; method = ""; button_name = ""; error = "Target button not found by RuntimeId." } | ConvertTo-Json -Compress
    exit 0
}
