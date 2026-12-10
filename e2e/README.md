# 浏览器端到端测试（E2E）

基于 Playwright（Chromium）对完整前后端流程进行自动化测试。

## 安装与运行

环境要求：Node.js 22.13+（Agent 用例使用内置 `node:sqlite`）、npm、Python 3.11+、uv。

在仓库根目录执行：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
npm --prefix e2e ci
npm --prefix e2e exec -- playwright install chromium
npm --prefix e2e run check
npm --prefix e2e test
```

Linux 如缺少 Chromium 系统依赖，可在 `e2e/` 下执行 `npx playwright install --with-deps chromium`。若后端虚拟环境不在 `backend/.venv`，可通过 `E2E_PYTHON` 指定解释器绝对路径。

常用筛选命令：

```sh
# 按用例标题筛选
npm --prefix e2e test -- -g '外部修改'

# 有界面模式运行
npm --prefix e2e run test:headed -- -g '拖拽'
```

## 运行机制

- 每个用例通过 `e2e/fixtures/application.ts` 自动在独立临时目录下启动 Uvicorn 和 Vite（绑定 `127.0.0.1` 随机端口），并分配独立的 `NOVEL_WORKBENCH_STATE_DIR` 和浏览器上下文，结束后自动清理。
- 前端由 `e2e/fixtures/vite.mjs` 以中间件模式启动并关闭 HMR，复用 `frontend/vite.config.ts` 的 `/api/v1` 代理配置。
- 重启类用例复用同一临时项目目录、状态目录与端口重新拉起前后端进程，验证持久化恢复。

## 测试覆盖

默认运行的 6 个回归文件（不调用外部模型）：

| 文件 | 覆盖场景 |
| --- | --- |
| `projects.spec.ts` | 项目创建、路径校验、信息编辑、项目切换、主题切换与重载持久化 |
| `chapters.spec.ts` | 卷章 CRUD、自动保存、字数统计、预览、重启恢复、外部修改刷新与草稿冲突处理 |
| `ordering.spec.ts` | 卷内拖拽排序、跨卷拖拽、分卷排序、三级大纲与卷章双向跳转 |
| `catalogues.spec.ts` | 世界观默认分类与多级树管理；语料库创建、`.md`/`.txt` 导入、搜索与复制 |
| `relations.spec.ts` | 人物关系（重命名保持关联）、时间线独立浮点排序与当前剧情点、伏笔状态与章节筛选 |
| `agent-workbench.spec.ts` | Agent 历史分页、过期审批处理、安全 Markdown/KaTeX 渲染、SSE 断线续接、受管文件跳转与草稿冲突、导出 Markdown、`@` 引用、项目指令编辑、默认配置继承与会话管理 |

## 可选：真实 OMP 联调用例

本机已安装并登录 OMP CLI 且具备 `openai-codex/gpt-6.2-sol` 权限时，可开启以下两条真实模型用例：

1. **流式回复与审批拒绝**（`agent-workbench.spec.ts`）：

```sh
WORKBENCH_AGENT_E2E_LIVE=1 npm --prefix e2e test -- agent-workbench.spec.ts -g 'Agent live'
```

```powershell
$env:WORKBENCH_AGENT_E2E_LIVE = '1'
try { npm --prefix e2e test -- agent-workbench.spec.ts -g 'Agent live' }
finally { Remove-Item Env:WORKBENCH_AGENT_E2E_LIVE }
```

2. **授权编辑章节与草稿冲突联动**（`agent-managed-edit.spec.ts`）：

```sh
WORKBENCH_AGENT_E2E_EDIT_LIVE=1 npm --prefix e2e test -- agent-managed-edit.spec.ts --retries=0
```

```powershell
$env:WORKBENCH_AGENT_E2E_EDIT_LIVE = '1'
try { npm --prefix e2e test -- agent-managed-edit.spec.ts --retries=0 }
finally { Remove-Item Env:WORKBENCH_AGENT_E2E_EDIT_LIVE }
```

## 失败排查

失败时的截图和 `trace.zip` 保存在 `e2e/test-results/`，HTML 报告在 `e2e/playwright-report/`。查看报告：

```sh
npm --prefix e2e exec -- playwright show-report
```
