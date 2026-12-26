$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop "星空知识大脑.lnk"
$dir = $PSScriptRoot

$pyw = Join-Path $dir ".venv\Scripts\pythonw.exe"
$service = Join-Path $dir "launcher_service.py"
$ico = Join-Path $dir "brain.ico"

$lnk = $ws.CreateShortcut($lnkPath)

if (Test-Path $pyw) {
    $lnk.TargetPath = $pyw
    $lnk.Arguments = "`"$service`""
} else {
    $lnk.TargetPath = "wscript.exe"
    $lnk.Arguments = '"{0}\launcher.vbs"' -f $dir
}

$lnk.WorkingDirectory = $dir
$lnk.Description = "星空本地私有知识大脑 - 毫秒级语义检索与智能问答"

if (Test-Path $ico) {
    $lnk.IconLocation = "$ico,0"
}
$lnk.Save()
Write-Host "成功生成桌面快捷方式: $lnkPath"