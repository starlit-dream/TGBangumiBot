# AGENTS.md — TGBangumiBot 开发指南

本文件供 AI 编码代理（如 OpenCode、Cursor 等）在此仓库中操作时参考。

---

## 项目概述

Telegram 自动追番 Bot。核心职责：
- 轮询或订阅 Mikan RSS，自动发现新集种子
- 通过 qBittorrent 或 PikPak 下载视频
- 上传至 Telegram 文件频道（`file_channel`），同步更新合集频道（`radio_channel`）
- 从 bgm.tv 拉取番剧元数据（评分、标签、集数等）

---

## 环境与启动

```bash
# 创建虚拟环境并安装依赖
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# 启动 Bot（Windows，推荐方式）
start.bat

# 直接启动
.venv\Scripts\python main.py
```

配置文件优先级：`config.local.json` > `config.json`。  
**实际运行必须存在 `config.local.json`**，不提交到 git。

---

## 构建 / 语法检查 / 测试

本项目目前**无自动化测试框架**，无 pytest/unittest。  
所有验证通过 py_compile 语法检查完成：

```bash
# 检查单个文件
.venv\Scripts\python -m py_compile services/bangumi_service.py && echo OK

# 检查所有核心文件
.venv\Scripts\python -m py_compile \
  main.py \
  bot/handlers.py \
  bot/commands.py \
  models/bangumi.py \
  services/bangumi_service.py \
  services/pikpak_service.py \
  services/qbittorrent_service.py \
  utils/logger.py \
  utils/torrent_parser.py && echo OK
```

**每次修改后必须运行语法检查，确认输出 `OK` 再提交。**

无 lint 工具配置（无 flake8/ruff/mypy config），LSP 类型报错若为误报可忽略，但语法错误必须修复。

---

## 目录结构

```
TGBangumiBot/
├── main.py                  # 入口：加载配置、初始化服务、启动轮询/RSS loop
├── config.json              # 配置模板（提交到 git）
├── config.local.json        # 实际配置（不提交，gitignore）
├── requirements.txt
├── start.bat                # Windows 启动脚本
├── bot/
│   ├── handlers.py          # 所有 Telegram handler（消息+callback）
│   └── commands.py          # FSM state 和 command 注册
├── services/
│   ├── bangumi_service.py   # 核心业务：爬取/下载/推送/bgm API
│   ├── qbittorrent_service.py
│   └── pikpak_service.py
├── models/
│   └── bangumi.py           # FSM States + 默认数据结构 + EDITABLE_FIELDS
├── utils/
│   ├── logger.py            # loguru 配置
│   └── torrent_parser.py    # 种子标题解析
└── data/
    └── bangumis.json        # 番剧订阅数据库（运行时生成）
```

---

## 代码风格

### 导入顺序
1. 标准库
2. 第三方库（aiogram、aiohttp、bs4 等）
3. 本地模块（`from utils.logger import logger` 等）

各组之间空一行，与 PEP8 一致。

### 类型注解
- 函数参数和返回值**必须**加类型注解
- 使用 Python 3.10+ 语法：`str | None`（不用 `Optional[str]`）、`list[str]`（不用 `List[str]`）
- 复杂字典用 `dict` 而非 `Dict`
- 服务方法参数中外部服务对象（`qbittorrent_service`、`pikpak_service`、`bot`）不注解类型（运行时可能为 None）

### 命名规范
- 类：`PascalCase`（`BangumiService`、`QBittorrentService`）
- 方法/函数/变量：`snake_case`
- 私有方法：`_` 前缀（`_build_radio_msg1`、`_filter_rows_by_sub`）
- 常量：`UPPER_SNAKE_CASE`（`CHECK_INTERVAL_SECONDS`）
- Callback data 前缀规范：`动作:参数1:参数2`（如 `setsub_bgm:123`、`subpick:add:456:字幕组名`）

### 格式
- 缩进：4 空格
- 行宽：不强制限制，但单行不超过 120 字符为宜
- 字符串：优先双引号，f-string 用于拼接
- 段落分隔：用 `# ── 标题 ──────` 风格注释分隔功能块

---

## 错误处理规范

- **所有对外 IO**（HTTP 请求、文件操作、Telegram API 调用）必须用 `try/except` 包裹
- 预期错误用 `logger.warning()` 或 `logger.error()`，附带结构化字段：
  ```python
  logger.error(f"描述 | key1={val1} key2={val2!r}")
  ```
- 非预期异常用 `logger.exception()`（自动附加 traceback）：
  ```python
  logger.exception(f"操作失败 | bgm_id={bgm_id}")
  ```
- **不允许静默吞掉异常**（裸 `except: pass`）
- 下载/上传失败必须调用 `self._enqueue_retry(bgm_id, magnet, title)` 入队重试
- Telegram API 调用失败只记录 log，不抛出（避免中断整个检查周期）

---

## 日志规范

使用 `from utils.logger import logger`（loguru）。

日志格式：`动词 + 结果 | key=value` 风格，字符串值用 `!r`：
```python
logger.info(f"推送成功 | bgm_id={bgm_id} name={mainname!r} ep={nowep}/{ep_count}")
logger.warning(f"Mikan 页面返回非 200 | mikan_id={mikan_id} status={resp.status}")
logger.debug(f"过滤 '{label}' 无匹配，回退")
```

日志级别使用原则：
- `DEBUG`：详细过滤/解析过程
- `INFO`：正常业务流程节点
- `WARNING`：可恢复的异常（超时/回退/跳过）
- `ERROR`：操作失败但 Bot 继续运行
- `CRITICAL`：启动失败（仅在 `main.py` 使用）

---

## aiogram FSM 规范

- 所有 FSM State 定义在 `models/bangumi.py` 的 `Bangumi(StatesGroup)` 类
- State 命名：`waiting_for_xxx`
- **全局 `/cancel`** 已注册（`StateFilter("*")`），可打断任意 FSM state，新增 state 无需单独处理 cancel
- Handler 注册在 `bot/commands.py` 的 `register_commands()`，**全局 cancel 必须最先注册**
- Callback data 长度不超过 64 字节（Telegram 限制），含中文字幕组名时注意截断

---

## 数据结构规范（bangumis.json）

每个番剧 entry 的关键字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `bgmid` | str | bgm.tv subject ID |
| `mikanid` | int | Mikan 番剧 ID |
| `subs` | list[str] | 字幕组列表（多字幕组）|
| `sub` | str | `subs[0]`，兼容旧代码 |
| `subgroup_id` | str | Mikan 字幕组 ID（用于 RSS URL）|
| `active` | bool | 是否参与轮询/RSS 检查 |
| `finished_notified` | bool | 是否已发过完结通知 |
| `retry_queue` | list | 下载失败重试队列 |
| `radio_msg1_id` | int | radio 频道封面消息 ID |
| `radio_msg2_id` | int | radio 频道集数列表消息 ID |
| `ep_message_ids` | dict | `{"1": file_channel_msg_id, ...}` |

新增字段必须在 `_migrate_entry()` 中用 `entry.setdefault("field", default)` 补全，保证向后兼容。

---

## 频道推送规范

- **file_channel**：每集一条消息，`send_video` + caption（含 hashtag）
- **radio_channel**：
  - msg1（封面+信息）：订阅时发一次，后续只 edit；含评分行、完结标记
  - msg2（集数超链接列表）：每集后 edit 更新
- 本地 Bot API Server（`bot_api_server` 配置项）绕过 50MB 上传限制

---

## config.json 关键字段

| 字段 | 说明 | 默认值 |
|---|---|---|
| `bot_token` | Telegram Bot Token | 必填 |
| `admin_id` | 管理员 Telegram user ID | 必填 |
| `radio_channel` | 合集频道 ID（如 `-1001234567890`）| 必填 |
| `file_channel` | 文件频道 ID | 必填 |
| `use_rss` | 是否使用 RSS 模式替代轮询 | `false` |
| `rss_interval_seconds` | RSS 检查间隔（秒）| `300` |
| `check_interval_seconds` | 轮询间隔（秒，非 RSS 模式）| `600` |
| `bot_api_server` | 本地 Bot API Server URL | 空（使用官方）|
| `bgm_access_token` | bgm.tv API token | 空 |
