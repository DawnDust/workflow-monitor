# 使用仪表盘

仪表盘用于观察和导航。生命周期写入由 AI 或高级 CLI 通过结构化服务完成。

## 主要页面

仪表盘采用精简的 4 页结构：

- **概览（Overview）：**异常与待处理警告、**资料登记健康度**（已登记数、未索引文档、缺失文件及已确认缺失数）、工作区指标、当前目标、判断、断点与下一步。
- **工作区（Workspaces）：**展示各开放/已归档工作流分支的实时任务周期、未提交改动、历史记录、残留工作树提醒，以及未纳管的外部 Git 工作树。
- **资料（Resources）：**导航精简预设目录（`plans/`、`notes/`、`sparks/`）与自定义资料目录，展示文档级登记状态，默认自动忽略 `*_assets` 与图片扩展名。
- **设置（Settings）：**语言、状态解释、高级交付和诊断视图，以及产品信息。

## 设置

“语言”只改变本机系统文字。“解释”说明已知工作流和 Git 状态。“高级查看”保留版本状态、动作可用性、诊断和原始事件；成本较高的内容仅在展开时加载。“关于”注明作者 DawnDust，并提供官方仓库、用户手册、版本、构建提交、MIT License、问题反馈和私密漏洞报告入口。

外部链接只有在用户明确点击后才会打开；项目内容和诊断数据不会自动上传。

![Workflow Monitor 设置页](../assets/workflow-monitor-settings.png)

主题和刷新按钮继续位于顶部，不属于设置配置。

## 资料和灵感

项目资料放在精简预设目录 `resources/plans/`、`resources/notes/`、`resources/sparks/`（或已登记自定义目录）。`resources/sparks/` 是低约束的 Markdown 灵感池：未登记灵感可以自由保存，需要时可选择性登记到 catalog。程序代码、依赖、Notebook 和运行输出统一放在根目录 `program/`，不登记为资料。

## 诊断

内部故障可能生成本地轮转、脱敏的诊断记录。导出只会在本机生成 ZIP。附加到 Issue 前必须逐项检查；程序不会自动上传任何内容。

## 资料路径与文件夹

资料页是轻量目录用途索引和文档级登记清单：左侧目录树显示名称、非零数量和告警标记；右侧集中显示当前目录的用途、位置和打开操作，并列直属子目录和文件。待登记和缺失文档保留标记；目录展开、选择和键盘焦点在刷新时保留。自定义目录通过 `catalog folder add --path <目录> --name <名称> --purpose <用途>` 登记。

默认情况下，catalog 扫描与 `check` 会自动忽略 `*_assets`、`assets`、`__pycache__` 以及常见图片扩展名（`.png`、`.jpg`、`.jpeg`、`.gif`、`.svg`、`.webp`、`.bmp`、`.ico`）。可在 `.workflow-monitor/workflow.json` 中通过 `catalog.ignore_dir_globs` 与 `catalog.ignore_extensions` 自定义或覆盖（设为空列表可关闭默认忽略规则）。

每次资料文件操作前，AI 重新运行只读 `catalog folder index`（JSON 使用 `--format json`）。希望纳入资料管理的输出使用 `catalog ingest <来源> --kind output --folder <resources 中的目标目录>`。

发现登记路径失效时，先运行 `catalog reconcile` 只读搜索项目内候选；唯一 SHA-256 匹配可使用 `catalog reconcile --apply` 修复原登记并保留 catalog ID 与元数据。对于已知且暂时不需告警的缺失项，可使用 `catalog acknowledge-missing <id> [--reason ...]` 确认（传 `--clear` 可取消确认）。

`check` 实行分层检查：历史既有的缺失与未索引文档仅作非阻塞警告，硬错误仅限配置、账本/SQLite 损坏或资源路径越界。

确实受阻时，使用 `end --result blocked --note <说明> --blocker <原因> --evidence <证据> --next <恢复条件>`；未完成的验证如实保存。命令失败保留活动任务，只在用户明确放弃时使用 `task abandon`。修复均通过命令追加事件，历史日志行不改写。
