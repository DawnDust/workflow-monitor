# 探索与资料规范

科研资料放在 `resources/` 的精简预设目录（`plans/`、`notes/`、`sparks/`）或已登记自定义文件夹。新建程序、实验代码、Notebook、依赖和运行输出统一放在仓库根目录 `program/`；不登记为资料，也不纳入资料页、catalog 或资料完整性检查，程序仍由 Git 跟踪。灵感和未成形问题放入 `sparks/`，行动方案放入 `plans/`，笔记与学习材料放入 `notes/`。

Catalog 采用文档级索引，默认自动忽略 `*_assets`、`assets`、`__pycache__` 及常见图片扩展名（可在 `.workflow-monitor/workflow.json` 的 `catalog.ignore_dir_globs` 与 `catalog.ignore_extensions` 自定义，设为空列表可关闭默认规则）。移动已登记资料时保留 catalog ID 并更新路径；操作前刷新 `catalog folder index`，分类不明确时先询问用户。`sparks/` 可自由保存 Markdown，登记到 `catalog` 是可选的；其他资料通过 `catalog` 登记。Markdown 公式使用 Markdown/LaTeX 语法。

`check` 实行分层检查：历史既有缺失与未索引文档仅作非阻塞警告，硬错误仅限配置/账本/数据库损坏或资源越界。对于已知缺失的登记项，可使用 `catalog acknowledge-missing <id> [--reason ...] [--clear]` 确认（不再产生缺失告警）。

只有证据完整且状态为 `validated` 的探索可准备 Squash PR；合并等待用户明确确认。探索结束或合入后，统一使用 `workflow close <id> [--cleanup] [--confirmed] [--force]` 归档并按需清理工作树。
