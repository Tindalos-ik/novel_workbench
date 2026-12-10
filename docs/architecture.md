# 系统架构与实现

## 整体链路

应用由本地前后端组成，只监听 `127.0.0.1` 回环地址，所有业务数据保存在本地磁盘：

```text
浏览器 (React + Zustand + TanStack Query + CodeMirror 6)
   │  同源 HTTP / SSE（经 Vite /api/v1 代理）
   ▼
FastAPI 本地服务 (backend/app/main.py)
   ├── V1 资源服务 ──► 小说项目目录（project.json / Markdown+YAML / JSON）
   │                      ▲ watchfiles 监听目录变动，通过 /api/v1/events SSE 推回前端
   └── V2 Agent Runtime ──► <state_dir>/agents.sqlite3（会话、任务、事件流、配置）
                        └──► 原生 CLI 子进程（OMP / Codex / Agy，cwd = 小说根目录）
```

## 目录与职责

### 前端 (`frontend/src/`)

| 目录 | 职责 |
| --- | --- |
| `app/` | 路由入口（`/workbench/:project/:module`）、顶栏项目切换、主题应用与本地偏好持久化（`localStorage`） |
| `layouts/workbench/` | 工作台外壳：活动栏、可拖拽面板、共享标签栏、模块注册、TanStack Query 缓存、SSE 订阅与串行写队列 |
| `features/editor/` | 共享 CodeMirror 6 正文编辑器、750ms 防抖自动保存、草稿状态机、外部冲突处理与字数统计 |
| `features/chapters/` | 分卷与章节树、dnd-kit 拖拽排序与跨卷移动、章/卷/全书字数汇总 |
| `features/outlines/` | 总纲 / 分卷大纲 / 章节细纲视图，以及与卷章的双向跳转 |
| `features/library/` | 世界观、人物、时间线、伏笔、语料库五个资料库模块的侧栏、筛选、表单弹窗与三路合并保存 |
| `features/agent/` | Agent 会话侧栏、聊天时间线、历史分页 + SSE 增量接入、`@` 资源引用、附件、审批卡片、用量面板与设置页 |
| `features/projects/`、`settings/` | 创建/打开/编辑项目弹窗、编辑器与 Agent 设置弹窗 |
| `shared/`、`components/ui/` | API 客户端、共享类型（`Project`/`Resource`/`Collection`）、弹窗提示、通用侧栏组件与按钮样式 |

### 后端 (`backend/app/`)

| 模块 | 职责 |
| --- | --- |
| `main.py` | FastAPI 应用工厂、回环 `Host`/`Origin` 校验中间件、统一异常映射、挂载 V1 与 Agent 路由 |
| `projects.py` | 项目创建、打开、信息编辑、`recent.json` 管理、项目级 `RLock` 并发锁 |
| `repository.py`、`files.py`、`markdown.py` | 小说目录布局、Markdown+YAML Front Matter 解析、JSON 序列化、SHA-256 版本校验、原子写盘与字数统计 |
| `domain.py`、`modules/*.py`、`resources.py` | 八类集合的 Pydantic 校验、父子/引用约束、删除依赖检查与通用 CRUD |
| `events.py` | 基于 `watchfiles.awatch` 的非递归目录监听与 SSE 事件推送 |
| `agents/` | Agent 运行时：`store.py`（SQLite）、`registry.py`（CLI 发现与探测）、`process.py`（子进程与进程树回收）、`settings.py`（分层配置）、`runtime.py`（会话/任务/审批状态机）、`resources.py`（资源引用/附件/项目指令/文件跳转）、`api.py`（HTTP & SSE 路由） |
| `agents/providers/` | 三个原生适配器：`omp.py`（+ `_omp_wire.py`）、`codex.py`、`agy.py`（共享 `_jsonrpc.py`、`_native.py`） |

## 模块注册与标签页

- 7 个资源模块在 `frontend/src/layouts/workbench/modules.ts` 声明，每项指定 `id`、`label`、图标、依赖的集合列表、侧栏/详情组件以及是否启用左右分栏（`split: true` 用于五类资料库，正文和元数据表单并排滚动）。
- `agentModule` 追加在活动栏末尾，但会话标签与文档标签共用同一个 `tabs.ts` 状态存储。
- 切换到 Agent 栏目时，文档编辑区通过 `hidden` 保持挂载，所有打开的 CodeMirror 实例和未保存草稿都保留在内存中。

## 编辑保存、文件监听与冲突同步

这套机制分布在 `projectData.ts`、`editor/drafts.ts` 和 `backend/app/events.py`：

1. **缓存与串行写入**：前端用 TanStack Query 按 `['resources', projectId, collection]` 缓存 8 个集合。对同一篇文档（`collection:id`）的所有写操作（正文保存、元数据编辑、删除）在 `projectData.ts` 中排队串行执行，避免并发互相覆盖。
2. **草稿与自动保存**：编辑器修改正文后进入 `Drafts` 状态（记录编辑开始时的 `base` 版本与内容），默认 750ms 无新输入触发自动保存。如果期间只改了标题或元数据，`patch()` 成功后调用 `drafts.rebase()` 推进草稿的基准版本，不会误报冲突。
3. **外部变更同步**：后端 `events.py` 监听小说目录及卷目录，有文件增删改时通过 `/api/v1/events` 推送受影响的 `collections` 列表；前端失效对应查询并重新拉取。
4. **冲突检测与处理**：每次集合数据更新都会触发 `Drafts.observe(ref, resource)`：
   - 没有未保存草稿时，编辑器直接更新为磁盘最新正文。
   - 存在未保存草稿且磁盘 `version` 发生变化（或文件被删）时，立即停止自动保存，保留本地草稿并在编辑区顶部显示冲突条，由用户选择「载入磁盘版本」或「用草稿覆盖」（携带最新磁盘版本提交）。
5. **拖拽排序**：`chapters/order.ts` 移动卷或章节时，默认取目标前后两项 `order` 的中点，只发一次 `PATCH`；当浮点间距耗尽时，按 `1024` 步长重排同组并依次提交。

## Agent 运行时链路

1. **按需拉起与进程回收**：创建会话只写 SQLite，首次发送消息或显式调用「恢复会话」时才启动 CLI 子进程。`process.py` 在 Windows 下为子进程绑定带 `KILL_ON_JOB_CLOSE` 标志的 Win32 Job Object，在 POSIX 下启用独立进程组（`start_new_session=True`），关闭时先关 `stdin` 等待优雅退出，超时后回收整个进程树。
2. **事件持久化与游标重放**：Provider 将原生协议事件归一化后交给 `Runtime._emit()`，经白名单过滤和脱敏（`public.py`、`text.py`）写入 SQLite `events` 表并分配递增 `seq`，随后唤醒 SSE 订阅者。前端 `history.ts` 打开会话时先请求 `latest=true` 拿最新一页、`asOfSeq` 游标及当前未过期审批，再从 `asOfSeq` 建立 SSE 连接并用 `requestAnimationFrame` 批量合入时间线；向上翻页使用 `before=<seq>`。
3. **后台执行与状态独立**：任务在后端异步协程中运行，前端切换标签、关闭标签或刷新页面不影响任务执行。审批请求生成独立公开 ID 并设超时定时器，超时自动取消当前任务。服务重启时，`store.py` 会将遗留的活动任务结算为 `failed`，保留已有原生会话映射供用户显式恢复。
4. **与小说文件的联动**：`@` 引用与文本附件在发送时由后端读取已保存内容并拼接到本轮输入；图片经魔数校验后传给支持多模态的 Provider。原生事件里的文件变更如果能对应到项目内受管文件（`resources.py:jump`），会附加资源引用供前端一键跳回文档标签；磁盘上的实际内容更新仍由 V1 的 `watchfiles` SSE 统一同步到编辑器。
