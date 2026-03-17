$ErrorActionPreference = 'Stop'
Set-Location D:\TGBangumiBot

$configFile = if (Test-Path 'config.local.json') { 'config.local.json' } else { 'config.json' }
$config = Get-Content $configFile -Raw -Encoding UTF8 | ConvertFrom-Json

$apiId   = $config.tg_api_id
$apiHash = $config.tg_api_hash

if (-not $apiId) {
    Write-Host '错误：config 里 tg_api_id 未填写' -ForegroundColor Red
    Read-Host '按 Enter 退出'
    exit 1
}
if (-not $apiHash) {
    Write-Host '错误：config 里 tg_api_hash 未填写' -ForegroundColor Red
    Read-Host '按 Enter 退出'
    exit 1
}

New-Item -ItemType Directory -Force -Path D:\telegram-bot-api\data  | Out-Null
New-Item -ItemType Directory -Force -Path D:\telegram-bot-api\temp  | Out-Null
New-Item -ItemType Directory -Force -Path D:\TGBangumiBot\logs      | Out-Null

Write-Host "启动 Telegram Bot API Local Server..." -ForegroundColor Green
Write-Host "api_id=$apiId"

& D:\telegram-bot-api\install\bin\telegram-bot-api.exe `
    --api-id=$apiId `
    --api-hash=$apiHash `
    --local `
    --http-port=8082 `
    --dir=D:\telegram-bot-api\data `
    --temp-dir=D:\telegram-bot-api\temp `
    --log=D:\TGBangumiBot\logs\bot-api.log
