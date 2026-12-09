# Novel Workbench 浏览器验收

要求：Node.js 22.12+、npm、uv/Python 3.11+。在仓库根目录执行（Windows PowerShell、Bash 均可）：

```sh
uv sync --project backend --locked
npm --prefix frontend ci
npm --prefix e2e ci
npm --prefix e2e exec -- playwright install chromium
npm --prefix e2e run check
npm --prefix e2e test
```

Linux CI 缺 Chromium 系统库时，从 `e2e/` 执行 `npx playwright install --with-deps chromium`。若后端依赖已安装在非默认虚拟环境，设置 `E2E_PYTHON` 为该环境解释器的绝对路径。

按标题筛选场景，或显示真实浏览器窗口：

```sh
npm --prefix e2e test -- -g '外部修改'
npm --prefix e2e run test:headed -- -g '拖拽'
```

测试自行启动 Vite 和 FastAPI，绑定 `127.0.0.1` 动态端口；无需先启动应用，也不会复用正在运行的工作台。每个场景拥有临时小说目录、应用状态目录和浏览器上下文，结束后清理。重启场景复用自己的小说和应用状态目录，但不复用浏览器上下文。业务操作走真实浏览器 UI；磁盘读取用于独立验证持久化，只有外部编辑场景会从浏览器之外修改已创建的临时手稿。
Vite 不启用开发热更新，防止工作区代码变动中断场景；应用自身的小说项目文件监听保持开启。

覆盖映射（原始验收步骤）：`projects.spec.ts` 1–2、14；`chapters.spec.ts` 3–5、7、15–16；`ordering.spec.ts` 6、8、17；`catalogues.spec.ts` 9、13；`relations.spec.ts` 10–12、17。

失败产物：`e2e/test-results/` 中的截图和 `trace.zip`，以及 `e2e/playwright-report/` 中的报告。在 `e2e/` 执行 `npx playwright show-report` 查看报告。
