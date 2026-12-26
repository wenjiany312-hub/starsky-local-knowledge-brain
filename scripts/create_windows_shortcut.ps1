<#
.SYNOPSIS
  在 Windows 桌面与开始菜单创建「星空知识大脑」无黑框快捷方式 (.lnk)。

.DESCRIPTION
  目标指向项目 .venv\Scripts\pythonw.exe，参数为 launcher_service.py，
  图标使用 assets\brain.ico（回落根目录 brain.ico），避免双击弹出黑色 CMD 窗口。
  支持 -DesktopDir / -StartMenuDir 参数供定制与测试。
#>
param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$AppName = "星空知识大脑",
    [string]$DesktopDir = [Environment]::GetFolderPath("Desktop"),
    [string]$StartMenuDir = (Join-Path ([Environment]::GetFolderPath("Programs")) "星空知识大脑"),
    [switch]$NoStartMenu
)

$ErrorActionPreference = "Stop"
$ProjectPath = (Resolve-Path -LiteralPath $ProjectDir).Path

$PythonwExe = Join-Path $ProjectPath ".venv\Scripts\pythonw.exe"
if (-not (Test-Path -LiteralPath $PythonwExe)) {
    $PythonExe = Join-Path $ProjectPath ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $PythonExe) {
        $PythonwExe = $PythonExe
    } else {
        throw "未找到 .venv\Scripts\pythonw.exe，请先运行 install-windows.cmd 完成依赖安装。"
    }
}

$LauncherScript = Join-Path $ProjectPath "launcher_service.py"
if (-not (Test-Path -LiteralPath $LauncherScript)) {
    throw "未找到启动入口：$LauncherScript"
}

$HiddenVbs = Join-Path $ProjectPath "scripts\launch_hidden.vbs"
$WscriptExe = Join-Path $env:SystemRoot "System32\wscript.exe"
$UseHiddenVbs = (Test-Path -LiteralPath $HiddenVbs) -and (Test-Path -LiteralPath $WscriptExe)

$IconPath = Join-Path $ProjectPath "assets\brain.ico"
if (-not (Test-Path -LiteralPath $IconPath)) {
    $IconPath = Join-Path $ProjectPath "brain.ico"
}

function New-StarskyShortcut {
    param(
        [string]$ShortcutPath,
        [string]$TargetPath,
        [string]$Arguments,
        [string]$WorkingDirectory,
        [string]$IconLocation
    )
    $parent = Split-Path -Parent $ShortcutPath
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $WorkingDirectory
    $sc.Description = "星空本地知识大脑 · 纯本地私有文档直搜与可控 AI 工作台"
    $sc.WindowStyle = 7
    if ($IconLocation -and (Test-Path -LiteralPath $IconLocation)) {
        $sc.IconLocation = "$IconLocation,0"
    }
    $sc.Save()
}

if ($UseHiddenVbs) {
    $TargetExe = $WscriptExe
    $ArgsStr = "//nologo `"$HiddenVbs`""
} else {
    $TargetExe = $PythonwExe
    $ArgsStr = "`"$LauncherScript`""
}

if ($DesktopDir) {
    $DesktopLnk = Join-Path $DesktopDir "$AppName.lnk"
    New-StarskyShortcut -ShortcutPath $DesktopLnk -TargetPath $TargetExe -Arguments $ArgsStr -WorkingDirectory $ProjectPath -IconLocation $IconPath
    Write-Host "[OK] 桌面快捷方式已创建：$DesktopLnk"
}

if (-not $NoStartMenu -and $StartMenuDir) {
    $StartMenuLnk = Join-Path $StartMenuDir "$AppName.lnk"
    New-StarskyShortcut -ShortcutPath $StartMenuLnk -TargetPath $TargetExe -Arguments $ArgsStr -WorkingDirectory $ProjectPath -IconLocation $IconPath
    Write-Host "[OK] 开始菜单快捷方式已创建：$StartMenuLnk"
}
