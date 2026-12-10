# Novel Workbench 浏览器验收

要求：Node.js 22.13+（Agent 测试夹具使用无需额外标志的 `node:sqlite`）、npm、uv/Python 3.11+。在仓库根目录执行（Windows PowerShell、Bash 均可）：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
npm --prefix e2e ci
npm --prefix e2e exec -- playwright install chromium
npm --prefix e2e run check
npm --prefix e2e test
```

Linux CI 缺 Chromium 系统库时，从 `e2e/` 执行 `npx playwright install --with-deps chromium`。默认使用 `backend/.venv` 的 Python；后端依赖在其他虚拟环境时，设置 `E2E_PYTHON` 为该环境解释器的绝对路径。测试为各用例单独设置 `NOVEL_WORKBENCH_STATE_DIR`，不复用日常工作台状态。

按标题筛选场景，或显示真实浏览器窗口：

```sh
npm --prefix e2e test -- -g '外部修改'
npm --prefix e2e run test:headed -- -g '拖拽'
```

测试自行启动 Vite 和 FastAPI，绑定 `127.0.0.1` 动态端口；无需先启动应用，也不会复用正在运行的工作台。每个场景拥有临时小说目录、应用状态目录和浏览器上下文，结束后清理。重启场景复用自己的小说和应用状态目录，但不复用浏览器上下文。业务操作走真实浏览器 UI；磁盘读取用于独立验证持久化，只有外部编辑场景会从浏览器之外修改已创建的临时手稿。
Vite 不启用开发热更新，防止工作区代码变动中断场景；应用自身的小说项目文件监听保持开启。

## V1 与 Agent 回归（不调用模型）

```sh
npm --prefix e2e test -- projects.spec.ts chapters.spec.ts ordering.spec.ts catalogues.spec.ts relations.spec.ts
npm --prefix e2e test -- agent-workbench.spec.ts
```

五个原始 V1 文件覆盖项目和主题、章节与保存冲突、分卷排序和三级大纲、世界观及语料、人物/时间线/伏笔。Agent 默认回归也使用真实 Chromium、Vite 和 FastAPI；测试为临时 SQLite 写入确定性的历史和过期审批夹具，并模拟一次网络断开，不用模拟 API 响应，也不把夹具当作真实模型证据。普通回归不要设置 `WORKBENCH_AGENT_E2E_LIVE`；没有可用 CLI 时仍检查设置，不尝试生成。

## 可选：真实 OMP smoke

需要本机已安装并原生登录的 OMP，以及 `openai-codex/gpt-6.2-sol` 的使用权限。本测试会发两次真实提示，可能消耗额度；只在临时小说与工作台状态中运行，不安装 CLI、不改登录、不重试额度错误。Windows 默认尝试 `%USERPROFILE%\.omp-bin\omp.exe`，也可让已安装的原生程序由 PATH 发现。使用替代安装路径时，让启动测试的进程能发现该原生 CLI。

Bash：

```sh
WORKBENCH_AGENT_E2E_LIVE=1 npm --prefix e2e test -- agent-workbench.spec.ts -g 'Agent live'
```

PowerShell：

```powershell
$env:WORKBENCH_AGENT_E2E_LIVE = '1'
try { npm --prefix e2e test -- agent-workbench.spec.ts -g 'Agent live' }
finally { Remove-Item Env:WORKBENCH_AGENT_E2E_LIVE }
```

此用例核对真实增量和成功回合、受管文件链接、切换/关闭标签不停止任务，以及位于最新页之外的真实审批在刷新后仍可拒绝且不会写盘。为造成分页边界，仅在 SQLite 加入合成通知；审批和生成都来自原生 CLI。它不验收 Codex 或 Antigravity 的模型生成。另见 [后端真实 smoke 与环境变量](../docs/development.md#可选原生-smoke) 和 [Agent 验收边界](../docs/agent-v2-plan.md)。

单独复验「批准一次 edit → 受管文件跳转 → 草稿冲突 → 手动重载」：`WORKBENCH_AGENT_E2E_EDIT_LIVE=1 npm --prefix e2e test -- agent-managed-edit.spec.ts --retries=0`。PowerShell 请先设 `$env:WORKBENCH_AGENT_E2E_EDIT_LIVE='1'`，测试后删除该变量。这是另一个会调用真实模型的场景，只授权修改一次临时小说的一章，不使用会话级授权。

失败产物：`e2e/test-results/` 中的截图和 `trace.zip`，以及 `e2e/playwright-report/` 中的报告。在 `e2e/` 执行 `npx playwright show-report` 查看报告。
