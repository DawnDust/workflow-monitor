---
name: research-catalog
description: >-
  Use when creating, moving, organizing, or reconciling research materials in
  resources/ or placing code and outputs in program/.
---

# 科研资料命令速查

- 查目录用途：`.\workflow-monitor.exe catalog folder index`；新增目录先 `catalog folder add --path ... --name ... --purpose ...`。
- 归属：`resources/{sparks,plans,tutorials,translations}/` 放资料（`sparks/` 可选登记）；代码与运行输出放 `program/`，不登记。
- 移动/修复：移动保留原 `catalog ID` 并 `catalog update <id> --path ...`；失效先 `catalog reconcile`，唯一哈希匹配再加 `--apply`。
