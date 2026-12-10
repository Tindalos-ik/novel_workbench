# Novel Workbench 开发与验收

## 共享架构

- React 工作台持有选中项目、文档标签、草稿和保存状态；TanStack Query 缓存服务端资源。业务模块经 `frontend/src/shared/workbench.ts` 共享 `Project`、`Resource`、`Collection`、`ModuleProps`，不直接访问磁盘、不重复实现正文编辑器。
- FastAPI 统一使用 `/api/v1`。项目创建、打开、最近记录与项目编辑走 `/projects`；八集合请求用 `X-Project-Id` 隔离，普通列表和详情分别返回数组和对象。修改同时提交版本；删除在查询串提交版本。SSE 用 `project_id` 查询参数，收到默认 `message` 后失效缓存；外部版本变动不能静默覆盖草稿。
- 后端按 HTTP、项目注册、领域校验、文件仓库和监听分层。`backend/app/modules/` 按业务领域声明 Pydantic 模型、父级约束和引用；`domain.py` 注册模块，检查关联，资源服务共享 CRUD。磁盘为唯一内容源：项目信息和卷/时间线配置使用 JSON，正文使用 UTF-8 Markdown + YAML Front Matter。引用稳定 ID；不能移动或删除到违反引用约束的状态。各模块的 `meta` 以共享库契约为准。
- 本地前后端仅监听回环。Agent 是可选功能；不需要 CLI 就能打开 V1 小说。既有 `project.json`、稳定 ID、Markdown/YAML 正文和业务资源无需转换或迁移。

## V1 八阶段

| 阶段 | 产出 | 验收 |
| --- | --- | --- |
| 1. 项目初始化 | FastAPI/uv、公共错误处理；创建、打开和编辑项目、最近记录 | 重启后仍能打开；拒绝非空目录和越界访问 |
| 2. 工作台布局 | 共享项目与资源契约；前端工作台接入 | 项目切换隔离、缓存按项目分组；布局与主题归前端 |
| 3. 通用文件系统 | Markdown/YAML、JSON、原子写入、字数统计、版本和 SSE | 往返读取、冲突不覆写、磁盘更改发出消息 |
| 4. 章节与大纲 | 分卷目录、跨卷移动和数值排序、三类大纲 | 稳定 ID、汇总字数、唯一总纲、删除时保护关联 |
| 5. 世界观与人物 | 默认世界观分类、分类树、人物关系 | 校验树循环、关系 ID 及删除保护 |
| 6. 时间线与伏笔 | 事件、当前剧情位置、伏笔状态及章节/人物关联 | 事件排序、状态更新、无悬空关联 |
| 7. 语料库 | 默认语料分类、语料正文与来源；导入提交解码后的文本 | Markdown/TXT 内容可通过同一创建接口持久化 |
| 8. 测试与完善 | pytest 验收、API 与存储规范、运行说明 | 用独立临时目录运行后端验收；UI、自动保存与主题由前端验收 |

## 本地开发

要求 Python 3.11+ 与 uv。在 `backend` 目录执行：

```sh
uv sync
uv run python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
uv run pytest
```

前端开发服务器应代理 `/api/v1` 到上述回环地址并保留 SSE 流；正式联调优先使用同源代理。`NOVEL_WORKBENCH_STATE_DIR` 指定工作台的本机私有状态目录，用于最近项目记录及独立的 Agent SQLite、会话映射和原生运行状态，须与小说目录分开。Agent 库按需打开；它的存储问题不会让 V1 项目读写依赖该库。

## Agent V2 交付边界

- [用户入口](../README.md#使用-agent可选) · [浏览器验收](../e2e/README.md) · [HTTP 与事件契约](agent-api.md) · [分阶段验收](agent-v2-plan.md) · 原生调研：[OMP](agent-omp.md)、[Codex](agent-codex.md)、[Antigravity](agent-agy.md)。
- 浏览器只调用项目隔离的工作台 API。后端按已打开小说项目解析 Agent cwd，不信任浏览器提供的 cwd 或原生会话 ID；cwd 不是沙箱。权限、登录和模型访问仍由原生 CLI 处理。安装路径是本机受信设置，不从小说项目配置执行程序。
- Agent 事件按持久序号补发，审批选项及历史快照来自原生事件和服务端记录。小说目录仍由 V1 SSE 刷新，并保留草稿与版本冲突；Agent 轨迹不是全量文件审计。模型恢复依赖原生会话映射，不把展示历史回灌给模型。
- 版本探测、握手、原生历史恢复、模型成功和恢复后的模型记忆是不同检查。普通 UI 回归与适配器夹具不消耗模型额度，不能当作真实推理验收。当前真实端到端证据针对 OMP 的 6.2-sol，不推广到其他 CLI、模型或账号。

## 可选原生 smoke

使用已有原生登录与临时小说、临时状态。下面的 OMP 命令会消耗模型额度；遇到许可、鉴权或额度失败，保留错误，不换模型或重发。浏览器端命令见 [e2e 说明](../e2e/README.md#可选真实-omp-smoke)；后端 HTTP 冒烟在仓库根目录执行：

```sh
WORKBENCH_OMP_SMOKE=1 uv run --directory backend --locked python -m pytest -q -s tests/test_agent_runtime_smoke.py
```

PowerShell 先设置 `$env:WORKBENCH_OMP_SMOKE = '1'`，执行同一条 `uv run`，随后运行 `Remove-Item Env:WORKBENCH_OMP_SMOKE`。此用例走真实 FastAPI 与 OMP，验证 `openai-codex/gpt-6.2-sol` 增量、等待原生审批时停止、关闭并恢复后回忆随机标记。需要指定现有原生程序时，设 `WORKBENCH_OMP_EXECUTABLE` 为其绝对路径。

| 其他显式开关 | 作用 |
| --- | --- |
| `NOVEL_WORKBENCH_OMP_LIVE=1` | 运行 `tests/test_agent_omp_live.py` 的 OMP 驱动直连用例，不代替工作台 HTTP smoke；可用 `NOVEL_WORKBENCH_OMP_EXE` 指定已有原生二进制。 |
| `NOVEL_WORKBENCH_CODEX_LIVE=1` | 运行 `tests/test_agent_codex.py` 的真实目录和恢复边界测试；可用 `NOVEL_WORKBENCH_CODEX_EXE` 指定已有原生二进制。仅原生目录默认与线程实际选择均为 `gpt-6.2-sol` 才尝试生成；未发提示不能记为模型通过。 |
