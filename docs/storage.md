# 本地小说仓库格式（V0.1）

每个项目是一个本机文件夹。创建只接受空目录或尚不存在的目录，不接管已有内容。不要将小说放进应用源码的受管理目录。

```text
小说目录/
  project.json                         # id、title、author、description、时间戳、format_version
  chapters/
    <卷 ID>/
      volume.json                      # 卷元数据与 order
      <章 ID>.md                       # 章节；所在目录确定 parent_id
  outlines/
    book/<总纲 ID>.md
    volume/<分卷大纲 ID>.md
    chapter/<章节细纲 ID>.md
  worldbuilding/<分类或设定 ID>.md
  characters/<人物 ID>.md
  timelines/<时间线 ID>.json           # 当前剧情事件 ID 放在 meta 中
  timelines/<事件 ID>.md
  foreshadowing/<伏笔 ID>.md
  corpus/<分类或素材 ID>.md
  .workspace/
```

ID 由服务生成，使用 32 位小写十六进制字符；保留文件名和 ID 以维护引用。排序字段 `order` 为有限数值，显示编号不是文件名。分类与事件使用 `parent_id`；大纲使用 `meta.scope` 和 `meta.target_id`。时间线与卷的 JSON 直接保存资源字段，不含 `version`、`words`；其他资源保存为 UTF-8 Markdown，例如：

```markdown
---
id: 57ce01d6dad9416e84eba27e91eea313
title: 初见
kind: chapter
order: 1024
meta: {}
tags: [开篇]
created_at: '2026-12-09T12:00:00Z'
updated_at: '2026-12-09T12:00:00Z'
---
晨雾未散，旅人第一次走进这座城。
```

编辑器只读写分隔符后的正文。不要改动 ID、类型或关联字段，除非同时维护它们所引用的资源。磁盘上的 YAML 元数据必须是对象，键为无重复的字符串，不允许 YAML 别名。服务不会以空内容掩盖受管文件格式错误；应修复相应磁盘文件后重试。

字数按 Markdown 可读文本计算：每个汉字、连续的英文字母串、连续的十进制数字串分别计一；不计链接目标、标点、空白、YAML 和 Markdown 格式符。卷的字数是其子章节之和。

后端写盘时将完整文件写入目标目录的临时文件、刷盘并原子发布；写前重新校验文件哈希。资源版本也纳入相对路径，外部搬动同样会使旧版本失效。普通单文件写入不会留下截断的正文。跨目录移动包含重命名与文件替换两个操作；进程在两步之间中断时，文件可能已移到新位置但保留上一版正文及排序，大纲范围仍以 YAML 为准。没有跨进程事务锁；不要同时用多个后端服务操作同一本小说，也不要在保存瞬间由外部进程重写同一文件。文件版本冲突校验并非文件历史或备份。

目录链接、目录联接、重解析点以及硬链接到的受管文件不开放访问；目录必须使用本机绝对路径，不允许路径穿越或嵌套项目。该工作台不是隔离本机进程的沙箱。仅以本机信任用户权限运行，不对网络开放。

项目之外仅保存最近打开的绝对路径：Windows 默认 `%LOCALAPPDATA%/NovelWorkbench/recent.json`；Linux/macOS 默认 `${XDG_STATE_HOME:-~/.local/state}/novel-workbench/recent.json`。可用 `NOVEL_WORKBENCH_STATE_DIR` 改目录。删除或移动小说目录不会删除其他项目数据；移动后可从新的位置打开。
