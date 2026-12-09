# 小说工作台 · Novel Workbench V0.1

面向长篇小说的本地创作工作台。可管理分卷、章节、三级大纲、世界观、人物、时间线、伏笔与语料。正文和资料写入你指定的本地小说目录，不需要账户、数据库或云服务。

## 安装与启动

需要 Node.js 22.12+、npm、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在项目根目录运行（Windows PowerShell、macOS/Linux 终端均可）：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
node start.mjs
```

打开 <http://127.0.0.1:5173>。按 Ctrl+C 停止；前后端默认只监听本机回环地址，占用 5173 和 8000 端口。

开发时也可分别运行：

```sh
uv run --directory backend --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
npm --prefix frontend run dev
```

## 开始写作

1. 选择「创建小说项目」，输入本机绝对路径，例如 `D:/小说/新作品`。目录须为空或不存在。「打开小说项目」接受已有 `project.json` 的项目目录；顶栏可切换最近使用的项目、编辑项目信息。
2. 在「章节」新建分卷，再新建章节。用拖动手柄排序或移卷，也可从「更多操作」选择上移、下移或「移至分卷」。侧栏显示章、卷、全书字数。「大纲」按总纲、分卷大纲、章节细纲组织，卷章与对应大纲可双向打开。
3. Markdown 正文默认在停止输入约 750 毫秒后自动保存；也可按 Ctrl/⌘+S。活动栏设置中可切换主题、调整字号行高、关闭自动保存。外部文件发生变化时，已保存的正文会刷新，未保存草稿会保留并提示冲突。

正文只存于本机小说目录；浏览器仅持久化界面偏好。草稿停留在当前网页内存，别把浏览器的关闭提示当作备份。项目移动后，用新路径重新打开。外部编辑建议只改 YAML 分隔符以下的正文，并保留资源 ID。

## 开发与验证

- `frontend/`：React、TypeScript、Vite、Tailwind CSS、shadcn/ui、Lucide、Zustand、React Router、TanStack Query、CodeMirror 6、dnd-kit。
- `backend/`：FastAPI、Pydantic、uv、watchfiles、PyYAML；通过 `pathlib` 统一写盘。
- 新增业务入口，参考 [工作台架构与模块注册](docs/architecture.md)。磁盘和 HTTP 契约见 [存储规范](docs/storage.md)、[API](docs/api.md)、[资料库元数据](docs/library-contract.md)。

```sh
npm --prefix frontend run build
npm --prefix frontend test
uv run --directory backend --locked pytest
```

真实浏览器验收见 [e2e/README.md](e2e/README.md)。

## 使用边界

- 浏览器通过输入本机绝对路径选择项目目录，不获取操作系统目录选择器的绝对路径。语料可通过浏览器文件选择器导入 Markdown/TXT。
- Markdown 预览不执行 HTML，也不加载外部图片，只显示图片说明。章节、分卷字数基于可读正文，不含 Markdown 标记或 YAML。
- 这是单机工作台，不提供历史恢复、云同步、协作、AI 或 Agent 功能。定期备份整个小说目录；不要同时启动多个后端管理同一本小说。
