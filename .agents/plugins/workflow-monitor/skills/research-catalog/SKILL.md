---
name: research-catalog
description: >-
  Use when creating, moving, organizing, or reconciling research materials in
  resources/ or placing code and outputs in program/.
---

# 科研资料与目录归属

1. **目录索引**：本会话首次操作资料或目录结构变动时查 `.\workflow-monitor.exe catalog folder index`；新增目录先用 `catalog folder add` 登记，归属不明询问用户。
2. **严格区分 `resources/` 与 `program/`**：
   - `resources/sparks/`：自由 Markdown 灵感，可选登记。
   - `resources/plans/`：Sparks 的可执行下一步或方案。
   - `resources/tutorials/`、`resources/translations/`：文献加工与学习材料。
   - `program/`：程序、实验代码、Notebook、依赖及运行输出放这里，**不要放入 `resources/`，也不要登记为资料**。
3. **移动与修复**：移动已登记资料保留原 `catalog ID` 并更新路径；路径失效先 `catalog reconcile` 检查内容哈希，唯一匹配加 `--apply` 修复。
