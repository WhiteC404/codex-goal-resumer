#Requires -Version 7.0

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("snapshot", "invoke")]
    [string]$Action,

    [string]$ProcessPattern = "^(ChatGPT|Codex)$",
    [string]$TitlePattern = "",
    [string]$TargetRuntimeId = "",
    [int]$MaxElements = 2500,
    [switch]$AllowMouseFallback,
    [switch]$AutoRestoreMinimized
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class NativeWin32 {
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    public delegate bool EnumChildProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr hWndParent, EnumChildProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern IntPtr SendMessageTimeout(
        IntPtr hWnd, uint Msg, UIntPtr wParam, IntPtr lParam,
        uint fuFlags, uint uTimeout, out UIntPtr lpdwResult
    );
    [DllImport("oleacc.dll")]
    public static extern int AccessibleObjectFromWindow(
        IntPtr hwnd, uint dwObjectID, ref Guid riid,
        [MarshalAs(UnmanagedType.IUnknown)] out object ppvObject
    );

    public const int SW_SHOWNOACTIVATE = 4;
    public const int SW_RESTORE = 9;
    public const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    public const uint MOUSEEVENTF_LEFTUP = 0x0004;
    public const uint WM_GETOBJECT = 0x003D;
    public const uint SMTO_ABORTIFHUNG = 0x0002;
    public const uint OBJID_CLIENT = 0xFFFFFFFC;

    public static void WakeChromiumAccessibility(IntPtr rootHwnd) {
        if (rootHwnd == IntPtr.Zero) return;
        var targets = new List<IntPtr> { rootHwnd };
        EnumChildWindows(rootHwnd, (child, lParam) => {
            var sb = new StringBuilder(128);
            GetClassName(child, sb, sb.Capacity);
            string cls = sb.ToString();
            if (cls.Contains("Chrome", StringComparison.OrdinalIgnoreCase) ||
                cls.Contains("Intermediate D3D", StringComparison.OrdinalIgnoreCase) ||
                cls.Contains("WebView", StringComparison.OrdinalIgnoreCase)) {
                targets.Add(child);
            }
            return true;
        }, IntPtr.Zero);

        Guid iidAccessible = new Guid("618736E0-3C3D-11CF-810C-00AA00389B71");
        foreach (IntPtr h in targets) {
            try {
                UIntPtr res;
                // OBJID_CLIENT (-4) and UiaRootObjectId (-25) wake Chromium BrowserAccessibilityManager.
                SendMessageTimeout(h, WM_GETOBJECT, UIntPtr.Zero, new IntPtr(-4), SMTO_ABORTIFHUNG, 300, out res);
                SendMessageTimeout(h, WM_GETOBJECT, UIntPtr.Zero, new IntPtr(-25), SMTO_ABORTIFHUNG, 300, out res);
                object accObj;
                if (AccessibleObjectFromWindow(h, OBJID_CLIENT, ref iidAccessible, out accObj) == 0 && accObj != null) {
                    Marshal.FinalReleaseComObject(accObj);
                }
            } catch {
                // Best-effort handshake only.
            }
        }
    }
}
"@

$ForbiddenKeywords = @(
    "重置使用量", "重置用量", "重置额度", "重置額度", "reset usage", "instant reset",
    "升级", "升級", "upgrade",
    "删除", "刪除", "delete", "remove", "trash",
    "清除目标", "清除目標", "clear goal",
    "编辑目标", "編輯目標", "edit goal",
    "暂停目标", "暫停目標", "pause goal",
    "进行中的目标", "進行中的目標",
    "已暂停的目标", "已暫停的目標", "paused goal",
    "目标使用受限", "目標使用受限",
    "充值", "儲值", "top up", "add credits", "buy", "purchase", "billing",
    "cancel", "取消", "close", "关闭", "關閉",
    "最小化", "最大化", "向下还原", "向下還原", "还原", "還原", "minimize", "maximize", "restore",
    "sign out", "log out", "退出"
)
$ForbiddenExactNames = @("恢复", "恢復")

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
    param(
        [string]$Name,
        [string]$FullText
    )
    if (-not [string]::IsNullOrWhiteSpace($Name)) {
        $trimmed = $Name.Trim().ToLowerInvariant()
        if ($ForbiddenExactNames -contains $trimmed) {
            return $true
        }
    }
    if ([string]::IsNullOrWhiteSpace($FullText)) { return $false }
    $lower = $FullText.ToLowerInvariant()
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

                # Require every non-empty pattern to match (AND logic prevents cross-app false positives).
                $hasAnyPattern = (-not [string]::IsNullOrEmpty($ProcessPattern)) -or (-not [string]::IsNullOrEmpty($TitlePattern))
                if (-not $hasAnyPattern) { continue }

                $procOk = [string]::IsNullOrEmpty($ProcessPattern) -or ($procName -match $ProcessPattern)
                $titleOk = [string]::IsNullOrEmpty($TitlePattern) -or ($title -match $TitlePattern)
                if ($procOk -and $titleOk) {
                    $hwnd = [IntPtr]$win.Current.NativeWindowHandle
                    $isMin = ($hwnd -ne [IntPtr]::Zero) -and [NativeWin32]::IsIconic($hwnd)
                    if ($isMin -and $AutoRestoreMinimized -and $hwnd -ne [IntPtr]::Zero) {
                        # Restore without stealing focus so Chromium unfreezes its UIA tree.
                        [void][NativeWin32]::ShowWindow($hwnd, [NativeWin32]::SW_SHOWNOACTIVATE)
                        Start-Sleep -Milliseconds 350
                        $isMin = [NativeWin32]::IsIconic($hwnd)
                    }
                    $matched.Add([pscustomobject]@{
                        Element     = $win
                        WindowHandle = $hwnd
                        WindowTitle = $title
                        ProcessName = $procName
                        ProcessId   = $pidVal
                        IsMinimized = [bool]$isMin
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
    if ($WindowHandle -ne [IntPtr]::Zero) {
        [void][NativeWin32]::ShowWindow($WindowHandle, [NativeWin32]::SW_RESTORE)
        [void][NativeWin32]::SetForegroundWindow($WindowHandle)
        Start-Sleep -Milliseconds 150
    }

    $prev = New-Object NativeWin32+POINT
    $hasPrev = [NativeWin32]::GetCursorPos([ref]$prev)
    [void][NativeWin32]::SetCursorPos($X, $Y)
    Start-Sleep -Milliseconds 50
    [NativeWin32]::mouse_event([NativeWin32]::MOUSEEVENTF_LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 40
    [NativeWin32]::mouse_event([NativeWin32]::MOUSEEVENTF_LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
    if ($hasPrev) {
        Start-Sleep -Milliseconds 50
        [void][NativeWin32]::SetCursorPos($prev.X, $prev.Y)
    }
}

function Get-DescendantsWithWake {
    param(
        [System.Windows.Automation.AutomationElement]$Element,
        [IntPtr]$WindowHandle
    )
    $descendants = $Element.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    if ($null -eq $descendants -or $descendants.Count -le 10) {
        # Wake Electron / Chromium lazy accessibility tree and retry once.
        [NativeWin32]::WakeChromiumAccessibility($WindowHandle)
        Start-Sleep -Milliseconds 450
        $descendants = $Element.FindAll(
            [System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition
        )
    }
    return $descendants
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
            $descendants = Get-DescendantsWithWake -Element $mw.Element -WindowHandle $mw.WindowHandle
            $count = if ($null -ne $descendants) { $descendants.Count } else { 0 }
            $limit = [Math]::Min($count, $MaxElements)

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
            is_minimized = $mw.IsMinimized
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

                if ((Test-IsForbiddenLabel -Name $btnName -FullText "$btnName $btnHelp $btnAutoId")) {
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
                    Invoke-MouseClickAt -WindowHandle $mw.WindowHandle -X $cx -Y $cy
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
