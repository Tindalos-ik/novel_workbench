# 本地存储设计

工作台的数据分成两部分：

1. **小说项目目录**：你指定的本地文件夹，存放全部创作内容，方便直接用编辑器查看或用 Git 管理。
2. **应用私有状态目录**：存放最近打开的项目列表和 Agent 的 SQLite 数据库及会话运行目录，与小说目录分离。

## 小说项目目录结构

创建项目时由 `backend/app/repository.py` 初始化以下目录（只接受不存在或空的本地绝对路径）：

```text
小说目录/
├── project.json                   # 项目元数据（format_version: 1）
├── chapters/
│   └── <卷 ID>/
│       ├── volume.json            # 分卷元数据（JSON）
│       └── <章 ID>.md             # 章节正文与元数据（所在目录即 parent_id）
├── outlines/
│   ├── book/<总纲 ID>.md
│   ├── volume/<分卷大纲 ID>.md
│   └── chapter/<章节细纲 ID>.md
├── worldbuilding/<ID>.md          # 世界观分类与设定
├── characters/<ID>.md             # 人物卡片
├── timelines/
│   ├── <时间线 ID>.json           # 时间线元数据（JSON）
│   └── <事件 ID>.md               # 时间线事件
├── foreshadowing/<ID>.md          # 伏笔
├── corpus/<ID>.md                 # 语料分类与素材
└── .workspace/                    # 预留工作区目录
```

- **ID 规则**：由后端生成的 32 位小写十六进制 UUID（`uuid4().hex`），用作文件名和跨资源关联键，重命名或移动位置时保持不变。
- **排序值 `order`**：有限浮点数，用于列表展示和拖拽插值，不影响文件名。新建资源未指定 `order` 时，同组首项为 `0`，之后按最大排序值递增（时间线事件步长 `1`，其他资源步长 `1024`）。

## 文件格式

### JSON 资源

`project.json`、`chapters/<卷 ID>/volume.json`、`timelines/<时间线 ID>.json` 使用 UTF-8 编码、2 空格缩进的 JSON，直接保存字段（不写入运行时计算的 `version` 和 `words`）。

### Markdown + YAML Front Matter

其余资源保存为 UTF-8 Markdown，头部用 `---` 包裹 YAML 元数据，正文紧随其后：

```markdown
---
id: 57ce01d6dad9416e84eba27e91eea313
title: 初见
kind: chapter
order: 1024
meta: {}
tags:
- 开篇
created_at: '2026-12-09T12:00:00Z'
updated_at: '2026-12-09T12:00:00Z'
---
晨雾未散，旅人第一次走进这座城。
```

- 章节的 `parent_id` 由其所在的 `<卷 ID>` 目录名决定，落盘时不重复写入 Front Matter，读取时自动回填。
- Front Matter 解析器（`backend/app/markdown.py`）要求顶层是无重复字符串键的映射，禁用 YAML 别名与 `body` 键。

## 版本校验、原子写盘与路径约束

核心实现位于 `backend/app/files.py` 和 `backend/app/repository.py`：

- **版本号计算**：
  - 项目版本 = `sha256(project.json 原始字节)`。
  - 资源版本 = `sha256(f"{文件字节 SHA-256}:{相对路径}")`。内容变化或被外部移动到其他目录，版本号都会改变。
- **原子写入**：先写入目标目录下的临时文件（`.novel-*.tmp`）并 `fsync`，再比对目标文件当前哈希，一致后通过 `os.replace` 替换（新建时使用不覆盖目标的原子发布）。
- **跨目录移动**：章节跨卷移动或大纲切换 `scope` 时，先在目标目录生成临时文件，校验源文件内容未变且目标路径不存在，再执行重命名与替换；中途发生 I/O 异常会尝试回滚。
- **路径校验**：`files.py:checked()` 拒绝符号链接、Windows 重解析点、硬链接（`st_nlink > 1`）、路径穿越（`..`）、UNC 路径以及嵌套项目目录。

## 字数统计

前后端保持一致规则（`backend/app/markdown.py:count_words` 与 `frontend/src/features/editor/words.ts`）：

1. 用 CommonMark / remark 解析 Markdown AST，提取标题、段落、代码块和可见 HTML 文本（忽略 `<script>`、`<style>`、链接 URL、标点和 Markdown 语法符号）。
2. 按正则匹配计数：每个汉字计 1 字，每段连续英文字母（`[A-Za-z]+`）计 1 字，每段连续十进制数字计 1 字。
3. 分卷的 `words` 为其下所有章节字数之和，全书字数为各卷之和。

## 应用私有状态目录

默认目录按以下优先级确定（`backend/app/projects.py:default_state_dir`）：

1. 环境变量 `NOVEL_WORKBENCH_STATE_DIR`
2. Windows：`%LOCALAPPDATA%/NovelWorkbench`
3. macOS / Linux：`${XDG_STATE_HOME:-~/.local/state}/novel-workbench`

目录内容：

- **`recent.json`**：保存最近打开的项目绝对路径数组（最多 30 条），原子写入。
- **`sessions/<project_id>/<state_key>/`**：每个 Agent 会话对应的私有目录，存放原生会话记录、临时配置文件或本地会话绑定文件。分支（Fork）出的会话复用原会话的 `state_key` 目录并绑定新的 `native_id`。
- **`agents.sqlite3`**：Agent 专用数据库（按需初始化，开启 `WAL` 与外键约束，`backend/app/agents/store.py`），包含 8 张表：

| 表名 | 用途 |
| --- | --- |
| `sessions` | 会话元信息（项目 ID、Provider、`cwd`、标题、分组、归档状态、运行状态、`native_id`、`state_key`、当前任务、会话级配置） |
| `tasks` | 每次消息触发的任务记录（状态、创建/开始/结束时间、错误信息） |
| `events` | 按自增 `seq` 持久化的统一事件流（用于历史分页、SSE 增量推送与导出） |
| `approvals` | 当前待处理的权限审批项（关联 `request_id`、`task`、过期时间与选项） |
| `task_anchors` | 支持定点分支时的任务原生锚点映射 |
| `session_fields` | Provider 动态返回的会话配置字段定义 |
| `settings` | 全局与项目级配置，以及工作台默认 Provider 偏好（`provider = "@workbench"`） |
| `executables` | 手动指定的本机 CLI 可执行文件绝对路径覆盖 |

服务启动打开数据库时，会自动清理上次异常退出遗留的活动会话：将未结算任务标记为 `failed`，将待审批项结算为 `interrupted`，并重置连接状态。
