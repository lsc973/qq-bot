<#
.SYNOPSIS
    把 qqbot 打包成 zip，方便拷到其他设备上部署（Windows）。

.DESCRIPTION
    默认（轻量包，约 100 KB）：
        只打包源码和配置，目标机器上跑 install.bat 装依赖。

    -Portable（便携包，约 22 MB）：
        额外把 Python 依赖和 llama.cpp 运行时打进去，目标机器解压后
        **双击 start.bat 就能跑**。
        模型不打包，首次启动会从 ModelScope 自动下载一次（实测 100 MB/s，
        1.5B 约 10 秒），下完就一直离线可用。

    -Portable -WithModel（全离线包，约 1.1 GB）：
        连 GGUF 模型一起打进去，目标机器完全不需要联网。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\pack.ps1
    powershell -ExecutionPolicy Bypass -File .\pack.ps1 -Portable
    powershell -ExecutionPolicy Bypass -File .\pack.ps1 -Portable -WithModel
    powershell -ExecutionPolicy Bypass -File .\pack.ps1 -Portable -Out D:\qqbot-portable.zip
#>
param(
    [string]$Out,
    [switch]$Portable,
    [switch]$WithModel,
    # 目标平台：Windows 打 Linux 包时用 -Platform Linux。
    # Linux 包会现场下载 ubuntu 版 llama.cpp（Windows 的 libs\ 跨平台用不了，不带）。
    [ValidateSet("Windows", "Linux", "macOS")]
    [string]$Platform = "Windows",
    # GGUF 本身压不动，默认 Fastest 省时间；想小一点用 Optimal
    [ValidateSet("Fastest", "Optimal", "NoCompression")]
    [string]$Level = "Fastest"
)

$ErrorActionPreference = "Stop"

# 找一个能跑 setup_local_model.py 的 Python（它只用标准库，3.6+ 即可）
function Find-SuitablePython {
    $candidates = @(
        (Join-Path $PSScriptRoot ".venv\Scripts\python.exe"),
        (Join-Path $PSScriptRoot ".venv\bin\python3"),
        "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe",
        "python3",
        "python"
    )
    foreach ($c in $candidates) {
        if (-not $c) { continue }
        if ($c -match '[\\/]') {
            if (Test-Path -LiteralPath $c) { return $c }
        }
        else {
            $cmd = Get-Command $c -ErrorAction SilentlyContinue
            if ($cmd) { return $cmd.Source }
        }
    }
    return $null
}

if (-not $Out) {
    $zipName = if ($Portable) {
        if ($Platform -eq "Linux") { "qqbot-portable-linux.zip" }
        elseif ($Platform -eq "macOS") { "qqbot-portable-macos.zip" }
        else { "qqbot-portable.zip" }
    }
    else { "qqbot-deploy.zip" }
    $Out = Join-Path (Split-Path -Parent $PSScriptRoot) $zipName
}

# 这些是包根目录下的文件（便携包里也会带上）
$files = @(
    "bot.py",
    "config.json",
    ".env",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    "requirements.txt",
    "fetch_deps.py",
    "local_llm.py",
    "proxy_env.py",
    "watchdog.py",
    "guard_a.py",
    "guard_b.py",
    "rate_limit.py",
    "commands.py",
    "memory.py",
    "handover.py",
    "mute.py",
    "nicks.py",
    "groups.py",
    "qq_errors.py",
    "setup_local_model.py",
    "ensure_ollama.py",
    "install.py",
    "choose_model.py",
    "console_chat.py",
    "console_send.py",
    "web_console.py",
    "web/index.html",
    # Windows
    "install.bat",
    "_findpython.bat",
    "start.bat",
    "start_model.bat",
    "check.bat",
    "choose_model.bat",
    "console_chat.bat",
    # Linux / macOS
    "install.sh",
    "start.sh",
    "start_model.sh",
    "choose_model.sh",
    "console_chat.sh",
    "deploy.sh",
    "push_to_github.sh",
    "qqbot.service",
    # 其它
    "Dockerfile",
    "pack.ps1",
    "README.md",
    "LICENSE"
)

$paths = foreach ($f in $files) {
    $p = Join-Path $PSScriptRoot $f
    if (Test-Path -LiteralPath $p) { $p }
}
if (-not $paths) { throw "没有找到可打包的文件，请确认在 qqbot 目录下运行 pack.ps1。" }

# 相对路径（保留 web\index.html 这种子目录结构，不能压平）
$rels = foreach ($f in $files) {
    if (Test-Path -LiteralPath (Join-Path $PSScriptRoot $f)) { $f }
}

# --------------------------------------------------------------------------- #
# 打 zip：条目名一律用正斜杠
#   ZipFile.CreateFromDirectory 在 Windows 上会写 "web\index.html"，
#   别的系统解压时会变成一个名字里带反斜杠的文件，而不是 web/ 子目录。
#   所以自己走一遍目录，手动指定正斜杠的条目名。
# --------------------------------------------------------------------------- #
function New-ZipFromDir {
    param(
        [Parameter(Mandatory)][string]$SourceDir,
        [Parameter(Mandatory)][string]$ZipPath,
        $Level = [IO.Compression.CompressionLevel]::Optimal
    )
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }

    $srcFull = [IO.Path]::GetFullPath($SourceDir).TrimEnd('\', '/')
    $prefixLen = $srcFull.Length + 1

    $zip = [IO.Compression.ZipFile]::Open(
        $ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $files = Get-ChildItem -LiteralPath $srcFull -Recurse -File -Force
        foreach ($f in $files) {
            $full = $f.FullName
            $rel = $full.Substring($prefixLen).Replace('\', '/')
            $entry = $zip.CreateEntry($rel, $Level)
            $entry.LastWriteTime = $f.LastWriteTime
            $out = $entry.Open()
            try {
                $in = [IO.File]::OpenRead($full)
                try { $in.CopyTo($out) } finally { $in.Dispose() }
            }
            finally { $out.Dispose() }
        }
    }
    finally { $zip.Dispose() }
}

if (Test-Path -LiteralPath $Out) { Remove-Item -LiteralPath $Out -Force }

# --------------------------------------------------------------------------- #
# 轻量包
# --------------------------------------------------------------------------- #
if (-not $Portable) {
    # 同样先归拢到临时目录，才能保住 web\index.html 这种子目录结构
    $stageLite = Join-Path $PSScriptRoot "_stage_lite"
    if (Test-Path -LiteralPath $stageLite) {
        Remove-Item -LiteralPath $stageLite -Recurse -Force
    }
    New-Item -ItemType Directory -Path $stageLite -Force | Out-Null
    try {
        foreach ($rel in $rels) {
            $src = Join-Path $PSScriptRoot $rel
            $dst = Join-Path $stageLite $rel
            $dir = Split-Path $dst -Parent
            if (-not (Test-Path -LiteralPath $dir)) {
                New-Item -ItemType Directory -Path $dir -Force | Out-Null
            }
            Copy-Item -LiteralPath $src -Destination $dst -Force
        }
        Add-Type -AssemblyName System.IO.Compression
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        New-ZipFromDir -SourceDir $stageLite -ZipPath $Out `
            -Level ([IO.Compression.CompressionLevel]::Optimal)
    }
    finally {
        if (Test-Path -LiteralPath $stageLite) {
            Remove-Item -LiteralPath $stageLite -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    Write-Host "已打包 $($rels.Count) 个源码/配置文件：" -ForegroundColor Green
    $rels | ForEach-Object { Write-Host ("  " + $_) }
    Write-Host ""
    Write-Host "输出：$Out（$([math]::Round((Get-Item -LiteralPath $Out).Length/1KB,1)) KB）"
    Write-Host "提示：包内含 .env（明文 AppSecret），传输请走可信渠道。" -ForegroundColor Yellow
    Write-Host "提示：目标机器双击 install.bat 装依赖，然后 python setup_local_model.py 下载模型。" -ForegroundColor Yellow
    Write-Host "想要解压即用，改用： .\pack.ps1 -Portable" -ForegroundColor Cyan
    return
}

# --------------------------------------------------------------------------- #
# 便携包：先把所有东西归拢到一个临时目录，再整目录压缩
# --------------------------------------------------------------------------- #
$stage = Join-Path $PSScriptRoot "_stage"
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage -Force | Out-Null

try {
    Write-Host "整理文件 ..." -ForegroundColor Cyan
    foreach ($rel in $rels) {
        $src = Join-Path $PSScriptRoot $rel
        $dst = Join-Path $stage $rel
        $dir = Split-Path $dst -Parent
        if (-not (Test-Path -LiteralPath $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
        Copy-Item -LiteralPath $src -Destination $dst -Force
    }

    $added = @()

    if ($Platform -eq "Windows") {
        # Windows：直接带上现成的 libs\ 和 tools\llamacpp
        $extra = @("libs", "tools\llamacpp")
        if ($WithModel) { $extra += "tools\models" }

        foreach ($rel in $extra) {
            $src = Join-Path $PSScriptRoot $rel
            if (-not (Test-Path -LiteralPath $src)) {
                Write-Host "  [跳过] $rel 不存在" -ForegroundColor DarkYellow
                continue
            }
            $dst = Join-Path $stage $rel
            $parent = Split-Path $dst -Parent
            if (-not (Test-Path -LiteralPath $parent)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            Copy-Item -LiteralPath $src -Destination $dst -Recurse -Force
            $added += $rel
            Write-Host "  + $rel"
        }

        if (-not ($added -contains "tools\llamacpp")) {
            throw "-Portable 需要 tools\llamacpp（llama.cpp 运行时）。`n请先运行： python setup_local_model.py"
        }
        if ($WithModel -and -not ($added -contains "tools\models")) {
            throw "-WithModel 需要 tools\models（GGUF 模型）。`n请先运行： python setup_local_model.py"
        }
    }
    else {
        # Linux / macOS：Windows 的 libs\（cp312-win_amd64 的 .pyd）跨系统用不了，
        # 绝不能带。改为现场下载目标平台的 llama.cpp 运行时打进去，
        # 这样目标机器不用去 GitHub 拉（国内直连很慢）。
        $platFlag = if ($Platform -eq "Linux") { "linux" } else { "macos" }
        Write-Host "  为 $Platform 准备 llama.cpp 运行时（现场下载）..." -ForegroundColor Cyan

        $py = Find-SuitablePython
        if (-not $py) {
            throw "打 $Platform 包需要一个 Python 来跑 setup_local_model.py，但没找到。`n请先装 Python 3.9+ 或建好 .venv。"
        }

        # 下载到临时目录，别污染本机 Windows 用的 tools\
        $stageTools = Join-Path $stage "tools"
        New-Item -ItemType Directory -Path $stageTools -Force | Out-Null

        $env:QQ_BOT_PLATFORM = $platFlag
        $env:QQ_BOT_TOOLS_DIR = $stageTools
        try {
            & $py (Join-Path $PSScriptRoot "setup_local_model.py") --runtime-only
            if ($LASTEXITCODE -ne 0) {
                throw "下载 $Platform 版 llama.cpp 失败（setup_local_model.py 返回 $LASTEXITCODE）。"
            }
        }
        finally {
            Remove-Item Env:\QQ_BOT_PLATFORM -ErrorAction SilentlyContinue
            Remove-Item Env:\QQ_BOT_TOOLS_DIR -ErrorAction SilentlyContinue
        }

        $added += "tools\llamacpp"

        # 模型是平台无关的 GGUF，本机有就直接带上，省得目标机器再下一次
        $localModels = Join-Path $PSScriptRoot "tools\models"
        if ((Test-Path -LiteralPath $localModels) -and (Get-ChildItem -LiteralPath $localModels -Filter *.gguf -ErrorAction SilentlyContinue)) {
            $dstModels = Join-Path $stageTools "models"
            New-Item -ItemType Directory -Path $dstModels -Force | Out-Null
            Copy-Item -LiteralPath (Join-Path $localModels "*") -Destination $dstModels -Recurse -Force
            $added += "tools\models"
            Write-Host "  + tools\models（GGUF 跨平台通用，直接复用本机的）"
        }
        else {
            Write-Host "  [提示] 本机没有 tools\models，目标机器首次启动时会自动下载" -ForegroundColor DarkYellow
        }
    }

    # 清掉缓存目录，省体积
    Get-ChildItem -LiteralPath $stage -Recurse -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq "__pycache__" } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

    $rawMB = [math]::Round(((Get-ChildItem -LiteralPath $stage -Recurse -File |
        Measure-Object Length -Sum).Sum / 1MB), 0)
    Write-Host "正在压缩 $rawMB MB（$Level）..." -ForegroundColor Cyan

    $levelEnum = switch ($Level) {
        "NoCompression" { [IO.Compression.CompressionLevel]::NoCompression }
        "Optimal" { [IO.Compression.CompressionLevel]::Optimal }
        default { [IO.Compression.CompressionLevel]::Fastest }
    }
    New-ZipFromDir -SourceDir $stage -ZipPath $Out -Level $levelEnum
}
finally {
    if (Test-Path -LiteralPath $stage) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$zipMB = [math]::Round((Get-Item -LiteralPath $Out).Length / 1MB, 1)

Write-Host ""
Write-Host "便携包已生成 ✔" -ForegroundColor Green
Write-Host "  输出    ：$Out"
Write-Host "  大小    ：$zipMB MB"
Write-Host "  目标平台：$Platform"
Write-Host "  包含    ：$($paths.Count) 个源码/配置文件" -NoNewline
Write-Host " + $($added -join ' + ')"
Write-Host ""

if ($Platform -eq "Windows") {
    Write-Host "目标机器上怎么用：" -ForegroundColor Cyan
    Write-Host "  1. 装 Python 3.9+（建议 3.12），安装时勾选 Add python.exe to PATH"
    Write-Host "  2. 解压整个目录"
    Write-Host "  3. 双击 start.bat"
    if ($WithModel) {
        Write-Host "     —— 模型已随包附带，完全离线，约 2 秒就绪"
    }
    else {
        Write-Host "     —— 首次启动会自动下载模型（ModelScope，1.5B 约 10 秒），之后离线可用"
    }
}
else {
    Write-Host "目标机器上怎么用：" -ForegroundColor Cyan
    Write-Host "  1. 传过去并解压：unzip $([IO.Path]::GetFileName($Out)) -d qqbot; cd qqbot"
    Write-Host "  2. zip 不保存可执行权限，先补上：chmod +x *.sh"
    Write-Host "  3. 装依赖：./install.sh"
    Write-Host "  4. 启动：./start.sh"
    if ($added -contains "tools\models") {
        Write-Host "     —— 模型已随包附带，完全离线"
    }
    else {
        Write-Host "     —— 首次启动会自动下载模型（ModelScope），之后离线可用"
    }
    Write-Host ""
    Write-Host "  想让它常驻：sudo cp qqbot.service /etc/systemd/system/; sudo systemctl enable --now qqbot"
}
Write-Host ""
Write-Host "提示：包内含 .env（明文 AppSecret），传输请走可信渠道。" -ForegroundColor Yellow
if ($Platform -eq "Windows") {
    Write-Host "提示：用的是自带的 llama.cpp，目标机器不需要装 Ollama。" -ForegroundColor Yellow
}
else {
    Write-Host "提示：Linux 包里不带 Windows 的 libs\（跨系统用不了），依赖由 ./install.sh 现装。" -ForegroundColor Yellow
}
