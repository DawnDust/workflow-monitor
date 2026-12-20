# Workflow Monitor 项目维护索引

动态事实只写入 `maintenance/events.jsonl`，SQLite、Context 与 Dashboard 均为可重建投影。

- [CORE.md](CORE.md)：新会话、上下文丢失或规范变更时读取的生命周期、轨道、安全与测试契约。
- [AUTOMATION.md](AUTOMATION.md)：单批/多批生命周期与验证配置。
- [RESEARCH.md](RESEARCH.md)：并行探索、Catalog 精简预设与忽略规则。
- [OPERATIONS.md](OPERATIONS.md)：安装、升级、恢复、诊断、交付与发布。

`maintenance/events.jsonl` 只追加且不得改写历史行；`.project_hooks/maintenance.sqlite3` 和测试回执均为本地生成物。
