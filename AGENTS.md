# AGENTS.md — TGBangumiBot 开发代理指南

本文件供 AI 编码代理在本仓库工作时遵循。目标是：理解现状、少做破坏、修改后可直接运行。

## 项目概览

- 本项目是 Telegram 自动追番 Bot。
- 主链路：Mikan/RSS 发现更新 -> qBittorrent 或 PikPak 下载 -> 上传到 `file_channel` -> 更新 `radio_channel`。
- 元数据主要来自 bgm.tv，订阅数据保存在 `data/bangumis.json`。
- 入口文件是 `main.py`；命令与 FSM 在 `bot/`；核心业务逻辑在 `services/`。

## 仓库规则来源

- 本次检查未发现 `.cursorrules`。
- 本次检查未发现 `.cursor/rules/`。
- 本次检查未发现 `.github/copilot-instructions.md`。
- 若后续新增这些规则文件，应将其要求并入本文件，并以仓库内专用规则为先。

## 工作原则

- 先读现有实现，再修改；不要先重构再理解。
- 1.0 前允许直接重构，但要保证主流程自洽。
- 不要擅自删除 `config.local.json`、`data/`、`logs/`、下载缓存等运行时文件。
- 不要提交真实配置、token、cookie、聊天 ID 截图或其它敏感信息。
- 若修改订阅数据结构，必须补迁移逻辑，保证旧数据可读。
- 若新增命令、FSM state、callback，必须同步检查注册和取消路径。

## 环境与启动

推荐在 Windows PowerShell 或 CMD 下执行。

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

推荐启动：

```bash
start.bat
```

直接启动：

```bash
.venv\Scripts\python main.py
```

配置优先级：`config.local.json` > `config.json`。
实际运行必须存在 `config.local.json`，且不应提交到 git。

## 构建 / 检查 / 测试命令

本仓库当前没有 pytest、unittest、ruff、flake8、mypy 配置。
因此主要验证方式是：安装依赖、`py_compile` 语法检查、必要时本地启动 Bot。

安装依赖：

```bash
.venv\Scripts\python -m pip install -r requirements.txt
```

单文件检查：

```bash
.venv\Scripts\python -m py_compile services/bangumi_service.py
```

核心文件检查：

```bash
.venv\Scripts\python -m py_compile main.py bot/handlers.py bot/commands.py models/bangumi.py services/bangumi_service.py services/pikpak_service.py services/qbittorrent_service.py utils/logger.py utils/torrent_parser.py
```

需要明确成功标记时：

```bash
.venv\Scripts\python -m py_compile bot/handlers.py && echo OK
```

运行 Bot：

```bash
.venv\Scripts\python main.py
```

## 关于“单个测试”

- 当前仓库没有自动化测试用例，因此不存在标准的“单个 pytest 测试”命令。
- 若只验证一个改动点，请对对应 Python 文件运行 `py_compile`；这是当前最接近“单测”的方式。
- 若改动涉及启动、配置、命令注册、FSM 或 callback，除 `py_compile` 外，建议再启动一次 Bot 观察是否立即报错。
- 若未来引入测试框架，需在本文件补充：全量测试命令、单测命令、测试目录约定。

## 目录速览

```text
main.py                        入口，加载配置并启动轮询/RSS
bot/handlers.py                主要消息与 callback handler
bot/commands.py                命令与 FSM 注册
models/bangumi.py              FSM state、默认数据结构、可编辑字段
services/bangumi_service.py    核心业务逻辑
services/qbittorrent_service.py
services/pikpak_service.py
utils/logger.py                loguru 配置
utils/torrent_parser.py        种子标题解析
data/bangumis.json             运行时订阅数据库
```

## 导入与格式规范

- 导入顺序：标准库 -> 第三方库 -> 本地模块。
- 每组导入之间空一行；不要把无关导入挤在同一组。
- 缩进使用 4 个空格。
- 字符串优先双引号；字符串拼接优先 f-string。
- 行宽尽量不超过 120 字符；必要时主动拆行提升可读性。
- 保持现有风格稳定，避免为了“好看”做无意义格式化。
- 注释只写必要内容；优先说明“为什么”，不要复述显而易见的“做了什么”。

示例：

```python
import asyncio
import json

import aiohttp
from aiogram import Bot

from utils.logger import logger
```

## 类型与命名规范

- 新增或修改的函数，参数与返回值尽量补全类型注解。
- 优先使用 Python 3.10+ 写法：`str | None`、`list[str]`、`dict[str, int]`。
- 小修时不必强行把旧代码里的 `typing.List` / `typing.Dict` 全量机械替换。
- 与外部服务强耦合、运行时可能为 `None` 的对象，可沿用现有宽松写法。
- 类名用 `PascalCase`；函数、方法、变量用 `snake_case`；常量用 `UPPER_SNAKE_CASE`。
- 私有辅助函数以前缀 `_` 命名。
- FSM state 命名统一使用 `waiting_for_xxx`。
- callback data 前缀应短小稳定，建议格式 `action:param1:param2`。
- 注意 Telegram callback data 上限 64 字节，包含中文或搜索词时要做长度控制。

## 错误处理与日志规范

- 所有对外 IO 都必须使用 `try/except`，包括 HTTP、文件、Telegram API、下载器调用。
- 可恢复错误使用 `logger.warning()` 或 `logger.error()`；非预期异常使用 `logger.exception()`。
- 不允许裸 `except: pass` 或静默吞错。
- 单次失败不应拖垮整个轮询周期；能跳过则跳过，能重试则入队。
- Telegram 发消息、编辑消息、删消息失败时，通常只记录日志，不要让主流程崩溃。
- 日志推荐格式：`动作结果 | key=value`，便于检索。

```python
logger.info(f"推送成功 | bgm_id={bgm_id} ep={nowep}")
logger.warning(f"Mikan 请求失败 | mikan_id={mikan_id} status={resp.status}")
logger.exception(f"下载流程异常 | bgm_id={bgm_id}")
```

## FSM、命令与数据规范

- 所有 FSM state 定义在 `models/bangumi.py` 的 `Bangumi` 中。
- 所有命令注册集中在 `bot/commands.py`；全局 `/cancel` 必须优先注册，并对任意 state 生效。
- 新增命令时，要同时检查命令入口、文本输入 handler、callback handler、state 清理是否齐全。
- 新增分页或 picker callback 时，要验证单页、首页、末页、取消四类路径。
- `data/bangumis.json` 是核心运行时数据，不是一次性缓存。
- 新字段必须通过迁移逻辑 `entry.setdefault(...)` 补齐，兼容旧数据。
- 修改 `nowep`、`ep_message_ids`、`radio_msg1_id`、`radio_msg2_id` 时，要同步考虑回滚与重建逻辑。

## 业务约定

- Mikan 相关逻辑要区分真正的 `subgroup_id` 与页面展示或发布页 id，不可混淆。
- 新订阅默认从最小有效单集开始；旧订阅只拉取下一集，不应跨集跳跃。
- 标题解析可结合种子标题与下载后文件名，后者通常优先级更高。
- 对字幕、编码、分辨率匹配应宽松但可解释，避免因别名差异完全漏匹配。
- hashtag 文本必须先做 Telegram 安全化处理。

## 修改后最少验证要求

- 至少对你改过的 Python 文件运行 `py_compile`。
- 若改动跨越多个模块，运行核心文件集合的 `py_compile`。
- 若改动启动、配置、命令注册或主流程，建议本地启动一次 Bot。
- 若改动 callback / FSM 流程，至少手动检查注册关系与状态流转。

## 提交前自检

- 是否误改了 `config.local.json`、`data/`、`logs/`、下载缓存。
- 是否新增了 state 却漏注册 handler。
- 是否新增了 callback 却漏做长度控制或取消路径。
- 是否有异常被吞掉。
- 是否已运行必要的 `py_compile`。
- 是否需要同步更新本文件中的命令或约定。
