# 星空本地私有知识大脑 · 全景环境自检与诊断引擎
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$dir = $PSScriptRoot
if (-not $dir) { $dir = (Get-Location).Path }

Write-Host "======================================================================" -ForegroundColor Cyan
Write-Host "     星空本地私有知识大脑 · 系统与环境全景自检体检报告" -ForegroundColor Yellow
Write-Host "======================================================================" -ForegroundColor Cyan
Write-Host ""

$issues = @()
$warnings = @()

# --- 1. Python 探测与版本检测 ---
Write-Host "[1/6] Python 运行环境探测..." -ForegroundColor White

$foundPython = $null
$pyCandidates = @(
    (Join-Path $dir ".venv\Scripts\python.exe"),
    "$env:APPDATA\uv\python\cpython-3.11.15-windows-x86_64-none\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe",
    "C:\Python312\python.exe",
    "C:\Python311\python.exe",
    "C:\Python310\python.exe",
    "$env:USERPROFILE\Python312\python.exe",
    "$env:USERPROFILE\Python311\python.exe",
    "python.exe"
)

foreach ($c in $pyCandidates) {
    try {
        $p = (Get-Command $c -ErrorAction SilentlyContinue).Source
        if (-not $p -and (Test-Path $c)) { $p = $c }
        if ($p) {
            $ver = & $p -c "import sys; print('.'.join(map(str, sys.version_info[:3])))" 2>$null
            if ($ver -and $LASTEXITCODE -eq 0) {
                $foundPython = $p
                $pyVersion = $ver
                break
            }
        }
    } catch {}
}

if ($foundPython) {
    Write-Host ("  [  OK  ] 成功定位 Python: {0} (版本: Python {1})" -f $foundPython, $pyVersion) -ForegroundColor Green
} else {
    Write-Host "  [ 失败 ] 电脑中未检测到 Python 3.10+ 环境！" -ForegroundColor Red
    Write-Host "           原因：新电脑未安装 Python，或安装时未勾选 'Add python.exe to PATH'。" -ForegroundColor Yellow
    Write-Host "           解决：请前往官网下载安装：https://www.python.org/downloads/" -ForegroundColor Cyan
    $issues += "未安装 Python 环境，请先安装 Python 3.10 或更高版本。"
}

# --- 2. 核心依赖包检测 ---
Write-Host "`n[2/6] 核心依赖包完整度检测..." -ForegroundColor White
if ($foundPython) {
    $packages = @("fastapi", "uvicorn", "numpy", "fastembed", "pypdf", "docx", "openpyxl")
    $missingPkgs = @()
    foreach ($pkg in $packages) {
        $chk = & $foundPython -c "import $pkg" 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host ("  [  OK  ] {0} 已就绪" -f $pkg) -ForegroundColor Green
        } else {
            Write-Host ("  [ 缺失 ] {0} 尚未安装" -f $pkg) -ForegroundColor Red
            $missingPkgs += $pkg
        }
    }
    if ($missingPkgs.Count -gt 0) {
        $issues += ("缺少关键依赖: {0}。请运行【1-一键安装环境(双击我).bat】进行安装。" -f ($missingPkgs -join ", "))
    }
} else {
    Write-Host "  [ 跳过 ] 因缺少 Python 环境，依赖检测已跳过。" -ForegroundColor DarkGray
}

# --- 3. 配置文件 config.ini 检测 ---
Write-Host "`n[3/6] 配置文件 (config.ini) 检查..." -ForegroundColor White
$cfgPath = Join-Path $dir "config.ini"
$lines = @()
if (Test-Path $cfgPath) {
    Write-Host "  [  OK  ] 配置文件已存在: config.ini" -ForegroundColor Green
    $lines = Get-Content $cfgPath -Encoding UTF8 -ErrorAction SilentlyContinue
    
    # 检查 Key
    $keyLine = $lines | Where-Object { $_ -match "api_key\s*=" } | Select-Object -First 1
    $keyVal = ""
    if ($keyLine) { $keyVal = (($keyLine -split "=", 2)[1]).Trim() }
    if ($keyVal -and $keyVal -notmatch "在此处填入" -and $keyVal.Length -ge 8) {
        Write-Host "  [  OK  ] 大模型 API Key: 已配置" -ForegroundColor Green
    } else {
        Write-Host "  [ 提示 ] 大模型 API Key: 尚未填入（提问需要自己的 Key，格式不限 sk-）" -ForegroundColor Yellow
        $warnings += "未在 config.ini 中填入您的大模型 API Key，提问将无法生成智能回复。"
    }

    # 检查模型名
    $modelLine = $lines | Where-Object { $_ -match "model_name\s*=" } | Select-Object -First 1
    if ($modelLine) {
        $mName = ($modelLine -split "=")[1].Trim()
        Write-Host ("  [  OK  ] 选用推理大模型: {0}" -f $mName) -ForegroundColor Green
    }

    # 检查本地资料文件夹
    Write-Host "  📂 待扫描知识库文件夹检测:" -ForegroundColor White
    $sourceLines = $lines | Where-Object { $_ -match "source_\d+\s*=" }
    $validSourceCount = 0
    foreach ($sl in $sourceLines) {
        $parts = $sl -split "=", 2
        $sName = $parts[0].Trim()
        $sPath = $parts[1].Trim()
        if ($sPath) {
            if (Test-Path $sPath) {
                # 统计内部文档
                $docCount = (Get-ChildItem -Path $sPath -Include *.pdf,*.docx,*.xlsx,*.txt,*.md -Recurse -Depth 4 -ErrorAction SilentlyContinue | Measure-Object).Count
                Write-Host ("     [  OK  ] {0}: {1} (已发现 {2} 篇文档)" -f $sName, $sPath, $docCount) -ForegroundColor Green
                $validSourceCount++
            } else {
                Write-Host ("     [ 警告 ] {0}: {1} (路径在当前电脑上不存在！)" -f $sName, $sPath) -ForegroundColor Red
                $warnings += ("资料路径不存在: {0}，请修改为这台电脑上的真实文件夹路径。" -f $sPath)
            }
        }
    }
    if ($validSourceCount -eq 0) {
        Write-Host "     [ 提示 ] 尚未配置知识目录（首次使用可先留空，启动网页后再关联或上传）" -ForegroundColor DarkGray
        $warnings += "还没有可用的知识目录。启动网页后可在左侧关联文件夹或拖拽上传，再扫描入库。"
    }
} else {
    Write-Host "  [ 错误 ] 未找到 config.ini 配置文件！" -ForegroundColor Red
    $issues += "config.ini 配置文件丢失！"
}

# --- 4. 本地知识大脑数据 (brain_data) 检测 ---
Write-Host "`n[4/6] 本地知识库数据检测..." -ForegroundColor White
$brainDir = Join-Path $dir "brain_data"
$vecFile = Join-Path $brainDir "vectors.npy"
$docFile = Join-Path $brainDir "documents.json"
if ((Test-Path $vecFile) -and (Test-Path $docFile)) {
    $vecSizeMB = [math]::Round(((Get-Item $vecFile).Length / 1MB), 1)
    Write-Host ("  [  OK  ] 知识大脑索引库已就绪 (文件大小: {0} MB)" -f $vecSizeMB) -ForegroundColor Green
} else {
    Write-Host "  [ 待建 ] 尚未构建本地向量索引库 (首次使用属正常状态)" -ForegroundColor Yellow
    Write-Host "           指引：启动网页后关联资料并点击扫描入库，或运行【3-一键扫描建库.bat】" -ForegroundColor DarkGray
}

$modelsDir = Join-Path $dir "models"
Write-Host "`n     向量模型缓存检测:" -ForegroundColor White
if (Test-Path $modelsDir) {
    $modelSize = [math]::Round(((Get-ChildItem -Path $modelsDir -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1MB), 1)
    if ($modelSize -gt 5) {
        Write-Host ("     [  OK  ] models 目录已有缓存 ({0} MB)，建库可不依赖外网" -f $modelSize) -ForegroundColor Green
    } else {
        Write-Host "     [ 提示 ] models 目录几乎为空，第一次建库需要联网下载约 90MB 模型" -ForegroundColor Yellow
        $warnings += "向量模型尚未预下载。请联网运行【1-一键安装环境】完成预下载。"
    }
} else {
    Write-Host "     [ 提示 ] 尚未预下载向量模型，第一次建库需要联网（约 90MB）" -ForegroundColor Yellow
    $warnings += "向量模型尚未预下载。请联网运行【1-一键安装环境】完成预下载。"
}

# --- 5. 本地服务端口状态检测 ---
$cfgPort = 8000
$portLine = $lines | Where-Object { $_ -match "^\s*port\s*=" } | Select-Object -First 1
if ($portLine) {
    $parsed = 0
    if ([int]::TryParse((($portLine -split "=", 2)[1]).Trim(), [ref]$parsed)) { $cfgPort = $parsed }
}
Write-Host ("`n[5/6] 本地网络端口 ({0}) 检测..." -f $cfgPort) -ForegroundColor White
$portOccupied = $null
try {
    $conn = Get-NetTCPConnection -LocalPort $cfgPort -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) { $portOccupied = $conn }
} catch {}

if ($portOccupied) {
    if ($portOccupied.State -eq "Listen") {
        Write-Host ("  [ 运行 ] 端口 {0} 当前处于侦听状态 (PID: {1})，知识大脑已在后台运行中！" -f $cfgPort, $portOccupied.OwningProcess) -ForegroundColor Green
    } else {
        Write-Host ("  [ 占用 ] 端口 {0} 正被其他连接占用中。" -f $cfgPort) -ForegroundColor Yellow
    }
} else {
    Write-Host ("  [  OK  ] 端口 {0} 空闲可用，随时可启动服务。" -f $cfgPort) -ForegroundColor Green
}

# --- 6. 桌面快捷方式检测 ---
Write-Host "`n[6/6] 桌面无感快捷方式检测..." -ForegroundColor White
$deskLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) "星空知识大脑.lnk"
if (Test-Path $deskLnk) {
    Write-Host "  [  OK  ] 桌面已存在「星空知识大脑」快捷方式图标" -ForegroundColor Green
} else {
    Write-Host "  [ 提示 ] 桌面尚未生成快捷方式，可随时双击【创建桌面无感启动图标.bat】一键生成" -ForegroundColor DarkGray
}

# --- 总结报告 ---
Write-Host "`n======================================================================" -ForegroundColor Cyan
Write-Host "                     【环境综合诊断结论与操作建议】" -ForegroundColor Yellow
Write-Host "======================================================================" -ForegroundColor Cyan

if ($issues.Count -eq 0 -and $warnings.Count -eq 0) {
    Write-Host "🎉 完美！这台电脑上的所有环境、配置、依赖与知识库 100% 准备就绪！" -ForegroundColor Green
    Write-Host "👉 下一步：直接双击桌面【星空知识大脑】或【4-一键启动知识大脑.bat】即可极速使用！" -ForegroundColor White
} elseif ($issues.Count -eq 0) {
    Write-Host "💡 基础运行环境已通！目前仅有以下细节需要完善：" -ForegroundColor Yellow
    foreach ($w in $warnings) {
        Write-Host ("  • {0}" -f $w) -ForegroundColor Yellow
    }
    Write-Host "`n👉 建议：双击【2-编辑配置.bat】核对路径与Key，然后即可愉快建库提问！" -ForegroundColor White
} else {
    Write-Host "⚠️ 检测到当前有需要处理的问题，请按以下步骤依次排查：" -ForegroundColor Red
    $stepIdx = 1
    foreach ($iss in $issues) {
        Write-Host ("  {0}. {1}" -f $stepIdx, $iss) -ForegroundColor Red
        $stepIdx++
    }
    foreach ($w in $warnings) {
        Write-Host ("  {0}. {1}" -f $stepIdx, $w) -ForegroundColor Yellow
        $stepIdx++
    }
}
Write-Host "======================================================================" -ForegroundColor Cyan
Write-Host ""