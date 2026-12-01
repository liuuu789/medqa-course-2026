param([string]$ProjectName = "medqa_a")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath ".env")) {
        throw "请按 NOTES.md 从 .env.example 创建本地 .env 并配置必需项。"
    }
    # docker compose 会把进度写到 stderr，PS5 在 Stop 模式下会误判为终止错误，这里临时放宽
    $ErrorActionPreference = "Continue"
    & docker compose -p $ProjectName up -d --build --wait 2>&1 | ForEach-Object { Write-Host $_ }
    $code = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($code -ne 0) { throw "容器启动失败，详见 Docker 输出。" }
} finally { Pop-Location }
