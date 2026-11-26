"""Project scaffolding, managed-file migration, and auditable upgrades."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ... import EXECUTABLE_NAME
from ..config_paths import (
    PRIMARY_CONFIG_PATH,
    PRIMARY_INSTALLATION_PATH,
    has_project_config,
    read_project_config,
    resolve_config_path,
    resolve_config_relative,
    resolve_installation_path,
    resolve_installation_relative,
)
from ..git.build_identity import build_identity
from ..git import client as git_client
from .resource_layout import PROGRAM_DIRECTORY, RESOURCE_DIRECTORIES, ensure_resource_directories
from ..persistence.store import (
    SCHEMA_VERSION,
    append_events,
    canonical_json,
    ensure_database,
    load_events,
    new_event,
    validate_projection,
)
from ..persistence.database import integrity_check, latest_active_task_id
from .runtime import write_pointer, cached_executable, legacy_runtime_root


TEMPLATE_VERSION = 25
INSTALLATION_PATH = PRIMARY_INSTALLATION_PATH
CONFIG_PATH = PRIMARY_CONFIG_PATH
AGENTS_BEGIN = "<!-- project-maintenance-hooks:begin -->"
AGENTS_END = "<!-- project-maintenance-hooks:end -->"
GITIGNORE_BEGIN = "# project-maintenance-hooks:begin"
GITIGNORE_END = "# project-maintenance-hooks:end"
GITATTRIBUTES_BEGIN = "# project-maintenance-hooks:begin"
GITATTRIBUTES_END = "# project-maintenance-hooks:end"

HOOK_TEMPLATE = """#!/bin/sh
# project-maintenance-hooks managed
if [ -x "./workflow-monitor.exe" ]; then
  ./workflow-monitor.exe pre-commit
else
  echo "缺少项目根目录的 workflow-monitor.exe，无法执行提交检查" >&2
  exit 1
fi
"""

AGENTS_BLOCK = """<!-- project-maintenance-hooks:begin -->
## 项目维护生命周期

- 写用主目录 `.\\workflow-monitor.exe`（工作区加 `--project <路径>`）；本文件即日常契约，已注入上下文不重跑 `context --view brief`。
- 只读不 `start`/`end`；写前 `start --compact`（`main` 用 `stable`，探索 `research|experiment|sandbox --topic <slug>`，不明询问用户）。
- 单批直用 `end --compact`（篇章无改默认 `reviewed-no-change`，探索自动提交）；多批按需 `report --verify fast --compact`，受阻 `end --result blocked --blocker ... --next ...`。
- 资料放 `resources/`（`sparks/`、`plans/`、`tutorials/`）；程序放 `program/`，不登记为资料。首改资料或目录变动查 `catalog folder index`，移动保 `catalog ID`，失效 `catalog reconcile`，保持 `check` 通过。
- 禁改账本/SQLite/sidecar；崩溃 `task recover`。仅 `validated` 可 PR；push/合并/`task abandon`/`db rebuild`/升级须确认。
- 理论物理任务按需阅读 `maintenance/PHYSICS_RESEARCH_ROADMAP.md`（不是强制阶段、验收项或门禁）；理解指南见 `RESEARCH_UNDERSTANDING_GUIDE.md`。

## 多工作树并行

- 探索在 `.worktrees/`，每区一任务；续办 `start --workflow <ID>`，恢复 `task resume`，分歧 `conflict list/show`（历史加 `--full`）。

## AI 代理简短调用

- 排查 `context --view verification`；看板 `Start-Process .\\workflow-monitor.exe`。
<!-- project-maintenance-hooks:end -->"""

GITIGNORE_BLOCK = """# project-maintenance-hooks:begin
.project_hooks/
__pycache__/
*.py[cod]
.pytest_cache/
/.coverage
/.coverage.*
.venv/
build/
dist/
/workflow-monitor.exe
/.worktrees/
/diagnostics-export/
# project-maintenance-hooks:end"""

GITATTRIBUTES_BLOCK = """# project-maintenance-hooks:begin
.githooks/* text eol=lf
.gitignore text eol=lf
.gitattributes text eol=lf
AGENTS.md text eol=lf
.agents/plugins/workflow-monitor/** text eol=lf
maintenance/*.md text eol=lf
maintenance/events.jsonl text eol=lf merge=union
# project-maintenance-hooks:end"""

MAINTENANCE_README = """# Workflow Monitor 项目维护索引

动态事实只写入 `maintenance/events.jsonl`，SQLite、Context、Dashboard、交接和研究篇章视图均为可重建投影。

- [CORE.md](CORE.md)：新会话、上下文丢失或规范变更时读取的生命周期、轨道、安全、测试和篇章契约。
- [RESEARCH.md](RESEARCH.md)：研究篇章、探索、Catalog 与 Sparks。
- [PHYSICS_RESEARCH_ROADMAP.md](PHYSICS_RESEARCH_ROADMAP.md)：理论物理研究路线参考；相关研究任务按需阅读，不作为门禁。
- [OPERATIONS.md](OPERATIONS.md)：安装、升级、恢复、诊断、交付与发布。

`maintenance/events.jsonl` 只追加且不得改写历史行；`.project_hooks/maintenance.sqlite3` 和测试回执均为本地生成物。
"""

MAINTENANCE_CORE = """# Workflow Monitor 核心契约

1. 日常规范以 `AGENTS.md` 为唯一契约；本文件供人类及异常处理时按需查阅。只读咨询不 `start`；首次写入前 `start --compact`。
2. `main` 用 `--track stable`，探索用 `research|experiment|sandbox --topic <slug>`；不确定时询问用户。
3. 单批改动可直接 `start --compact` → `end --compact`（探索默认自动提交）；多批中途按需 `report --verify fast --compact`，受阻用 `end --result blocked --blocker ... --next ...`。
4. `end` 按软件指纹补齐门禁回执（软件改动 `fast/full`，`release` 为 `fast/release`；纯文档走内置检查）。
5. 关联篇章无改动时 `end` 默认 `reviewed-no-change`（不额外写冗余 `review.recorded`），有篇章事件记 `updated`；判断变化用 `report --stage-update ...` 或 `stage update --revision ... --summary ... --evidence ...`。
6. 资料操作首次或目录变动查 `catalog folder index`，移动保原 ID，失效用 `catalog reconcile`；程序与输出放 `program/`，不登记。
7. 禁改 `maintenance/events.jsonl`、SQLite、活动 sidecar；push、PR、合并、重建、升级、`task abandon` 须用户确认。
8. 组合启动、验证与按需审阅见 [AUTOMATION.md](AUTOMATION.md)（`review_interval_days` 默认 `0`）。
"""

MAINTENANCE_RESEARCH = """# 科研与研究篇章规范

每个分支最多一个 active 研究篇章。探索任务可创建或修订关联篇章，其他分支版本只读展示；任务引用篇章和探索 ID，不复制目标状态。

篇章允许反复推进和关联多轮探索。进入 `paused` 时必须记录 `interruption`（暂时中断）或 `temporary-closure`（暂时收束）及说明；暂停后可插入另一篇章，待其不再 active 后恢复旧篇章。`completed` 与 `cancelled` 永久封存，不得重开。

新证据改变当前判断时，使用 `stage update --revision ... --summary ... --evidence ...` 或 `report --stage-update` 追加判断修订，并引用至少一项证据。

探索启动使用 `--stage auto|new|none|篇章ID`；新篇章通过 `--new-stage` 同次创建，无需额外维护周期。已有活动篇章时必须明确暂停原因，不自动替换。维护默认不关联篇章。

科研资料放在 `resources/` 的资料预设或已登记自定义文件夹。新建程序、实验代码、Notebook、依赖和运行输出统一放在仓库根目录 `program/`；不登记为资料，也不纳入资料页、catalog、资料完整性检查或资料审阅，程序仍由 Git 跟踪。灵感和未成形问题放入 `sparks`，形成下一步行动或研究方案后放入 `plans`，成型的来源解读和学习材料放入 `tutorials`。移动已登记资料时保留 catalog ID 并更新路径；操作前刷新 `catalog folder index`，分类不明确时先询问用户。Sparks 可自由保存 Markdown，登记到 `catalog` 是可选的；其他资料通过 `catalog` 登记。Markdown 公式使用 Markdown/LaTeX 语法。

只有证据完整且状态为 `validated` 的探索可准备 Squash PR；合并等待用户明确确认。成功合入 `main` 后，使用 `exploration archive-validated <分支>` 记录归档。
"""

MAINTENANCE_OPERATIONS = """# 安装、恢复与交付

- 新 clone：在主目录放置唯一 EXE，运行 `.\\workflow-monitor.exe install`。
- 升级：在无活动任务、干净且同步的 main 上运行 `.\\workflow-monitor.exe update --from-exe <路径>`。首次写入 Schema v6 后不可降级到仅支持 v1-v5 的版本。
- 恢复：异常中断运行 `task recover`；明确放弃运行 `task abandon --reason <原因>`。
- 诊断：使用 `diagnostics status/export`；诊断不自动上传。
- 验证：完成一批相关代码修改后使用 `report --verify fast --compact`；结束时自动补齐同一软件输入指纹的回执（软件改动 `fast/full`，`release` 为 `fast/release`；纯文档和治理改动使用内置检查），持久化与完整性检查可按需运行 `db verify`。
- 交付：Dashboard 只读。提交、推送、PR、合并、正式 EXE 构建和发布分别等待用户确认。
"""

LEGACY_MAINTENANCE_README = ""


class ProjectManagerError(RuntimeError):
    pass


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def text_hash(content: str) -> str:
    return sha256_bytes(content.encode("utf-8"))


def default_config() -> dict:
    return {
        "version": 3,
        "enabled": True,
        "timezone": "Asia/Shanghai",
        "state_dir": ".project_hooks",
        "backend": "project_hooks",
        "verification_commands": {},
        "review_interval_days": 0,
        "core_read_order": ["maintenance/CORE.md"],
        "context_command": ".\\workflow-monitor.exe context --view brief --format markdown",
        "maintenance_store": {
            "engine": "sqlite",
            "database": ".project_hooks/maintenance.sqlite3",
            "journal": "maintenance/events.jsonl",
            "schema_version": SCHEMA_VERSION,
        },
        "branch_policy": {
            "default_branch": "main",
            "exploration_types": ["research", "experiment", "sandbox"],
            "archive_prefix": "archive",
            "success_integration": "squash_pr",
            "require_user_merge_confirmation": True,
        },
        "git_auto_commit": {"enabled": True, "eligible_task_sizes": ["large"]},
    }


MAINTENANCE_RESEARCH += '\n审阅按篇章、探索、资料分类，优先聚焦硬完整性问题、显式判断修订及未审阅变化；周期提醒默认关闭（`review_interval_days` 默认 `0`，按需设正整数开启），稳定参考不作周期提醒，示例只检查完整性；详见 AUTOMATION.md。\n'
MAINTENANCE_AUTOMATION = """# 自动填报与验证

日常使用 `start --compact → end --compact`；长任务中途按需 `report --verify fast --compact`。三个入口均支持 `--input-json <文件或 ->`（`-` 从标准输入读取 JSON）。

`start` 必填 `--scope`（`--kind` 默认 `code`，`--acceptance` 可选），按需传 `--track` 与 `--topic`。探索 `stage` 默认 `auto`：有活动篇章则关联，无活动篇章可直接无篇章启动，新建用 `--stage new --new-stage '{...}'`。

`end` 省略 `--result`/`--note`/`--attempt-state` 时默认 `completed` 与 `validated`（`hypothesis`/`evidence`/`conclusion` 均可选，仅沉淀理论结论时填写）。探索任务默认在干净归属路径上随 `pre-commit` 自动提交（`--git-commit never` 可禁用）。关联篇章且无修订时，`end` 自动将 `stage_review` 设为 `reviewed-no-change` 且不追加冗余 `review.recorded`；有篇章事件或显式 `--stage-review`/`--reviews` 时按需记录。

`end` 自动补齐 `verification_commands` 定义的本地测试回执；`--check-only` 只读检查门禁。失败时在 stderr 输出单行 JSON 回执及日志路径；恢复用 `task recover`。查询 `status --all`、`workflow list/show`、`conflict list`、`version --compact` 默认输出精简视图，查全量历史加 `--full`。周期提醒默认关闭（`review_interval_days` 默认 `0`），按需通过 `review list/show` 处理硬完整性问题或显式修订。
"""


EXE_HANDOFF_HINT = "- 收到测试 EXE 时分别核对源码同步、实际运行构建和项目模板升级。源码仓库先比较构建指纹；一致则报告已一致，无需源码修改，不一致须有对应提交或补丁。科研项目使用 `update --from-exe <路径> --check` 预览，再在授权范围内实际升级；文件替换不等于模板升级。存在定制冲突时报告需要处理，不能笼统宣称更新完成。测试构建提供 `build-notes`，构建成功不代表功能测试通过。"
MAINTENANCE_README = MAINTENANCE_README.replace("- [OPERATIONS.md]", "- [RESEARCH_UNDERSTANDING_GUIDE.md](RESEARCH_UNDERSTANDING_GUIDE.md)：科研结果理解与证明阅读参考，按需使用，不作为门禁。\n- [OPERATIONS.md]")
MAINTENANCE_OPERATIONS += "\n## 本地测试 EXE 交付\n\n" + EXE_HANDOFF_HINT + "\n\n- 测试版说明包含待测变化、步骤与预期、已知限制、升级注意事项和源码依据；`build-notes --format markdown|json` 在项目外也可读取。正式更新日志记录功能变化，不重复记录每次构建。\n- 实际升级保留 main、无活动任务、干净且同步工作树的前置检查；先处理阻塞，不强制覆盖定制文件。\n"


PLUGIN_JSON = (
    '{\n'
    '  "name": "workflow-monitor",\n'
    '  "description": "Workflow Monitor lifecycle skills and safety guard hooks for research Git repositories."\n'
    '}\n'
)

_SESSION_START_HOOK_CMD = (
    "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File hooks\\session-start.ps1"
)

PLUGIN_SESSION_START_PS1 = r"""$ErrorActionPreference = 'Stop'
function Get-Prop($obj, [string]$name) {
    if ($null -eq $obj) { return $null }
    $prop = $obj.PSObject.Properties[$name]
    if ($null -eq $prop) { return $null }
    return $prop.Value
}
function Find-Root([object]$payload) {
    $candidates = New-Object System.Collections.Generic.List[string]
    $cwd = Get-Prop $payload 'cwd'
    if ($cwd -is [string] -and -not [string]::IsNullOrWhiteSpace($cwd)) { $candidates.Add($cwd) }
    $wp = Get-Prop $payload 'workspacePaths'
    if ($wp -is [System.Collections.IEnumerable] -and -not ($wp -is [string])) {
        foreach ($item in $wp) { if ($item -is [string] -and -not [string]::IsNullOrWhiteSpace($item)) { $candidates.Add($item) } }
    }
    foreach ($raw in $candidates) {
        try { $dir = New-Object System.IO.DirectoryInfo ([System.IO.Path]::GetFullPath($raw)) } catch { continue }
        while ($null -ne $dir) {
            if ((Test-Path -LiteralPath (Join-Path $dir.FullName '.workflow-monitor\workflow.json') -PathType Leaf) -or
                (Test-Path -LiteralPath (Join-Path $dir.FullName '.codex\project-maintenance-workflow.json') -PathType Leaf)) {
                return $dir.FullName
            }
            $dir = $dir.Parent
        }
    }
    return $null
}
try {
    $rawInput = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($rawInput)) { Write-Output '{}'; exit 0 }
    $payload = $rawInput | ConvertFrom-Json
    $root = Find-Root $payload
    if ($null -eq $root) { Write-Output '{}'; exit 0 }
    $cache = Join-Path $root '.project_hooks\session-brief.md'
    if (Test-Path -LiteralPath $cache -PathType Leaf) {
        $text = [System.IO.File]::ReadAllText($cache, [System.Text.Encoding]::UTF8).Trim()
        if ($text) {
            $out = @{ injectSteps = @(@{ systemMessage = @{ systemMessage = $text } }) } | ConvertTo-Json -Depth 5 -Compress
            Write-Output $out
            exit 0
        }
    }
    foreach ($rel in @('workflow-monitor.exe', '..\..\workflow-monitor.exe')) {
        $exe = [System.IO.Path]::GetFullPath((Join-Path $root $rel))
        if (Test-Path -LiteralPath $exe -PathType Leaf) {
            $res = $rawInput | & $exe --project $root agent-hook 2>$null
            if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($res)) {
                Write-Output $res.Trim()
                exit 0
            }
        }
    }
    Write-Output '{}'
} catch {
    Write-Output '{}'
}
"""

_PRE_TOOL_GUARD_PS1_CMD = (
    "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File hooks\\pre-tool-guard.ps1"
)

PLUGIN_PRE_TOOL_GUARD_PS1 = r"""$ErrorActionPreference = 'Stop'
$ask = '{"decision":"ask"}'

function Get-Prop($obj, [string]$name) {
    if ($null -eq $obj) { return $null }
    $prop = $obj.PSObject.Properties[$name]
    if ($null -eq $prop) { return $null }
    return $prop.Value
}

function Find-WorkflowProjectRoot([object]$payload) {
    $candidates = New-Object System.Collections.Generic.List[string]
    $cwd = Get-Prop $payload 'cwd'
    if ($cwd -is [string] -and -not [string]::IsNullOrWhiteSpace($cwd)) {
        $candidates.Add($cwd)
    }
    $workspacePaths = Get-Prop $payload 'workspacePaths'
    if ($workspacePaths -is [System.Collections.IEnumerable] -and -not ($workspacePaths -is [string])) {
        foreach ($item in $workspacePaths) {
            if ($item -is [string] -and -not [string]::IsNullOrWhiteSpace($item)) {
                $candidates.Add($item)
            }
        }
    }
    foreach ($raw in $candidates) {
        try {
            $dir = New-Object System.IO.DirectoryInfo ([System.IO.Path]::GetFullPath($raw))
        } catch {
            continue
        }
        while ($null -ne $dir) {
            $primary = Join-Path $dir.FullName '.workflow-monitor\workflow.json'
            $legacy = Join-Path $dir.FullName '.codex\project-maintenance-workflow.json'
            if ((Test-Path -LiteralPath $primary -PathType Leaf) -or (Test-Path -LiteralPath $legacy -PathType Leaf)) {
                return $dir.FullName
            }
            $dir = $dir.Parent
        }
    }
    return $null
}

function Test-ProtectedRelative([string]$relative) {
    $norm = $relative.Replace('\', '/').Trim().ToLowerInvariant()
    $list = @($norm)
    if ($norm -match '^\.worktrees/[^/]+/(.+)$') {
        $list += $Matches[1]
    }
    foreach ($cand in $list) {
        if ($cand -eq 'maintenance/events.jsonl') { return $true }
        if ($cand.StartsWith('.git/workflow-monitor/')) { return $true }
        if ($cand.StartsWith('.project_hooks/') -and ($cand.Contains('.sqlite3') -or $cand.StartsWith('.project_hooks/active-task'))) {
            return $true
        }
    }
    return $false
}

try {
    $rawInput = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($rawInput)) {
        Write-Output $ask
        exit 0
    }
    $payload = $rawInput | ConvertFrom-Json
    if ($null -eq $payload) {
        Write-Output $ask
        exit 0
    }
    $projectRoot = Find-WorkflowProjectRoot $payload
    if ($null -eq $projectRoot) {
        Write-Output $ask
        exit 0
    }
    $toolCall = Get-Prop $payload 'toolCall'
    $name = [string](Get-Prop $toolCall 'name')
    $toolArgs = Get-Prop $toolCall 'args'
    if ($null -eq $toolArgs) {
        Write-Output $ask
        exit 0
    }

    if ($name -eq 'write_file' -or $name -eq 'edit_file') {
        $rawPath = Get-Prop $toolArgs 'Path'
        if (-not ($rawPath -is [string]) -or [string]::IsNullOrWhiteSpace($rawPath)) {
            $rawPath = Get-Prop $toolArgs 'path'
        }
        if (-not ($rawPath -is [string]) -or [string]::IsNullOrWhiteSpace($rawPath)) {
            Write-Output $ask
            exit 0
        }
        $cwd = Get-Prop $payload 'cwd'
        $baseDir = if ($cwd -is [string] -and -not [string]::IsNullOrWhiteSpace($cwd)) { $cwd } else { $projectRoot }
        $targetFull = if ([System.IO.Path]::IsPathRooted($rawPath)) {
            [System.IO.Path]::GetFullPath($rawPath)
        } else {
            [System.IO.Path]::GetFullPath([System.IO.Path]::Combine([string]$baseDir, $rawPath))
        }
        $rootFull = [System.IO.Path]::GetFullPath($projectRoot).Replace('\', '/').TrimEnd('/')
        $roots = @($rootFull)
        $parentDir = [System.IO.Path]::GetDirectoryName($projectRoot)
        if ($parentDir -and ([System.IO.Path]::GetFileName($parentDir) -ieq '.worktrees')) {
            $primaryDir = [System.IO.Path]::GetDirectoryName($parentDir)
            if ($primaryDir) {
                $roots += [System.IO.Path]::GetFullPath($primaryDir).Replace('\', '/').TrimEnd('/')
            }
        }
        $targetNorm = $targetFull.Replace('\', '/').TrimEnd('/')
        $rel = $null
        foreach ($candRoot in $roots) {
            $rootPrefix = $candRoot + '/'
            if ($targetNorm.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                $rel = $targetNorm.Substring($rootPrefix.Length)
                break
            } elseif ($targetNorm.Equals($candRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
                $rel = ''
                break
            }
        }
        if ($null -eq $rel) {
            Write-Output $ask
            exit 0
        }
        if (Test-ProtectedRelative $rel) {
            Write-Output '{"decision":"deny","reason":"\u7981\u6b62\u76f4\u63a5\u4fee\u6539\u7ef4\u62a4\u4e8b\u4ef6\u65e5\u5fd7\u3001\u6d3b\u52a8\u72b6\u6001\u6216 SQLite \u6570\u636e\u5e93\uff1b\u8bf7\u4f7f\u7528 workflow-monitor.exe \u751f\u547d\u5468\u671f\u547d\u4ee4\u3002"}'
            exit 0
        }
        Write-Output '{"decision":"allow"}'
        exit 0
    }

    if ($name -eq 'run_command') {
        $cmdLine = Get-Prop $toolArgs 'CommandLine'
        if ($null -eq $cmdLine) { $cmdLine = Get-Prop $toolArgs 'command' }
        $command = ([string]$cmdLine).Trim()
        if ([string]::IsNullOrWhiteSpace($command)) {
            Write-Output $ask
            exit 0
        }
        $wfRe = '^\s*(?:[''"]?(?:\.[\\/])?(?:[^\s''"]*[\\/])?workflow-monitor(?:\.exe)?[''"]?)\b'
        $targetRe = '(?:maintenance[\\/]events\.jsonl|\.project_hooks[\\/]active-task(?:\.json)?|\.project_hooks[\\/]maintenance\.sqlite3(?:-wal|-shm)?|\.git[\\/]workflow-monitor[\\/]registry\.sqlite3(?:-wal|-shm)?)'
        $opRe = '(?:\b(?:rm|rmdir|del|erase|remove-item|ri|clear-content|set-content|out-file|truncate)\b|(?<!\.)\bsqlite3(?:\.exe)?\b)'
        $redirRe = '(?:^|[\s''"])(?:\d?>>?)\s*[''"]?[^\s;&|]*?' + $targetRe
        $highRiskRe = '(?:\bgit\s+(?:push|merge)(?![\w-])\b|\bgh\s+pr\s+merge(?![\w-])\b|\btask\s+abandon(?![\w-])\b|\bdb\s+rebuild(?![\w-])\b)'
        $segments = $command -split '\s*(?:&&|\|\||[;\r\n|])\s*'
        foreach ($seg in $segments) {
            $trimmed = $seg.Trim()
            if (-not $trimmed) { continue }
            if ($trimmed -match $wfRe) { continue }
            if (($trimmed -match $redirRe) -or (($trimmed -match $targetRe) -and ($trimmed -match $opRe))) {
                Write-Output '{"decision":"deny","reason":"\u7981\u6b62\u901a\u8fc7\u7ec8\u7aef\u547d\u4ee4\u76f4\u63a5\u5220\u9664\u6d3b\u52a8\u72b6\u6001\u6216\u6539\u5199\u4e8b\u4ef6\u65e5\u5fd7/SQLite\uff1b\u8bf7\u4f7f\u7528 workflow-monitor.exe \u547d\u4ee4\u3002"}'
                exit 0
            }
        }
        if ($command -match $highRiskRe) {
            Write-Output '{"decision":"force_ask","reason":"\u8be5\u547d\u4ee4\u6d89\u53ca\u5916\u90e8\u4ea4\u4ed8\u6216\u9ad8\u98ce\u9669\u7ef4\u62a4\u64cd\u4f5c\uff0c\u6309 Workflow Monitor \u89c4\u8303\u5fc5\u987b\u83b7\u5f97\u7528\u6237\u660e\u786e\u786e\u8ba4\u3002"}'
            exit 0
        }
        Write-Output $ask
        exit 0
    }

    Write-Output $ask
    exit 0
} catch {
    Write-Output $ask
    exit 0
}
"""

PLUGIN_HOOKS_JSON = json.dumps(
    {
        "workflow-monitor-session": {
            "SessionStart": [
                {
                    "type": "command",
                    "command": _SESSION_START_HOOK_CMD,
                    "timeout": 30,
                }
            ],
        },
        "workflow-monitor-guard": {
            "PreToolUse": [
                {
                    "matcher": "write_file|edit_file",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _PRE_TOOL_GUARD_PS1_CMD,
                            "timeout": 10,
                        }
                    ],
                },
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _PRE_TOOL_GUARD_PS1_CMD,
                            "timeout": 10,
                        }
                    ],
                },
            ],
        },
    },
    ensure_ascii=False,
    indent=2,
) + "\n"

SKILL_LIFECYCLE = """---
name: workflow-lifecycle
description: >-
  Use when starting, reporting, verifying, or finishing tasks in a Workflow
  Monitor repository, or when opening the standalone desktop Dashboard.
---

# Workflow Monitor 任务生命周期

1. `SessionStart` 未注入上下文时先运行 `.\\workflow-monitor.exe context --view brief --format markdown`。
2. **只读咨询与审查**不运行 `start`/`end`。
3. **首次写入前**运行 `start --compact`（工作区加 `--project <路径>`）：
   - 稳定维护（`main`）：`start --track stable --scope "..." --compact`
   - 探索/实验：`start --track experiment --topic <slug> --scope "..." --compact`（不明轨道询问用户）
4. 单批小改动直接 `end --compact`（探索默认自动提交，关联篇章无改动默认 `reviewed-no-change`）；多批中途按需 `report --verify fast --compact`。
5. 异常中断用 `task recover`；受阻用 `end --result blocked --blocker ... --next ...`；报错排查用 `context --view verification`。`task abandon`、`git push` 或合并须用户确认。
6. 打开只读桌面看板：`Start-Process .\\workflow-monitor.exe`。
"""

SKILL_CATALOG = """---
name: research-catalog
description: >-
  Use when creating, moving, organizing, or reconciling research materials in
  resources/ or placing code and outputs in program/.
---

# 科研资料与目录归属

1. **目录索引**：本会话首次操作资料或目录结构变动时查 `.\\workflow-monitor.exe catalog folder index`；新增目录先用 `catalog folder add` 登记，归属不明询问用户。
2. **严格区分 `resources/` 与 `program/`**：
   - `resources/sparks/`：自由 Markdown 灵感，可选登记。
   - `resources/plans/`：Sparks 的可执行下一步或方案。
   - `resources/tutorials/`、`resources/translations/`：文献加工与学习材料。
   - `program/`：程序、实验代码、Notebook、依赖及运行输出放这里，**不要放入 `resources/`，也不要登记为资料**。
3. **移动与修复**：移动已登记资料保留原 `catalog ID` 并更新路径；路径失效先 `catalog reconcile` 检查内容哈希，唯一匹配加 `--apply` 修复。
"""

SKILL_WORKTREE = """---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status or research
  conflicts, or inspecting full history on demand.
---

# 多工作树并行与分歧处理

1. **汇总与续办**：`status --all` / `workflow list` 查看活跃工作区与冲突（查全部历史加 `--full`）；同一工作流续办用 `start --workflow <workflow_id> --scope "..." --compact`，暂停/恢复用 `task pause` / `task resume`。
2. **分歧确认**：用 `conflict list` 与 `conflict show <id>` 核对版本证据；判断取舍与正式合并须用户确认。
"""


def template_files() -> dict[str, str]:
    template_root = Path(__file__).resolve().parents[3]
    roadmap_source = template_root / "maintenance" / "PHYSICS_RESEARCH_ROADMAP.md"
    physics_roadmap = roadmap_source.read_text(encoding="utf-8")
    understanding_guide = (template_root / "maintenance" / "RESEARCH_UNDERSTANDING_GUIDE.md").read_text(encoding="utf-8")
    files = {
        ".githooks/pre-commit": HOOK_TEMPLATE,
        "maintenance/README.md": MAINTENANCE_README,
        "maintenance/CORE.md": MAINTENANCE_CORE,
        "maintenance/AUTOMATION.md": MAINTENANCE_AUTOMATION,
        "maintenance/RESEARCH.md": MAINTENANCE_RESEARCH,
        "maintenance/PHYSICS_RESEARCH_ROADMAP.md": physics_roadmap,
        "maintenance/RESEARCH_UNDERSTANDING_GUIDE.md": understanding_guide,
        "maintenance/OPERATIONS.md": MAINTENANCE_OPERATIONS,
        ".agents/plugins/workflow-monitor/plugin.json": PLUGIN_JSON,
        ".agents/plugins/workflow-monitor/hooks.json": PLUGIN_HOOKS_JSON,
        ".agents/plugins/workflow-monitor/hooks/session-start.ps1": PLUGIN_SESSION_START_PS1,
        ".agents/plugins/workflow-monitor/hooks/pre-tool-guard.ps1": PLUGIN_PRE_TOOL_GUARD_PS1,
        ".agents/plugins/workflow-monitor/skills/workflow-lifecycle/SKILL.md": SKILL_LIFECYCLE,
        ".agents/plugins/workflow-monitor/skills/research-catalog/SKILL.md": SKILL_CATALOG,
        ".agents/plugins/workflow-monitor/skills/multi-worktree-review/SKILL.md": SKILL_WORKTREE,
    }
    files.update({f"{item.relative_path}/.gitkeep": "\n" for item in RESOURCE_DIRECTORIES if item.required})
    files[f"{PROGRAM_DIRECTORY}/.gitkeep"] = "\n"
    return files


def extract_block(text: str, begin: str, end: str) -> str | None:
    start = text.find(begin)
    finish = text.find(end, start + len(begin)) if start >= 0 else -1
    if start < 0 or finish < 0:
        return None
    return text[start:finish + len(end)]


def replace_or_append_block(text: str, begin: str, end: str, block: str) -> str:
    old = extract_block(text, begin, end)
    if old is not None:
        return text.replace(old, block, 1)
    separator = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
    return text + separator + block + "\n"


def managed_hashes(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for relative, template in template_files().items():
        path = root / relative
        content = path.read_bytes() if path.is_file() else template.encode("utf-8")
        result[relative] = {
            "hash": sha256_bytes(content),
            "customized": content != template.encode("utf-8"),
        }
    for relative, begin, end, template in (
        ("AGENTS.md:block", AGENTS_BEGIN, AGENTS_END, AGENTS_BLOCK),
        (".gitignore:block", GITIGNORE_BEGIN, GITIGNORE_END, GITIGNORE_BLOCK),
        (".gitattributes:block", GITATTRIBUTES_BEGIN, GITATTRIBUTES_END, GITATTRIBUTES_BLOCK),
    ):
        path = root / relative.removesuffix(":block")
        block = extract_block(path.read_text(encoding="utf-8") if path.is_file() else "", begin, end)
        result[relative] = {
            "hash": text_hash(block or template),
            "customized": block is not None and block != template,
        }
    return result


def installation_record(root: Path, application_version: str) -> dict:
    return {
        "format": 1,
        "application_version": application_version,
        "build_identity": build_identity(),
        "template_version": TEMPLATE_VERSION,
        "managed_files": managed_hashes(root),
    }


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return git_client.run(root, list(args), check=False)


def require_git_repository(root: Path) -> None:
    if git(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        raise ProjectManagerError("目标目录必须已经是 Git 仓库")


def initialize_project(root: Path, application_version: str, *, unified=True) -> dict:
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    require_git_repository(root)
    if has_project_config(root):
        raise ProjectManagerError("项目已经初始化；请使用 .\\workflow-monitor.exe update")
    for relative, content in template_files().items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    ensure_resource_directories(root)
    agents = root / "AGENTS.md"
    agents_text = agents.read_text(encoding="utf-8") if agents.is_file() else "# Agent 操作规范\n"
    agents.write_text(
        replace_or_append_block(agents_text, AGENTS_BEGIN, AGENTS_END, AGENTS_BLOCK),
        encoding="utf-8",
        newline="\n",
    )
    ignore = root / ".gitignore"
    ignore_text = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    ignore.write_text(
        replace_or_append_block(ignore_text, GITIGNORE_BEGIN, GITIGNORE_END, GITIGNORE_BLOCK),
        encoding="utf-8",
        newline="\n",
    )
    attributes = root / ".gitattributes"
    attributes_text = attributes.read_text(encoding="utf-8") if attributes.is_file() else ""
    attributes.write_text(
        replace_or_append_block(
            attributes_text,
            GITATTRIBUTES_BEGIN,
            GITATTRIBUTES_END,
            GITATTRIBUTES_BLOCK,
        ),
        encoding="utf-8",
        newline="\n",
    )
    write_json(root / CONFIG_PATH, default_config())
    journal = root / "maintenance/events.jsonl"
    journal.touch(exist_ok=True)
    event = new_event(
        "workflow.initialized",
        branch=git(root, "branch", "--show-current").stdout.strip() or "main",
        task_id=None,
        payload={"application_version": application_version, "template_version": TEMPLATE_VERSION},
        timezone="Asia/Shanghai",
    )
    append_events(journal, root / ".project_hooks", [event])
    write_json(root / INSTALLATION_PATH, installation_record(root, application_version))
    connection = ensure_database(root / ".project_hooks/maintenance.sqlite3", journal)
    connection.close()
    hook = root / ".githooks/pre-commit"
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    configured = git(root, "config", "--local", "core.hooksPath", ".githooks")
    if configured.returncode != 0:
        raise ProjectManagerError(configured.stderr.strip() or "无法配置 Git hooksPath")
    if unified:
        from .multi_worktree import initialize_unified
        initialize_unified(root)
    return {"status": "initialized", "project": str(root), "application_version": application_version}


def preflight_update(root: Path) -> None:
    require_git_repository(root)
    from ..persistence.project_registry import registry_for, OCCUPIED
    registry = registry_for(root)
    active = [item for item in registry.tasks() if item["status"] in OCCUPIED] if registry else []
    if active:
        raise ProjectManagerError("项目工作树仍有未结束任务: " + ", ".join(item["task_id"] + " @ " + item["path"] for item in active))
    installation = resolve_installation_path(root)
    if not installation.is_file():
        raise ProjectManagerError("缺少安装清单；请先使用当前 EXE执行 .\\workflow-monitor.exe install 进行接管")
    branch = git(root, "branch", "--show-current").stdout.strip()
    if branch != "main":
        raise ProjectManagerError(f"升级只能在 main 执行，当前分支为 {branch or '未知'}")
    dirty = git(root, "status", "--porcelain", "--untracked-files=all").stdout.splitlines()
    if dirty:
        raise ProjectManagerError("升级前工作树必须干净")
    database = root / ".project_hooks/maintenance.sqlite3"
    active_task_id = latest_active_task_id(database)
    if active_task_id:
        raise ProjectManagerError(f"存在活动任务 {active_task_id}，请先结束任务")
    upstream = git(root, "show-ref", "--verify", "--quiet", "refs/remotes/origin/main")
    if upstream.returncode == 0:
        local = git(root, "rev-parse", "main").stdout.strip()
        remote = git(root, "rev-parse", "origin/main").stdout.strip()
        if local != remote:
            raise ProjectManagerError("本地 main 与已知 origin/main 不同步")


def _backup(paths: list[Path], root: Path) -> tuple[Path, dict[Path, bool]]:
    folder = Path(tempfile.mkdtemp(prefix="project-hooks-update-"))
    existed: dict[Path, bool] = {}
    for path in paths:
        relative = path.relative_to(root)
        existed[path] = path.exists()
        if path.is_file():
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    return folder, existed


def _restore(folder: Path, existed: dict[Path, bool], root: Path) -> None:
    for path, was_present in existed.items():
        saved = folder / path.relative_to(root)
        if saved.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, path)
        elif not was_present and path.exists():
            path.unlink()


def migrate_config(root: Path) -> None:
    path = resolve_config_path(root)
    current = json.loads(path.read_text(encoding="utf-8"))
    defaults = default_config()
    current["version"] = defaults["version"]
    current.setdefault("enabled", True)
    current.setdefault("timezone", defaults["timezone"])
    current.setdefault("state_dir", defaults["state_dir"])
    current.setdefault("backend", defaults["backend"])
    old_order = current.get("core_read_order")
    if old_order in (None, ["maintenance/README.md"]):
        current["core_read_order"] = defaults["core_read_order"]
    else:
        current["core_read_order"] = list(dict.fromkeys([
            "maintenance/CORE.md", *old_order,
        ]))
    if current.get("context_command") in (None, ".\\workflow-monitor.exe context --format markdown"):
        current["context_command"] = defaults["context_command"]
    current.setdefault("maintenance_store", defaults["maintenance_store"])
    current["maintenance_store"]["schema_version"] = SCHEMA_VERSION
    current.setdefault("branch_policy", defaults["branch_policy"])
    current.setdefault("git_auto_commit", defaults["git_auto_commit"])
    write_json(path, current)


def validate_project(root: Path) -> None:
    config = read_project_config(root)
    required = default_config()
    for key in required:
        if key not in config:
            raise ProjectManagerError(f"升级后配置缺少字段: {key}")
    for relative in (
        resolve_installation_relative(root),
        Path(".githooks/pre-commit"),
        Path("maintenance/README.md"),
        Path("maintenance/CORE.md"),
        Path("maintenance/RESEARCH.md"),
        Path("maintenance/PHYSICS_RESEARCH_ROADMAP.md"),
        Path("maintenance/RESEARCH_UNDERSTANDING_GUIDE.md"),
        Path("maintenance/OPERATIONS.md"),
        Path("maintenance/events.jsonl"),
        Path(".agents/plugins/workflow-monitor/plugin.json"),
        Path(".agents/plugins/workflow-monitor/hooks.json"),
    ):
        if not (root / relative).is_file():
            raise ProjectManagerError(f"升级后缺少文件: {relative.as_posix()}")
    for item in RESOURCE_DIRECTORIES:
        if item.required and not (root / item.relative_path).is_dir():
            raise ProjectManagerError(f"升级后缺少资源目录: {item.relative_path}")
    if not (root / PROGRAM_DIRECTORY).is_dir():
        raise ProjectManagerError(f"升级后缺少程序目录: {PROGRAM_DIRECTORY}")
    load_events(root / "maintenance/events.jsonl")
    configured = git(root, "config", "--local", "--get", "core.hooksPath").stdout.strip()
    from ..git.worktrees import repository_context
    shared_hooks = repository_context(root).shared_dir / "hooks"
    if configured not in {".githooks", shared_hooks.as_posix()}:
        raise ProjectManagerError("升级后 core.hooksPath 不是 .githooks")


def _preserving_append(journal: Path, event: dict) -> None:
    original = journal.read_bytes() if journal.exists() else b""
    events = load_events(journal)
    validate_projection([*events, event])
    addition = (b"" if not original or original.endswith(b"\n") else b"\n")
    addition += canonical_json(event).encode("utf-8") + b"\n"
    descriptor, name = tempfile.mkstemp(prefix="events-", suffix=".jsonl", dir=journal.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(original)
            handle.write(addition)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, journal)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def profile_authority_migration(events: list[dict], timezone: str) -> dict | None:
    profiles = [
        event for event in events
        if event["event_type"] == "project.profile_updated" and event["branch"] == "main"
    ]
    latest_profile = profiles[-1] if profiles else None
    if latest_profile and "main_goal_version" in latest_profile["payload"]:
        return None
    legacy_states = [
        event for event in events
        if event["event_type"] in {"project_state.updated", "legacy.project_state_imported"}
        and event["branch"] == "main" and event["payload"].get("main_goal_version")
    ]
    if not legacy_states:
        return None
    legacy = legacy_states[-1]
    profile = latest_profile["payload"] if latest_profile else {}
    return new_event(
        "project.profile_updated", branch="main", task_id=None,
        payload={
            "description": profile.get("description", ""),
            "big_goal": profile.get("big_goal", legacy["payload"].get("goal", "")),
            "main_goal_version": legacy["payload"]["main_goal_version"],
            "migration_source_event_id": legacy["event_id"],
        },
        timezone=timezone,
    )


def apply_project_update(
    root: Path, target_version: str, *, executable_path: Path | None = None,
    cache_build_id: str | None = None,
) -> dict:
    root = root.resolve()
    preflight_update(root)
    from .worktree_migration import plan_migration, migrate_project
    workspace_plan = plan_migration(root)
    if workspace_plan["blockers"]:
        raise ProjectManagerError("工作区迁移受阻: " + canonical_json(workspace_plan["blockers"]))
    staged_in_legacy = False
    if executable_path is not None:
        expected_executable = cached_executable(root, target_version, cache_build_id).resolve()
        executable_path = Path(executable_path).resolve()
        legacy_executable = cached_executable(root, target_version, cache_build_id, legacy=True).resolve()
        staged_in_legacy = executable_path == legacy_executable
        if executable_path not in {expected_executable, legacy_executable} or not executable_path.is_file():
            raise ProjectManagerError("迁移 EXE 不在目标版本的本地缓存位置")
        digest_file = executable_path.parent / ".exe-sha256"
        try:
            expected_digest = digest_file.read_text(encoding="ascii").strip()
        except OSError as exc:
            raise ProjectManagerError("迁移 EXE 缺少本地验签摘要") from exc
        if not expected_digest or sha256_bytes(executable_path.read_bytes()) != expected_digest:
            raise ProjectManagerError("迁移 EXE 与本地验签摘要不匹配")
        if cache_build_id and build_identity().get("build_id") != cache_build_id:
            raise ProjectManagerError("实际运行构建与目标缓存构建不一致")
    install_path = resolve_installation_path(root)
    config_path = resolve_config_path(root)
    installation = json.loads(install_path.read_text(encoding="utf-8"))
    old_version = installation.get("application_version", installation.get("core_version"))
    old_records = installation.get("managed_files", {})
    database = root / ".project_hooks/maintenance.sqlite3"
    paths = [config_path, install_path, root / "maintenance/events.jsonl",
             legacy_runtime_root(root) / "current.json",
             database, Path(str(database) + "-wal"), Path(str(database) + "-shm")]
    paths.extend(root / item for item in template_files())
    paths.extend((root / "AGENTS.md", root / ".gitignore", root / ".gitattributes"))
    backup, existed = _backup(paths, root)
    changed: list[str] = []
    conflicts: list[str] = []
    try:
        migrate_config(root)
        changed.append(resolve_config_relative(root).as_posix())
        candidates = root / ".project_hooks/update-conflicts" / target_version
        for relative, content in template_files().items():
            path = root / relative
            current = path.read_bytes() if path.is_file() else b""
            previous = old_records.get(relative, {})
            expected = previous.get("hash")
            new = content.encode("utf-8")
            if current == new or (not previous.get("customized") and
                                  (not current or sha256_bytes(current) == expected)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(new)
                changed.append(relative)
            else:
                candidate = candidates / relative
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.write_bytes(new)
                conflicts.append(relative)
        for relative, begin, end, block in (
            ("AGENTS.md", AGENTS_BEGIN, AGENTS_END, AGENTS_BLOCK),
            (".gitignore", GITIGNORE_BEGIN, GITIGNORE_END, GITIGNORE_BLOCK),
            (".gitattributes", GITATTRIBUTES_BEGIN, GITATTRIBUTES_END, GITATTRIBUTES_BLOCK),
        ):
            path = root / relative
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            current_block = extract_block(text, begin, end)
            key = relative + ":block"
            previous = old_records.get(key, {})
            expected = previous.get("hash")
            if current_block == block or (not previous.get("customized") and
                                          (current_block is None or text_hash(current_block) == expected)):
                path.write_text(replace_or_append_block(text, begin, end, block),
                                encoding="utf-8", newline="\n")
                changed.append(key)
            else:
                candidate = candidates / (relative + ".new")
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.write_text(block + "\n", encoding="utf-8")
                conflicts.append(key)
        installation = installation_record(root, target_version)
        for key in conflicts:
            installation["managed_files"][key]["customized"] = True
        write_json(install_path, installation)
        ensure_resource_directories(root)
        journal = root / "maintenance/events.jsonl"
        timezone = read_project_config(root).get("timezone", "Asia/Shanghai")
        existing_events = load_events(journal)
        profile_migration = profile_authority_migration(existing_events, timezone)
        if profile_migration:
            _preserving_append(journal, profile_migration)
            changed.append("maintenance/events.jsonl:project-profile-authority-v4")
            existing_events.append(profile_migration)
        event = new_event(
            "workflow.upgraded",
            branch="main",
            task_id=None,
            payload={
                "from_version": old_version,
                "to_version": target_version,
                "template_version": TEMPLATE_VERSION,
                "build_id": build_identity().get("build_id"),
                "conflicts": conflicts,
            },
            timezone=timezone,
        )
        _preserving_append(journal, event)
        database = root / ".project_hooks/maintenance.sqlite3"
        for database_file in (database, Path(str(database) + "-wal"), Path(str(database) + "-shm")):
            if database_file.exists():
                database_file.unlink()
        connection = ensure_database(database, journal)
        integrity = integrity_check(connection)
        connection.close()
        if integrity != "ok":
            raise ProjectManagerError(f"SQLite integrity_check: {integrity}")
        validate_project(root)
        if executable_path is not None and staged_in_legacy:
            write_pointer(target_version, root, executable_path, build_id=cache_build_id, legacy=True)
        try:
            from .diagnostics import cleanup_after_update
            diagnostic_cleanup = cleanup_after_update(
                root, from_version=str(old_version or "unknown"), to_version=target_version,
            )
        except Exception as exc:
            diagnostic_cleanup = {"status": "failed", "error_type": type(exc).__name__, "records": 0}
        result = {
            "status": "needs-attention" if conflicts else "updated",
            "project": str(root),
            "application_version": target_version,
            "changed": sorted(set(changed)),
            "conflicts": conflicts,
            "running_build_id": build_identity().get("build_id"),
            "template_version": TEMPLATE_VERSION,
            "verification": {"database": "ok", "project": "passed", "templates": "conflicts" if conflicts else "updated"},
            "diagnostic_cleanup": diagnostic_cleanup,
            "commit": "请检查变更后自行执行 git add、git commit 和 git push",
        }
    except Exception:
        _restore(backup, existed, root)
        shutil.rmtree(root / ".project_hooks/update-conflicts" / target_version, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(backup, ignore_errors=True)
    try:
        result["linked_worktree_migration"] = migrate_project(root)
        if executable_path is not None:
            shared = cached_executable(root, target_version, cache_build_id)
            if executable_path != shared:
                shared.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(executable_path, shared)
                shutil.copy2(executable_path.parent / ".exe-sha256", shared.parent / ".exe-sha256")
            write_pointer(target_version, root, shared, build_id=cache_build_id)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result["status"] = "needs-attention"
        result["linked_worktree_migration"] = {"status": "incomplete", "reason": str(exc),
                                              "next": "worktree migrate --apply"}
    return result
