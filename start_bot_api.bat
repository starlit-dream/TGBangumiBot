@echo off
cd /d D:\TGBangumiBot
echo 启动 Telegram Bot API Local Server...

for /f "delims=" %%i in ('python -c "import json,os; c=json.load(open('config.local.json' if os.path.exists('config.local.json') else 'config.json',encoding='utf-8-sig')); print(c.get('tg_api_id',''))"') do set API_ID=%%i
for /f "delims=" %%i in ('python -c "import json,os; c=json.load(open('config.local.json' if os.path.exists('config.local.json') else 'config.json',encoding='utf-8-sig')); print(c.get('tg_api_hash',''))"') do set API_HASH=%%i

if "%API_ID%"=="" (
    echo 错误：config 里 tg_api_id 未填写，请先填写后重试
    pause
    exit /b 1
)
if "%API_HASH%"=="" (
    echo 错误：config 里 tg_api_hash 未填写，请先填写后重试
    pause
    exit /b 1
)

echo api_id=%API_ID%
echo 正在启动...

mkdir D:\telegram-bot-api\data 2>nul
mkdir D:\telegram-bot-api\temp 2>nul
mkdir D:\TGBangumiBot\logs 2>nul

D:\telegram-bot-api\install\bin\telegram-bot-api.exe ^
    --api-id=%API_ID% ^
    --api-hash=%API_HASH% ^
    --local ^
    --http-port=8082 ^
    --dir=D:\telegram-bot-api\data ^
    --temp-dir=D:\telegram-bot-api\temp ^
    --log=D:\TGBangumiBot\logs\bot-api.log

pause
