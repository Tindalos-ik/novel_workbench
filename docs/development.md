# 开发与测试指南

## 环境与依赖

需要 Node.js 22.12+（运行 E2E 需 22.13+，用于 `node:sqlite`）、npm、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

安装依赖：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
```

## 本地启动

一键启动前后端（推荐）：

```sh
node start.mjs
```

`start.mjs` 会同时拉起：

- 后端：`uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
- 前端：Vite 开发服务器（`http://127.0.0.1:5173`），将 `/api/v1` 请求与 SSE 流同源代理到 `NOVEL_API_URL`（默认 `http://127.0.0.1:8000`）

也可以在两个终端分别运行：

```sh
uv run --directory backend --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
npm --prefix frontend run dev
```

## 常用环境变量

| 变量 | 用途 |
| --- | --- |
| `NOVEL_WORKBENCH_STATE_DIR` | 指定应用私有状态目录（存放 `recent.json`、`agents.sqlite3` 及会话运行目录） |
| `NOVEL_API_URL` | 前端 Vite `/api/v1` 代理的目标后端地址（默认 `http://127.0.0.1:8000`） |
| `E2E_PYTHON` | E2E 测试使用的 Python 解释器绝对路径（默认使用 `backend/.venv`） |

## 常规构建与测试

以下测试完全本地运行，不调用外部模型：

```sh
# 前端类型检查、生产构建与 Vitest 单元测试
npm --prefix frontend run check
npm --prefix frontend run build
npm --prefix frontend test

# 后端 pytest 单元测试（含 V1 核心与 Agent 运行时/协议单测）
uv run --directory backend --locked pytest
```

浏览器端到端测试见 [e2e/README.md](../e2e/README.md)。

## 可选：原生 CLI 联调测试

后端测试套件包含几个默认跳过的联调用例，用于直接测试本机已安装并登录的原生 CLI（运行在独立临时目录中，不改动日常项目和状态）：

| 环境变量 | 对应测试文件 | 测试内容 |
| --- | --- | --- |
| `NOVEL_WORKBENCH_OMP_CONNECT=1` | `backend/tests/test_agent_omp.py` | OMP 真实握手与同原生 ID 重连（不发推理请求） |
| `NOVEL_WORKBENCH_OMP_LIVE=1` | `backend/tests/test_agent_omp_live.py` | OMP 驱动直连：推理、审批、图片、取消与恢复（可用 `NOVEL_WORKBENCH_OMP_EXE` 指定路径） |
| `WORKBENCH_OMP_SMOKE=1` | `backend/tests/test_agent_runtime_smoke.py` | 完整 FastAPI + SQLite + OMP：SSE 断线续接、审批取消、服务重启后恢复会话（可用 `WORKBENCH_OMP_EXECUTABLE` 指定路径） |
| `NOVEL_WORKBENCH_CODEX_LIVE=1` | `backend/tests/test_agent_codex.py` | Codex 真实模型目录与会话恢复边界（可用 `NOVEL_WORKBENCH_CODEX_EXE` 指定路径） |
| `NOVEL_WORKBENCH_AGY_LIVE=1` | `backend/tests/test_agent_agy.py` | Antigravity ACP v1 真实模型目录、恢复与分支（可用 `NOVEL_WORKBENCH_AGY_EXE` 指定路径） |

运行示例（Bash）：

```sh
WORKBENCH_OMP_SMOKE=1 uv run --directory backend --locked pytest -q -s tests/test_agent_runtime_smoke.py
```

PowerShell：

```powershell
$env:WORKBENCH_OMP_SMOKE = '1'
try { uv run --directory backend --locked pytest -q -s tests/test_agent_runtime_smoke.py }
finally { Remove-Item Env:WORKBENCH_OMP_SMOKE }
```
