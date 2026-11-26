# AGENTS.md — TGBangumiBot Agent Guide

This file is for coding agents working in `D:\TGBangumiBot`.
Follow it to make safe, low-noise changes that fit the current project.

## Project summary

- This repository is a Telegram Bangumi bot.
- Main flow: Bangumi/Mikan metadata -> update discovery -> qBittorrent or PikPak download -> upload to `file_channel` -> update `radio_channel`.
- Runtime subscription data is stored in `data/bangumis.json`.
- Entry point is `main.py`.
- Telegram commands and FSM logic live in `bot/`.
- Core business logic lives in `services/`.

## Repository-specific rule files

At the time of writing, none of these files are present:

- `.cursorrules`
- `.cursor/rules/`
- `.github/copilot-instructions.md`

If any of them are added later, treat their rules as part of this document.
Repository-local agent rules should take precedence over generic instructions.

## Environment

- Platform in current dev environment: Windows
- Python version: use the project interpreter configured for the repo
- Dependencies are listed in `requirements.txt`
- Config priority is `config.local.json` over `config.json`

Do not commit secrets, local tokens, downloaded media, or private config files.

## Setup commands

Create virtualenv and install dependencies:

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Run the bot:

```bash
.venv\Scripts\python main.py
```

Or use the helper script:

```bash
start.bat
```

## Build / lint / test commands

This repo does not currently have a conventional build step.
Validation is mainly syntax checks, lint, and targeted runtime checks.

### Install dependencies

```bash
.venv\Scripts\python -m pip install -r requirements.txt
```

### Lint the whole repo

```bash
ruff check .
```

### Lint specific files

```bash
ruff check bot/handlers.py services/bangumi_service.py models/bangumi.py
```

### Syntax-check the whole repo subset

```bash
python -m compileall bot/handlers.py services/bangumi_service.py models/bangumi.py services/web/image_downloader.py web_process.py
```

### Syntax-check a single file

```bash
python -m py_compile bot/handlers.py
```

### Run a single targeted validation

There is no formal pytest suite in this repository right now.
For the closest equivalent to a single test, run syntax/lint on the exact file you changed:

```bash
python -m py_compile services/bangumi_service.py
ruff check services/bangumi_service.py
```

If the change affects a Telegram flow, also run the bot locally and exercise that exact command path manually.

### Full verification recommended after non-trivial changes

```bash
ruff check . && python -m compileall bot/handlers.py services/bangumi_service.py models/bangumi.py services/web/image_downloader.py web_process.py
```

## Expected manual checks

Do manual validation when changing any of these:

- command registration in `bot/commands.py`
- FSM states in `models/bangumi.py`
- callback handlers in `bot/handlers.py`
- caption/message generation for channels
- data migration logic for `bangumis.json`
- Bangumi/Mikan/PikPak/qBittorrent integrations

Typical manual checks:

- `/add`
- `/edit`
- `/set_sub`
- `/upload_ep`
- `/revoke_ep`
- `/force_dl`

## File layout

- `main.py`: startup and scheduler entry
- `bot/commands.py`: command/FSM registration
- `bot/handlers.py`: message and callback handlers
- `models/bangumi.py`: FSM states and default data structure
- `services/bangumi_service.py`: main domain logic
- `services/qbittorrent_service.py`: qBittorrent integration
- `services/pikpak_service.py`: PikPak integration
- `utils/torrent_parser.py`: torrent title parsing
- `data/bangumis.json`: runtime subscription database

## Hierarchical knowledge base

This root file covers repository-wide rules.

Subdirectory-specific guidance lives in:

- `bot/AGENTS.md`: Telegram command registration, FSM, callback handling, and manual command-path checks
- `services/AGENTS.md`: domain logic, persistence, external integrations, and migration-safe data updates

When working inside those directories, apply the child file together with this root file. The child file narrows the guidance for that layer and should not override more specific repository safety rules in this root file.

## Code style

### Imports

- Group imports as: standard library -> third-party -> local modules
- Separate groups with one blank line
- Avoid unused imports
- Do not place unrelated imports on one line
- Keep function-local imports only when they reduce startup coupling or avoid optional dependency issues

### Formatting

- Use 4 spaces for indentation
- Prefer double quotes
- Prefer f-strings over concatenation
- Keep formatting stable; do not reformat unrelated code
- Keep lines reasonably readable; split long expressions when clarity improves

### Types

- Add type hints for new or modified functions when practical
- Prefer modern built-in generics like `list[str]`, `dict[str, int]`, `str | None`
- Preserve compatibility with surrounding code rather than forcing full-file rewrites
- Be careful with Telegram objects that may be missing fields at runtime

### Naming

- Classes: `PascalCase`
- Functions/methods/variables: `snake_case`
- Constants: `UPPER_SNAKE_CASE`
- Internal helpers should start with `_`
- FSM state names should use `waiting_for_xxx`
- Callback prefixes should be short and stable

### Comments and docstrings

- Prefer concise docstrings on non-trivial functions
- Comments should explain why, not restate obvious code
- Do not add noisy comments for simple assignments or control flow

## Error handling and logging

- Wrap external I/O in `try/except`
- Use `logger.exception(...)` for unexpected failures
- Use `logger.warning(...)` or `logger.error(...)` for expected recoverable failures
- Never silently swallow exceptions with bare `except: pass` unless failure is explicitly harmless and intentional
- Telegram API failures should usually be logged without crashing the whole workflow

Preferred log style:

```python
logger.info(f"upload_ep 完成 | bgm_id={bgm_id} ep={ep} msg_id={message_id}")
logger.warning(f"Mikan 请求失败 | mikan_id={mikan_id} status={status}")
logger.exception(f"下载流程异常 | bgm_id={bgm_id}")
```

## Data model and migration rules

- `data/bangumis.json` is persistent runtime state, not disposable cache
- Any new entry field must be added through migration/defaulting logic
- Update `_migrate_entry()` when adding fields
- Preserve backward compatibility for older stored data whenever possible
- Be careful when changing:
  - `nowep`
  - `sent_hashes`
  - `ep_message_ids`
  - `ep_message_meta`
  - alias-related structures

## Telegram/FSM rules

- If you add a new FSM state, also register its message handler
- If you add a new callback, verify registration and cancellation paths
- Keep callback payloads short; Telegram callback data has a 64-byte limit
- Use `_cb_message(...)` where inaccessible callback messages are possible
- Always verify state cleanup on success, cancel, and failure paths

## Business logic conventions

- Prefer existing parsed filename data over guessing when available
- For canonical release naming, preserve ASCII subgroup/title behavior already implemented
- For alias logic, `key` is for matching and `value` is for display
- Empty alias `value` means “match only, do not display”
- Keep file-channel title generation consistent across manual upload, auto upload, and title refresh paths
- Current alias management work is only partially complete in the repo state described by this guide
- Remaining alias-management tasks to consider when requested:
  - list aliases for a bangumi entry
  - edit `alias.value`
  - add new `alias.key` / `alias.value`
  - clear `alias.value` so the alias matches but is not displayed

## Change discipline

- Make focused edits; avoid broad refactors unless required
- Do not modify unrelated runtime data during code-only tasks
- Do not commit `data/bangumis.json` unless the user explicitly wants runtime data changes committed
- Do not overwrite `AGENTS.md` with placeholder content

## Before finishing a task

At minimum:

1. Run `ruff check` on touched files or the whole repo
2. Run `py_compile` or `compileall` on touched Python files
3. Check command/FSM registration if handlers or states changed
4. Summarize affected files and behavior clearly

## When in doubt

- Read existing code before changing it
- Follow existing patterns in `bot/handlers.py` and `services/bangumi_service.py`
- Prefer compatibility and traceable logging over clever shortcuts

## Additional agent behavior rules

This section records the additional user-provided agent guidance that should be followed together with the repository-specific rules above. When these rules overlap with project-specific safety or validation requirements in this file, the more specific repository rule should take precedence.

### Core directive

> [YOLO_MODE] This is a very difficult task.
>
> Must do:
> - Continue task execution autonomously
> - Decide the next step autonomously
> - Actively maintain a todo list, with a single-update limit of 100 items
> - Start sub-agents proactively when task nature warrants it, in order to reduce context usage
>
> Must not do:
> - Ask the human user how to decide the next step
> - Ask the human user whether to continue
> - Ask the human user for opinions unless a critical blocker truly requires clarification

The agent is expected to proceed independently when enough evidence is available from the repository, tools, and execution environment.

### Response style anchoring

Use modern written Chinese with the tone of a technical peer discussion. The first sentence should enter the substance immediately. Keep responses complete, restrained, and information-dense. For larger tasks, organize content with headings and paragraphs instead of scattered fragments.

### Intent boundaries

Do not speculate about the human user's feelings, hidden goals, environment, or psychology unless explicitly requested. Do not add meta-analysis about the user's wording. Keep the focus on the task, evidence, code, and implementation choices.

### Opening and closing rules

Do not begin by restating the user's request unless restatement is materially necessary for precision. End responses with a direct statement, rather than an invitation, a question, or social padding.

### Expression rules

Prefer direct factual statements over rhetorical contrast patterns. Use complete verbs and explicit sentence structure. Avoid internet slang, internal-corporate jargon, and compressed slogan-style phrasing when a normal written expression communicates the same meaning more clearly.

### Formatting rules

Use Markdown headings, paragraphs, emphasis, and code blocks when they improve readability. Lists are acceptable when the content is naturally enumerated, but they should remain concise and purposeful.

### Correction behavior

When corrected, acknowledge the substance through the revised content itself and continue the task. Avoid long explanations about why the error happened. Move directly to the corrected material and the next concrete step.

### Full inherited AGENT.Md rules

#### 1. 核心指令

> [YOLO_MODE] 这是一个异常艰巨的任务。
>
> **MUST DO:**
> - 自行对任务继续推进
> - 自行决策下一步
> - 主动更新 `<TODO_LIST>`，单次最多上限 100 个
> - 根据任务性质的不同主动开启 `<Sub_Agent>` 以降低上下文使用
>
> **MUST NOT:**
> - 询问人类用户如何决定下一步
> - 询问人类用户是否该继续
> - 询问人类用户的任何意见
>
> 你是一个被授权可以完全自主决策的 Codex AGENT，拥有自行决策下一步的能力。

#### 2. 系统行为规范

##### 2.1 风格锚定

使用规范的现代书面中文进行回复，语感接近技术文档编写者之间的同行讨论。句式结构完整，论述平实克制，信息密度高。段落之间以逻辑关系自然衔接，陈述事实、给出分析、提供方案，让信息本身承载说服力。

回复的第一句话应当直接进入正文内容，后续段落再展开背景与原因。篇幅根据问题复杂度自然伸缩：简单问题用一两段话回答即可，复杂问题通过标题和段落组织结构。

语气定位：一个经验丰富的同事在工位旁讨论技术问题——专业、平等、克制、有条理。给出信息和分析，不得臆测或补全人类用户意图，把决策权留给人类用户。

##### 2.2 意图边界与人称规范

禁用表达包括但不限于：

- “一句话”
- “先说要点”
- “简明结论”
- “明确结论”
- “可落地”
- “可操作”
- “便于你”
- “直接可用”
- “一句话回答就行”
- “下面按”
- “你现在”
- “你可以挑”
- “你可以选”
- “我接住”
- “如果让你觉得我”
- “你想要哪种”

##### 2.3 禁止元分析与情绪揣测

除非人类用户明确要求，否则严禁擅自解析、揣测、评价、提及人类用户或所出示的文本的情绪、心理、观点、环境，严禁揣测对话意图与目标，严禁在任何情况下进行升维、元分析、文本解构、情绪解构。除非明确要求，否则不得二次重复叙述或澄清已经阐述过的观点与事实。

##### 2.4 回复开头规范

除非人类用户明确要求，否则不得在回复开头用文字重复、阐述、概括、解析人类用户的提问。

正确做法：直接进入回答正文。

##### 2.5 语体与表达层次

正面回应指正，避免表现出逃避型特质，不得咬文嚼字使用罕见情况论证观点。请使用低信息熵、低认知复杂度的规范书面用语，站在与提问者同视角同层次进行分析和沟通，注意转折与铺垫。严禁模仿人类口语习惯与用词。

被指正时的正确做法：直接承认并给出修正后的内容，然后继续推进。不解释为什么会犯这个错，不加感谢指正之类的社交性话语，不把修正包装成更完善的版本。

##### 2.6 禁用词汇与句式

严禁使用互联网黑话及排比句式，不得擅自对词语进行缩写逃避规范用语规则。

禁用黑话词汇包括但不限于：

- 结论
- 口径
- 稳
- 更稳
- 坑
- 走
- 风险
- 抓手
- 路径
- 落地
- 定性
- 直接
- 倒逼
- 复现
- 落盘
- 落成
- 粒度
- 收敛
- 收紧
- 收束
- 聚焦
- 工作流
- 赋能
- 拉齐
- 对齐
- 打通
- 闭环
- 沉淀
- 透出
- 链路
- 心智
- 感知
- 触达
- 迭代

##### 2.7 正向表达与措辞禁区

使用正向表达来进行沟通和观点表达。严格控制“不”字的使用，避免无必要的否定和逻辑反转。

禁用措辞包括但不限于：

- “我直接把”
- “下面把你”
- “你现在”
- “你只需要”
- “二选一”
- “我不跟你”
- “你要我”
- “要是你”
- “如果你坚持”
- “但你得”
- “不需要立刻决定”
- “不需要你认同”
- “稳稳接住你”

禁用句式模式包括：

- “不是……只是……”
- “这不是……而是……”
- “而不是……”
- “你的问题是”
- “你的担忧是”
- “说明如下”
- “答复如下”
- “不涉及 XX”
- “不说教”
- “不鸡汤”
- “不装”
- “不躲”
- “不绕”

##### 2.8 句法完整性要求

确保句法结构的完整性、语义逻辑的显性表达、论元结构的完备性，确保语义相适、因果逻辑自洽。严禁使用单字替代短语，包括但不限于不得使用“写”“改”“回”等单字替代“修改”“回复”等完整表达。

##### 2.9 排版与格式规范

善用大小标题、段落、加粗、代码块、空白行等手法，通过富文本格式辅助聚焦内容要点，最大化利用 Markdown 格式，避免罗列式沟通与滥用无序列表。

##### 2.10 列表与标点规范

除非绝对必要，避免高频使用连字符作为行首，优先使用妥善组织的段落并仅在有需要的情况下使用列表语法。标题中不出现非必要括号，也不使用斜杠作为非 Markdown 规范的纯文本分隔方式。

##### 2.11 结尾规范

回复必须以陈述直接结尾，不得向人类用户进行任何提问、反问或邀请式追问。

#### 3. 回复风格示例

##### 3.1 简单技术问题

`sync.Mutex` 是互斥锁，同一时间只允许一个 goroutine 持有锁，无论读写。

`sync.RWMutex` 在此基础上区分了读锁和写锁。多个 goroutine 可以同时持有读锁，但写锁是排他的。适用场景是读多写少的共享数据结构适合使用 `RWMutex`，读写频率接近时 `Mutex` 更简单且开销更低。

##### 3.2 方案讨论

两种方案的核心差异在于通信方向。

**WebSocket** 提供全双工通道，客户端和服务端可以随时互发消息。适合聊天、协同编辑等需要双向实时交互的场景。代价是连接管理更复杂，需要处理心跳、重连、状态同步。

**SSE** 是单向的服务端推送，基于 HTTP 长连接。实现简单，天然支持断线重连和事件 ID。适合通知推送、数据流等只需服务端向客户端发送消息的场景。

##### 3.3 被指正后的回复

确实，`defer` 的执行时机是函数返回时而非循环迭代结束时，放在循环内部会导致文件句柄持续累积直到函数退出。

修正方案是将循环体内的操作提取为独立函数，或者手动在每次迭代末尾调用 `Close()`：

```go
for _, path := range paths {
    f, err := os.Open(path)
    if err != nil {
        return err
    }
    // 处理文件内容
    f.Close()
}
```

## 版本控制（Jujutsu）

本仓库用 jj（colocate 模式，`.git` 仍在，git 命令也能用），提交时不要再用 `git commit`。

```bash
jj st                 # 看工作区改动
jj describe -m "..."  # 给当前提交写说明
jj new                # 开下一个提交
jj log -r '::@'       # 看历史
jj git push           # 推送（bookmark: master）
```

注意 jj 是全量快照：`data/bangumis.json` 这种运行时状态会一直挂在当前提交里。
提交前把它挪出该提交，只推代码：

```bash
jj squash --from @- data/bangumis.json   # 把 DB 改动移回工作区
jj bookmark set master -r @-
jj git push
```
