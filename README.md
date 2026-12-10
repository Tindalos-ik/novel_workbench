# 小说工作台 · Novel Workbench V2.0

面向长篇小说的本地创作工作台。分卷、章节、大纲、世界观、人物、时间线、伏笔和语料仍保存在你指定的小说目录。**V1 项目直接打开，文件格式和已有数据不迁移。** 不使用 Agent 时，写作功能不需要登录、安装 CLI 或访问模型服务。

## 安装与启动

需要 Node.js 22.12+、npm、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在项目根目录运行（Windows PowerShell、macOS/Linux 终端均可）：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
node start.mjs
```

打开 <http://127.0.0.1:5173>，首次启动可直接创建或打开小说项目，不会自动启动 Agent。按 Ctrl+C 停止工作台；前后端默认只监听本机回环地址，占用 5173 和 8000 端口。

开发时也可分别运行：

```sh
uv run --directory backend --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
npm --prefix frontend run dev
```

## 开始写作

1. 选择「创建小说项目」，输入本机绝对路径，例如 `D:/小说/新作品`。目录须为空或不存在。「打开小说项目」接受已有 `project.json` 的项目目录；顶栏可切换最近使用的项目、编辑项目信息。
2. 在「章节」新建分卷，再新建章节。用拖动手柄排序或移卷，也可从「更多操作」选择上移、下移或「移至分卷」。侧栏显示章、卷、全书字数。「大纲」按总纲、分卷大纲、章节细纲组织，卷章与对应大纲可双向打开。
3. Markdown 正文默认在停止输入约 750 毫秒后自动保存；也可按 Ctrl+S。活动栏设置中可切换主题、调整字号行高、关闭自动保存。外部文件发生变化时，已保存的正文会刷新，未保存草稿会保留并提示冲突。

## 使用 Agent（可选）

1. **本机准备。** 只使用你已安装的 OMP、Codex 或 Antigravity（`agy`）原生 CLI；工作台不会安装、升级或代为登录。需要模型授权时，先按该 CLI 的官方方式在本机登录；不要在工作台输入密钥。「设置 → Agent 设置」可查看安装路径、版本和能力，点「重检版本」或「测试连接」。自动发现不到时，可手动选择你信任的绝对可执行路径，再用「恢复自动发现」清除覆盖。Windows 选原生 `.exe`（例如 `codex.exe`，不要选 npm 的 `.cmd` 包装器）。连接测试只验证原生握手，不发送生成请求。
2. **设置并开聊。** 可设全局或当前项目的默认 Agent，项目可继承全局；默认不可用时要手动另选，不会替换已有会话。在一级「Agent」栏目新建会话，聊天占据中央工作区，与文档共享标签。可在全局、项目或「模型与思考」会话设置中选择模型、思考强度以及适配器提供的权限项；生效时机以设置标注为准。「读取模型目录」不保证账号能用目录中的模型。
3. **引用手稿。** 例如输入「检查这段伏笔与人物设定是否一致」，键入 `@` 搜索并选中章节或人物等资料，发送前可移除引用。应用提交所选资源的**已保存版本**，不会把未保存草稿或整本小说自动作为引用附上。支持 UTF-8 文本附件；图片取决于 CLI 和当前模型能力。项目指令可手动查看、编辑并保存，工作台不会自动覆盖。
4. **审批与继续。** 需要审批时，查看命令或文件信息后选择原生提供的选项；过期不默认同意。切换文档或关闭聊天标签不会停止任务。「停止任务」请求取消当前任务；「关闭进程」会停止任务并保留会话；有原生记录时可「恢复会话」。恢复失败不会自动新开、重发或换模型。可复制公开对话，或「导出 Markdown」下载保存的输入和公开回复；导出不含工具参数、审批记录与附件字节。

**小说项目根是 Agent 的默认工作目录（cwd），不是文件访问沙箱。** 文件和命令权限取决于原生 CLI 的配置、平台与审批。已授权的操作可能直接落盘；受管文件可回到共享文档标签查看，外部修改仍会触发 V1 冲突保护。分支、取消或关闭进程不会撤销已发生的文件变化。模型服务可能收到提示、所选资料、附件及原生工具读取的内容；本机运行 CLI 不等于模型离线。图片、排队、追加、压缩、分支和用量取决于实际能力，没有数据会标为不可用；费用估算不是账单或剩余额度。

**本机验收范围：** OMP 已用 `openai-codex/gpt-6.2-sol` 跑通真实浏览器回复、原生审批与重启恢复；也记录到一次无文本的原生失败回合。Antigravity 在调研时遇到许可错误，之后一次产品 API 验收使用其原生默认模型成功答回测试标记。Codex 已验证握手与模型目录；本机目录未提供 `gpt-6.2-sol`，未切换模型冒充成功。各版本的证据和限制见[验收记录](docs/agent-v2-plan.md#发布验收记录)与独立协议调研：[OMP](docs/agent-omp.md)、[Codex](docs/agent-codex.md)、[Antigravity](docs/agent-agy.md)。需要复验请运行[真实浏览器 smoke](e2e/README.md#可选真实-omp-smoke)，普通回归不会发送模型请求。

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
