# 科研与研究篇章规范

每个分支最多一个 active 研究篇章。探索任务可创建或修订关联篇章，其他分支版本只读展示；任务引用篇章和探索 ID，不复制目标状态。

篇章允许反复推进和关联多轮探索。进入 `paused` 时必须记录 `interruption`（暂时中断）或 `temporary-closure`（暂时收束）及说明；暂停后可插入另一篇章，待其不再 active 后恢复旧篇章。`completed` 与 `cancelled` 永久封存，不得重开。

新证据改变当前判断时，使用 `stage update --revision ... --summary ... --evidence ...` 或 `report --stage-update` 追加判断修订，并引用至少一项证据。

探索启动使用 `--stage auto|new|none|篇章ID`；新篇章通过 `--new-stage` 同次创建，无需额外维护周期。已有活动篇章时必须明确暂停原因，不自动替换。维护默认不关联篇章。

科研资料放在 `resources/` 的资料预设或已登记自定义文件夹。新建程序、实验代码、Notebook、依赖和运行输出统一放在仓库根目录 `program/`；不登记为资料，也不纳入资料页、catalog、资料完整性检查或资料审阅，程序仍由 Git 跟踪。灵感和未成形问题放入 `sparks`，形成下一步行动或研究方案后放入 `plans`，成型的来源解读和学习材料放入 `tutorials`。移动已登记资料时保留 catalog ID 并更新路径；操作前刷新 `catalog folder index`，分类不明确时先询问用户。Sparks 可自由保存 Markdown，登记到 `catalog` 是可选的；其他资料通过 `catalog` 登记。Markdown 公式使用 Markdown/LaTeX 语法。

只有证据完整且状态为 `validated` 的探索可准备 Squash PR；合并等待用户明确确认。成功合入 `main` 后，使用 `exploration archive-validated <分支>` 记录归档。

审阅按篇章、探索、资料分类，优先聚焦硬完整性问题、显式判断修订及未审阅变化；周期提醒默认关闭（`review_interval_days` 默认 `0`，按需设正整数开启），稳定参考不作周期提醒，示例只检查完整性；详见 AUTOMATION.md。
