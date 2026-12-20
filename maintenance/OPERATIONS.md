# 安装、恢复与交付

- 新 clone：在主目录放置唯一 EXE，运行 `.\workflow-monitor.exe install`。
- 升级：在无活动任务、干净且同步的 main 上运行 `.\workflow-monitor.exe update --from-exe <路径>`。首次写入 Schema v6 后不可降级到仅支持 v1-v5 的版本。
- 恢复与收尾：异常中断运行 `task recover`；明确放弃运行 `task abandon --reason <原因>`；归档或清理探索工作树统一使用 `workflow close <id> [--cleanup] [--confirmed] [--force]`。
- 诊断：使用 `diagnostics status/export`；诊断不自动上传。
- 验证：按需在 `.workflow-monitor/workflow.json` 中配置 `verification_commands`（及可选 `verification_inputs` 变更指纹范围）；为空时干净跳过。多批改动可用 `report --verify fast --compact`，持久化与完整性检查可运行 `db verify`。
- 交付：Dashboard 只读。提交、推送、PR、合并、正式 EXE 构建和发布分别等待用户确认。

## 本地测试 EXE 交付

- 收到测试 EXE 时分别核对源码同步、实际运行构建和项目模板升级。源码仓库先比较构建指纹；一致则报告已一致，无需源码修改，不一致须有对应提交或补丁。科研项目使用 `update --from-exe <路径> --check` 预览，再在授权范围内实际升级；文件替换不等于模板升级。存在定制冲突时报告需要处理，不能笼统宣称更新完成。测试构建提供 `build-notes`，构建成功不代表功能测试通过。

- 测试版说明包含待测变化、步骤与预期、已知限制、升级注意事项和源码依据；`build-notes --format markdown|json` 在项目外也可读取。正式更新日志记录功能变化，不重复记录每次构建。
- 实际升级保留 main、无活动任务、干净且同步工作树的前置检查；先处理阻塞，不强制覆盖定制文件。
