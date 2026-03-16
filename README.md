# TGBangumiBot

Telegram 自动追番推送 Bot。订阅 [Bangumi](https://bgm.tv) 条目后，定期从 [Mikan](https://mikanani.me) 抓取最新种子，推送到指定 Telegram 频道，并可选通过 qBittorrent 自动加种下载。

## 功能

- 通过 `/add` 订阅番剧（Bangumi ID + Mikan ID），自动拉取番剧信息
- 定期检测 Mikan 更新，新集推送到「广播频道」和「文件频道」
- 支持 `/check` 命令手动立即触发全量检查
- 可选接入 qBittorrent，自动将新种子加入下载队列
- 管理员权限控制（`admin_id`），非管理员无法执行 `/add`、`/remove`、`/check`
- Bot 上线后向管理员发送通知
- 去重逻辑：同一集多字幕组/多分辨率不重复计数进度

## 目录结构

```
TGBangumiBot/
├── main.py                  # 入口，配置加载、Bot 启动、定时任务
├── config.json              # 配置模板（勿填真实信息）
├── config.local.json        # 本地配置（优先加载，不入 Git）
├── requirements.txt
├── docker-compose.yml       # qBittorrent 容器
├── setup.bat                # 一键初始化（Windows）
├── setup.ps1                # 初始化脚本主体
├── start.bat                # 启动 Bot（Windows）
├── bot/
│   ├── commands.py          # 命令注册
│   └── handlers.py          # 命令处理器
├── services/
│   ├── bangumi_service.py   # Bangumi API、Mikan 爬取、推送逻辑
│   ├── qbittorrent_service.py
│   └── web/
│       ├── bangumi_info_extractor.py
│       └── image_downloader.py
├── models/
│   └── bangumi.py           # FSM 状态定义
├── utils/
│   └── logger.py
└── data/
    └── bangumis.json        # 订阅数据（运行时生成）
```

## 快速开始（Windows）

### 1. 初始化

双击 `setup.bat`，脚本会：

- 创建 Python 虚拟环境 `.venv` 并安装依赖
- 从 `config.json` 生成 `config.local.json`
- 交互式提示填写必填配置项
- 尝试通过 Docker 启动 qBittorrent 容器（可跳过）

### 2. 配置

编辑 `config.local.json`：

```json
{
    "bot_token": "123456:ABC...",
    "admin_id": 123456789,
    "radio_channel": "-100123456789",
    "file_channel": "-100987654321",
    "bgm_access_token": "",
    "check_interval_seconds": 600,
    "qbt_host": "http://localhost:8080",
    "qbt_username": "admin",
    "qbt_password": "your_password"
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `bot_token` | 是 | [@BotFather](https://t.me/BotFather) 创建 Bot 后获取 |
| `admin_id` | 否 | 管理员 Telegram 用户 ID（0 = 不限制）；可通过 [@userinfobot](https://t.me/userinfobot) 获取 |
| `radio_channel` | 是 | 广播频道 ID（如 `-100123456789` 或 `@channelusername`） |
| `file_channel` | 是 | 文件频道 ID |
| `bgm_access_token` | 否 | Bangumi API Token，也可用环境变量 `BGM_ACCESS_TOKEN` |
| `check_interval_seconds` | 否 | 检查间隔，默认 600 秒 |
| `qbt_host` | 否 | qBittorrent WebUI 地址，默认 `http://localhost:8080` |
| `qbt_username` | 否 | qBittorrent 用户名，默认 `admin` |
| `qbt_password` | 否 | qBittorrent 密码 |

### 3. 启动

```bat
start.bat
```

或手动：

```bat
.venv\Scripts\python main.py
```

## Bot 命令

| 命令 | 权限 | 说明 |
|------|------|------|
| `/start` | 所有人 | 显示帮助 |
| `/add` | 管理员 | 添加番剧订阅（引导输入 Bangumi ID 和 Mikan ID） |
| `/list` | 所有人 | 查看当前订阅列表及进度 |
| `/remove` | 管理员 | 删除订阅 |
| `/check` | 管理员 | 立即触发一次全量更新检查 |

## qBittorrent（可选）

项目内置 `docker-compose.yml`，使用 `linuxserver/qbittorrent` 镜像：

```bat
docker compose up -d qbittorrent
```

首次启动会在日志中打印一次性初始密码：

```bat
docker compose logs qbittorrent
```

`setup.ps1` 会自动检测并将初始密码写入 `config.local.json`。

qBittorrent 不可用时 Bot 自动降级为「只推送，不加种」，不影响正常运行。

## 手动运行（不使用 setup.bat）

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config.json config.local.json
:: 编辑 config.local.json 后
.venv\Scripts\python main.py
```

## 数据说明

订阅数据保存在 `data/bangumis.json`，字段说明：

| 字段 | 说明 |
|------|------|
| `bgmid` | Bangumi 条目 ID |
| `mikanid` | Mikan 页面 ID |
| `mainname` | 番剧名称 |
| `ep` | 总集数 |
| `nowep` | 已推送集数（去重后） |
| `last_sent_hash` | 最近一次推送的种子 hash |
| `sent_hashes` | 已推送的全部 hash 列表（用于去重） |
| `sub` | 字幕组 |
| `sublang` | 字幕语言，默认 `["CHS"]` |
| `format` | 格式标签，默认 `["MP4", "H264", "AAC"]` |
| `active` | 是否启用订阅 |
| `added_at` | 添加时间 |

## 日志

日志写入 `logs/` 目录，使用 [Loguru](https://github.com/Delgan/loguru) 自动轮转。
