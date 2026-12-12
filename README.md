# 小说工作台 · Novel Workbench

面向长篇小说的本地创作工作台。所有作品数据直接以 Markdown（YAML Front Matter）和 JSON 保存在你指定的小说目录中；可选接入本机已安装的 OMP、Codex 或 Antigravity（`agy`）原生 CLI 作为写作助手。

## 快速启动

环境要求：Node.js 22.12+、npm、Python 3.11+、[uv](https://docs.astral.sh/uv/getting-started/installation/)。

在仓库根目录执行：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
node start.mjs
```

启动后访问 <http://127.0.0.1:5173>（前端监听 `5173`，FastAPI 后端监听 `8000`，通过 Vite 代理 `/api/v1`）。按 `Ctrl+C` 停止前后端进程。

Windows 首次安装依赖后，可双击 [`start-workbench.cmd`](start-workbench.cmd)，也可以把它的快捷方式放到桌面。前后端就绪后会自动打开默认浏览器；如果工作台已经运行，则直接打开网页。启动窗口中按 `Ctrl+C` 可停止该窗口启动的服务。

也可以在两个终端分别启动：

```sh
uv run --directory backend --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
npm --prefix frontend run dev
```

## 主要功能

### 小说写作与资料管理

- **项目管理**：在本地空目录创建小说项目，或打开已有 `project.json` 的目录；顶栏支持切换最近项目、编辑作品信息。
- **分卷与章节**：树形目录管理卷章，支持拖拽排序与跨卷移动（菜单也提供上移、下移、移至分卷），实时统计章、卷与全书字数。
- **三级大纲**：按总纲、分卷大纲、章节细纲组织，卷章与对应大纲可通过稳定 ID 双向跳转。
- **五类资料库**：世界观（多级分类树）、人物卡片（别名、身份、势力与人物关系）、时间线（自定义时间轴、事件排序与当前剧情锚点）、伏笔（五种状态与埋设/回收章节关联）、语料库（分类管理、导入本地 `.md`/`.txt`、一键复制）。
- **正文编辑器**：基于 CodeMirror 6，支持 Markdown 语法高亮、预览、搜索与快捷格式；默认停止输入 750ms 后自动保存（也可 `Ctrl+S` 手动保存）。外部修改文件时自动刷新已保存文档，若本地有未保存草稿则保留草稿并弹出冲突处理栏。

### 本地 Agent 助手（可选）

- **原生 CLI 接入**：在「设置 → Agent 设置」自动发现或手动指定本机 OMP、Codex、Antigravity（`agy`）可执行文件，支持版本探测、连接测试以及全局 / 项目 / 会话三层配置。
- **多会话工作区**：Agent 作为独立一级栏目，与文档共享顶部标签栏；支持会话分组、关键词检索、归档、停止任务、关闭进程、恢复原生会话、分支（Fork）、上下文压缩与导出 Markdown。
- **手稿上下文与指令**：输入框键入 `@` 搜索并引用当前项目的章节或资料（读取已保存版本），支持文本和图片附件，并可直接查看/编辑项目指令文件（`.omp/AGENTS.md` 或 `AGENTS.md`）。
- **流式交互与文件联动**：支持流式 Markdown / GFM / KaTeX 渲染、工具调用折叠卡片、原生权限审批交互、上下文与用量展示，以及从文件变更记录直接跳回对应文档标签。

## 技术栈

- **前端 (`frontend/`)**：React 19、TypeScript、Vite 7、Tailwind CSS 4、Radix UI / shadcn/ui、Zustand、React Router 7、TanStack Query、CodeMirror 6、dnd-kit。
- **后端 (`backend/`)**：FastAPI、Pydantic、uv、watchfiles、PyYAML、markdown-it-py、SQLite。
- **端到端测试 (`e2e/`)**：Playwright（Chromium）。

## 文档导航

- [系统架构与实现](docs/architecture.md)：前后端目录分工、模块注册、编辑同步与 Agent 运行时链路。
- [本地存储设计](docs/storage.md)：小说目录格式、版本哈希、原子写盘、字数统计与 `agents.sqlite3` 表结构。
- [核心 HTTP API](docs/api.md)：项目、八类业务资源与文件监听 SSE 接口。
- [资料库数据模型](docs/library-contract.md)：世界观、人物、时间线、伏笔、语料库的字段定义与引用规则。
- [Agent API 与驱动规范](docs/agent-api.md)：Agent 路由、事件流游标、分层配置与 Provider 驱动接口。
- Provider 适配器实现：[OMP](docs/agent-omp.md) · [Codex](docs/agent-codex.md) · [Antigravity](docs/agent-agy.md)。
- 小说工作流（V3.0 规划规格，接口与实现细节待最终代码核对）：[作者使用指南](docs/workflow-guide.md) · [工作流 Skill 使用指南](docs/workflow-skills.md) · [开发、API 与存储说明](docs/workflow-dev.md)。
- [开发与测试指南](docs/development.md) · [浏览器端到端测试](e2e/README.md)。
