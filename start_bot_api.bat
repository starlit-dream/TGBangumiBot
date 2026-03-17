@echo off
echo 启动 Telegram Bot API Local Server...
echo 需要先在 config.local.json 填写 tg_api_id 和 tg_api_hash
echo.

set CONFIG_FILE=config.local.json
if not exist %CONFIG_FILE% set CONFIG_FILE=config.json

for /f "tokens=2 delims=:," %%a in ('findstr "tg_api_id" %CONFIG_FILE%') do set API_ID=%%~a
for /f "tokens=2 delims=:," %%a in ('findstr "tg_api_hash" %CONFIG_FILE%') do set API_HASH=%%~a

set API_ID=%API_ID: =%
set API_ID=%API_ID:"=%
set API_HASH=%API_HASH: =%
set API_HASH=%API_HASH:"=%

if "%API_ID%"=="" (
    echo 错误：config 里 tg_api_id 未填写
    pause
    exit /b 1
)

echo API_ID=%API_ID%
echo 正在启动...

mkdir D:\telegram-bot-api\data 2>nul
mkdir D:\telegram-bot-api\temp 2>nul
D:\telegram-bot-api\install\bin\telegram-bot-api.exe ^
    --api-id=%API_ID% ^
    --api-hash=%API_HASH% ^
    --local ^
    --http-port=8082 ^
    --dir=D:\telegram-bot-api\data ^
    --temp-dir=D:\telegram-bot-api\temp ^
    --log=D:\TGBangumiBot\logs\bot-api.log
