---
name: research-catalog
description: >-
  Use when creating, moving, organizing, or reconciling research materials in
  resources/ or placing code and outputs in program/.
---

# 科研资料命令速查

- 查目录用途：`.\workflow-monitor.exe catalog folder index`；新增目录先 `catalog folder add --path ... --name ... --purpose ...`。
- 归属与忽略：`resources/{plans,notes,sparks}/` 放资料（`sparks/` 可选登记）；代码与运行输出放 `program/`，不登记。默认自动忽略 `*_assets` 与常见图片扩展名（可在 `workflow.json` 的 `catalog.ignore_dir_globs` / `catalog.ignore_extensions` 配置）。
- 移动/修复：移动保留原 `catalog ID` 并 `catalog update <id> --path ...`；失效先 `catalog reconcile`（唯一哈希匹配再加 `--apply`）；已知缺失使用 `catalog acknowledge-missing <id> [--reason ...] [--clear]`。
- 分层检查：`check` 将历史既有缺失与未索引文档视为非阻塞警告，仅硬错误阻断提交。
