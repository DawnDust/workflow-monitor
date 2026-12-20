"""Project scaffolding, managed-file migration, and auditable upgrades."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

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
from .resource_layout import PROGRAM_DIRECTORY
from ...core.events import canonical_json, new_event
from ..persistence.atomic_io import atomic_replace, safe_unlink
from ..persistence.store import (
    SCHEMA_VERSION,
    append_events,
    ensure_database,
    load_events,
    validate_projection,
)
from ..persistence.database import integrity_check, latest_active_task_id
from .runtime import write_pointer, cached_executable, legacy_runtime_root, replace_root_launcher


TEMPLATE_VERSION = 27
INSTALLATION_PATH = PRIMARY_INSTALLATION_PATH
CONFIG_PATH = PRIMARY_CONFIG_PATH
LEAN_RESOURCE_DIRECTORIES = (
    "resources/plans",
    "resources/notes",
    "resources/sparks",
)
DEFAULT_CATALOG_CONFIG = {
    "ignore_dir_globs": ["*_assets", "assets", "__pycache__"],
    "ignore_extensions": [".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico"],
}


def ensure_lean_resource_directories(root: Path) -> list[str]:
    """Create the minimal preset resource layout without removing existing folders."""
    created: list[str] = []
    for relative in LEAN_RESOURCE_DIRECTORIES:
        directory = root / relative
        if not directory.is_dir():
            directory.mkdir(parents=True, exist_ok=True)
            created.append(relative)
        placeholder = directory / ".gitkeep"
        if not placeholder.exists():
            placeholder.write_text("\n", encoding="utf-8")
            created.append(f"{relative}/.gitkeep")
    return created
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

- 写用主目录 `.\\workflow-monitor.exe`（在 `.worktrees/<name>` 内自动识别，也可显式 `--project <路径>`）；本文件即日常契约，已注入上下文不重跑 `context --view brief`。
- 只读不 `start`/`end`；写前 `start --compact`（`main` 用 `stable`，并行探索 `experiment --topic <slug>`，不明询问用户）。
- 单批直用 `end --compact`（`pre-commit` 不再要求先 `report`，探索自动提交）；多批按需 `report --verify fast --compact`，受阻 `end --result blocked --blocker ... --next ...`。
- 资料放 `resources/`（预设 `plans/`、`notes/`、`sparks/`），`*_assets` 与图片扩展名自动忽略；程序放 `program/`，不登记为资料。首改资料查 `catalog folder index`，移动保 `catalog ID`，失效 `catalog reconcile` / `catalog acknowledge-missing <id>`。
- 禁改账本/SQLite/sidecar；崩溃 `task recover`。仅 `validated` 可 PR；push/合并/`task abandon`/`db rebuild`/升级须确认。

## 多工作树并行

- 并行探索在 `.worktrees/`，每区一任务；续办 `start --workflow <ID>`，恢复 `task resume`，收尾 `workflow close <ID> [--cleanup] [--confirmed] [--force]`（历史加 `--full`）。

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

动态事实只写入 `maintenance/events.jsonl`，SQLite、Context 与 Dashboard 均为可重建投影。

- [CORE.md](CORE.md)：新会话、上下文丢失或规范变更时读取的生命周期、轨道、安全与测试契约。
- [AUTOMATION.md](AUTOMATION.md)：单批/多批生命周期与验证配置。
- [RESEARCH.md](RESEARCH.md)：并行探索、Catalog 精简预设与忽略规则。
- [OPERATIONS.md](OPERATIONS.md)：安装、升级、恢复、诊断、交付与发布。

`maintenance/events.jsonl` 只追加且不得改写历史行；`.project_hooks/maintenance.sqlite3` 和测试回执均为本地生成物。
"""

MAINTENANCE_CORE = """# Workflow Monitor 核心契约

日常契约以根目录 `AGENTS.md` 为唯一权威；本文件仅作人类速查与异常核对索引。

- **生命周期与验证**：详见 [AUTOMATION.md](AUTOMATION.md)（单批 `start --compact → end --compact`，`pre-commit` 不再要求先 `report`；`workflow.json` 可配置 `verification_commands` 与 `verification_inputs`）。
- **探索与资料**：详见 [RESEARCH.md](RESEARCH.md)（`resources/` 预设 `plans/`、`notes/`、`sparks/` 与 `program/` 分离、`*_assets`/图片自动忽略、分层 `check`、`catalog acknowledge-missing`）。
- **安装、恢复与交付**：详见 [OPERATIONS.md](OPERATIONS.md)（`task recover`、统一 `workflow close`、本地 EXE 升级与用户确认门禁）。
- **不可变约束**：禁止改写 `maintenance/events.jsonl`、SQLite 或活动 sidecar；push、PR、合并、重建、升级与 `task abandon` 须用户明确确认。
"""

MAINTENANCE_RESEARCH = """# 探索与资料规范

科研资料放在 `resources/` 的精简预设目录（`plans/`、`notes/`、`sparks/`）或已登记自定义文件夹。新建程序、实验代码、Notebook、依赖和运行输出统一放在仓库根目录 `program/`；不登记为资料，也不纳入资料页、catalog 或资料完整性检查，程序仍由 Git 跟踪。灵感和未成形问题放入 `sparks/`，行动方案放入 `plans/`，笔记与学习材料放入 `notes/`。

Catalog 采用文档级索引，默认自动忽略 `*_assets`、`assets`、`__pycache__` 及常见图片扩展名（可在 `.workflow-monitor/workflow.json` 的 `catalog.ignore_dir_globs` 与 `catalog.ignore_extensions` 自定义，设为空列表可关闭默认规则）。移动已登记资料时保留 catalog ID 并更新路径；操作前刷新 `catalog folder index`，分类不明确时先询问用户。`sparks/` 可自由保存 Markdown，登记到 `catalog` 是可选的；其他资料通过 `catalog` 登记。Markdown 公式使用 Markdown/LaTeX 语法。

`check` 实行分层检查：历史既有缺失与未索引文档仅作非阻塞警告，硬错误仅限配置/账本/数据库损坏或资源越界。对于已知缺失的登记项，可使用 `catalog acknowledge-missing <id> [--reason ...] [--clear]` 确认（不再产生缺失告警）。

只有证据完整且状态为 `validated` 的探索可准备 Squash PR；合并等待用户明确确认。探索结束或合入后，统一使用 `workflow close <id> [--cleanup] [--confirmed] [--force]` 归档并按需清理工作树。
"""

MAINTENANCE_OPERATIONS = """# 安装、恢复与交付

- 新 clone：在主目录放置唯一 EXE，运行 `.\\workflow-monitor.exe install`。
- 升级：在无活动任务、干净且同步的 main 上运行 `.\\workflow-monitor.exe update --from-exe <路径>`。首次写入 Schema v6 后不可降级到仅支持 v1-v5 的版本。
- 恢复与收尾：异常中断运行 `task recover`；明确放弃运行 `task abandon --reason <原因>`；归档或清理探索工作树统一使用 `workflow close <id> [--cleanup] [--confirmed] [--force]`。
- 诊断：使用 `diagnostics status/export`；诊断不自动上传。
- 验证：按需在 `.workflow-monitor/workflow.json` 中配置 `verification_commands`（及可选 `verification_inputs` 变更指纹范围）；为空时干净跳过。多批改动可用 `report --verify fast --compact`，持久化与完整性检查可运行 `db verify`。
- 交付：Dashboard 只读。提交、推送、PR、合并、正式 EXE 构建和发布分别等待用户确认。

## 本地测试 EXE 交付

- 收到测试 EXE 时分别核对源码同步、实际运行构建和项目模板升级。源码仓库先比较构建指纹；一致则报告已一致，无需源码修改，不一致须有对应提交或补丁。科研项目使用 `update --from-exe <路径> --check` 预览，再在授权范围内实际升级；文件替换不等于模板升级。存在定制冲突时报告需要处理，不能笼统宣称更新完成。测试构建提供 `build-notes`，构建成功不代表功能测试通过。

- 测试版说明包含待测变化、步骤与预期、已知限制、升级注意事项和源码依据；`build-notes --format markdown|json` 在项目外也可读取。正式更新日志记录功能变化，不重复记录每次构建。
- 实际升级保留 main、无活动任务、干净且同步工作树的前置检查；先处理阻塞，不强制覆盖定制文件。
"""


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
        "catalog": {
            "ignore_dir_globs": list(DEFAULT_CATALOG_CONFIG["ignore_dir_globs"]),
            "ignore_extensions": list(DEFAULT_CATALOG_CONFIG["ignore_extensions"]),
        },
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
            "exploration_types": ["experiment"],
            "archive_prefix": "archive",
            "success_integration": "squash_pr",
            "require_user_merge_confirmation": True,
        },
        "git_auto_commit": {"enabled": True, "eligible_task_sizes": ["large"]},
    }


MAINTENANCE_AUTOMATION = """# 自动填报与验证

日常采用单次闭环 `start --compact → end --compact`（`pre-commit` 不再要求先执行 `report`）；长任务中途按需 `report --verify fast --compact`。三个入口均支持 `--input-json <文件或 ->`（`-` 从标准输入读取 JSON）。在 `.worktrees/<name>` 目录内运行命令时自动识别当前工作树（显式 `--project <路径>` 仍可覆盖）。

`start` 必填 `--scope`（`--kind` 默认 `code`，`--acceptance` 可选），按需传 `--track`（仅 `stable` 或 `experiment`）与 `--topic`。

`end` 省略 `--result`/`--note`/`--attempt-state` 时默认 `completed` 与 `validated`（`hypothesis`/`evidence`/`conclusion` 均可选）。探索任务默认在干净归属路径上随 `pre-commit` 自动提交（`--git-commit never` 可禁用）。

验证通过 `.workflow-monitor/workflow.json` 的 `verification_commands` 与可选 `verification_inputs` 配置；`verification_commands` 为空时干净跳过。`--check-only` 只读检查门禁；失败时在 stderr 输出单行 JSON 回执及日志路径；恢复用 `task recover`。查询 `status --all`、`workflow list/show`、`version --compact` 默认输出精简视图，查全量历史加 `--full`。
"""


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
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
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
    if ($null -eq $wp) { $wp = Get-Prop $payload 'workspace_paths' }
    if ($wp -is [string] -and -not [string]::IsNullOrWhiteSpace($wp)) {
        $candidates.Add($wp)
    } elseif ($wp -is [System.Collections.IEnumerable]) {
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
function Resolve-GitDir([string]$root) {
    $dotGit = Join-Path $root '.git'
    if (Test-Path -LiteralPath $dotGit -PathType Container) {
        return $dotGit
    }
    if (Test-Path -LiteralPath $dotGit -PathType Leaf) {
        $reader = $null
        try {
            $reader = New-Object System.IO.StreamReader ($dotGit, [System.Text.Encoding]::UTF8)
            $firstLine = $reader.ReadLine()
            if ($firstLine -match '^\s*gitdir:\s*(.+?)\s*$') {
                $raw = $Matches[1].Trim()
                if ([System.IO.Path]::IsPathRooted($raw)) {
                    return [System.IO.Path]::GetFullPath($raw)
                }
                return [System.IO.Path]::GetFullPath((Join-Path $root $raw))
            }
        } catch {
            return $null
        } finally {
            if ($null -ne $reader) { $reader.Dispose() }
        }
    }
    return $null
}
function Test-CacheFresh([string]$root, [string]$cachePath) {
    if (-not (Test-Path -LiteralPath $cachePath -PathType Leaf)) { return $false }
    try {
        $cacheTime = [System.IO.File]::GetLastWriteTimeUtc($cachePath)
    } catch {
        return $false
    }
    $sources = New-Object System.Collections.Generic.List[string]
    $sources.Add((Join-Path $root '.project_hooks\active-task.json'))
    $sources.Add((Join-Path $root 'maintenance\events.jsonl'))
    $gitDir = Resolve-GitDir $root
    if ($gitDir) {
        $sources.Add((Join-Path $gitDir 'HEAD'))
    }
    foreach ($src in $sources) {
        if (Test-Path -LiteralPath $src -PathType Leaf) {
            try {
                if ([System.IO.File]::GetLastWriteTimeUtc($src) -gt $cacheTime) {
                    return $false
                }
            } catch {
                return $false
            }
        }
    }
    return $true
}
function Write-BriefJson([string]$text) {
    $out = @{ injectSteps = @(@{ systemMessage = @{ systemMessage = $text } }) } | ConvertTo-Json -Depth 5 -Compress
    Write-Output $out
}
try {
    $rawInput = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($rawInput)) { Write-Output '{}'; exit 0 }
    $payload = $rawInput | ConvertFrom-Json
    $root = Find-Root $payload
    if ($null -eq $root) { Write-Output '{}'; exit 0 }
    $cache = Join-Path $root '.project_hooks\session-brief.md'
    $cacheText = $null
    if (Test-Path -LiteralPath $cache -PathType Leaf) {
        try {
            $loaded = [System.IO.File]::ReadAllText($cache, [System.Text.Encoding]::UTF8).Trim()
            if ($loaded) { $cacheText = $loaded }
        } catch {}
    }
    if ($cacheText -and (Test-CacheFresh $root $cache)) {
        Write-BriefJson $cacheText
        exit 0
    }
    foreach ($rel in @('workflow-monitor.exe', '..\..\workflow-monitor.exe')) {
        $exe = [System.IO.Path]::GetFullPath((Join-Path $root $rel))
        if (Test-Path -LiteralPath $exe -PathType Leaf) {
            $prevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                $res = $rawInput | & $exe --project $root agent-hook 2>$null
                if ($LASTEXITCODE -eq 0 -and $null -ne $res) {
                    $resText = if ($res -is [array]) { ($res -join "`n").Trim() } else { ([string]$res).Trim() }
                    if ($resText) {
                        Write-Output $resText
                        exit 0
                    }
                }
            } catch {
            } finally {
                $ErrorActionPreference = $prevEap
            }
        }
    }
    if ($cacheText) {
        Write-BriefJson $cacheText
        exit 0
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
    if ($null -eq $workspacePaths) { $workspacePaths = Get-Prop $payload 'workspace_paths' }
    if ($workspacePaths -is [string] -and -not [string]::IsNullOrWhiteSpace($workspacePaths)) {
        $candidates.Add($workspacePaths)
    } elseif ($workspacePaths -is [System.Collections.IEnumerable]) {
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
    if ($null -eq $toolCall) { $toolCall = Get-Prop $payload 'tool_call' }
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
        $wfRe = '^\s*(?:[''"]?(?:\.[\\/])?(?:[^\s''"]*[\\/])?workflow-monitor(?:\.exe)?[''"]?)(?=$|\s)'
        $wmRiskSubRe = '^\s*(?:[''"]?(?:\.[\\/])?(?:[^\s''"]*[\\/])?workflow-monitor(?:\.exe)?[''"]?)(?:\s+--project(?:=|\s+)(?:''[^'']*''|"[^"]*"|\S+))?\s+(?:update|install|uninstall)(?=$|\s)'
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
        if (($command -match $wfRe) -and ($command -notmatch '(?:&&|\|\||[;&|\r\n`<>]|\$\()') -and ($command -notmatch $opRe) -and ($command -notmatch $targetRe) -and ($command -notmatch $wmRiskSubRe)) {
            Write-Output '{"decision":"allow"}'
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

# Workflow Monitor 命令速查

- 上下文（仅在 `SessionStart` 未注入时）：`.\\workflow-monitor.exe context --view brief --format markdown`
- 写前启动（在 `.worktrees/<name>` 内自动识别，也可显式 `--project <路径>`）：
  - `main`：`start --track stable --scope "..." --compact`
  - 探索：`start --track experiment --topic <slug> --scope "..." --compact`
- 进展与收尾：单批直用 `end --compact`（`pre-commit` 不再要求先 `report`）；多批按需 `report --verify fast --compact`；受阻 `end --result blocked --blocker "..." --next "..."`。
- 验证配置：在 `workflow.json` 配置 `verification_commands` 与可选 `verification_inputs`（为空时干净跳过）。
- 排障与看板：`context --view verification`、`task recover`、`Start-Process .\\workflow-monitor.exe`（4 页：`Overview`、`Workspaces`、`Resources`、`Settings`）。
"""

SKILL_CATALOG = """---
name: research-catalog
description: >-
  Use when creating, moving, organizing, or reconciling research materials in
  resources/ or placing code and outputs in program/.
---

# 科研资料命令速查

- 查目录用途：`.\\workflow-monitor.exe catalog folder index`；新增目录先 `catalog folder add --path ... --name ... --purpose ...`。
- 归属与忽略：`resources/{plans,notes,sparks}/` 放资料（`sparks/` 可选登记）；代码与运行输出放 `program/`，不登记。默认自动忽略 `*_assets` 与常见图片扩展名（可在 `workflow.json` 的 `catalog.ignore_dir_globs` / `catalog.ignore_extensions` 配置）。
- 移动/修复：移动保留原 `catalog ID` 并 `catalog update <id> --path ...`；失效先 `catalog reconcile`（唯一哈希匹配再加 `--apply`）；已知缺失使用 `catalog acknowledge-missing <id> [--reason ...] [--clear]`。
- 分层检查：`check` 将历史既有缺失与未索引文档视为非阻塞警告，仅硬错误阻断提交。
"""

SKILL_WORKTREE = """---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status, closing
  completed workflows, or inspecting full history on demand.
---

# 多工作树命令速查

- 并行状态：`status --all` / `workflow list` / `workflow show <id>`（全量历史加 `--full`）；在 `.worktrees/<name>` 内自动识别当前工作树。
- 续办与挂起：`start --workflow <id> --scope "..." --compact`、`task pause` / `task resume`。
- 统一收尾：`workflow close <id> [--cleanup] [--confirmed] [--force]`（先预览清理，确认后加 `--confirmed`）。外部未纳管工作树也会在 `Workspaces` 与 `workflow list` 中显示。
"""


def template_files() -> dict[str, str]:
    files = {
        ".githooks/pre-commit": HOOK_TEMPLATE,
        "maintenance/README.md": MAINTENANCE_README,
        "maintenance/CORE.md": MAINTENANCE_CORE,
        "maintenance/AUTOMATION.md": MAINTENANCE_AUTOMATION,
        "maintenance/RESEARCH.md": MAINTENANCE_RESEARCH,
        "maintenance/OPERATIONS.md": MAINTENANCE_OPERATIONS,
        ".agents/plugins/workflow-monitor/plugin.json": PLUGIN_JSON,
        ".agents/plugins/workflow-monitor/hooks.json": PLUGIN_HOOKS_JSON,
        ".agents/plugins/workflow-monitor/hooks/session-start.ps1": PLUGIN_SESSION_START_PS1,
        ".agents/plugins/workflow-monitor/hooks/pre-tool-guard.ps1": PLUGIN_PRE_TOOL_GUARD_PS1,
        ".agents/plugins/workflow-monitor/skills/workflow-lifecycle/SKILL.md": SKILL_LIFECYCLE,
        ".agents/plugins/workflow-monitor/skills/research-catalog/SKILL.md": SKILL_CATALOG,
        ".agents/plugins/workflow-monitor/skills/multi-worktree-review/SKILL.md": SKILL_WORKTREE,
    }
    files.update({f"{relative}/.gitkeep": "\n" for relative in LEAN_RESOURCE_DIRECTORIES})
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
    ensure_lean_resource_directories(root)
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
    current.setdefault("catalog", defaults["catalog"])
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
        Path("maintenance/OPERATIONS.md"),
        Path("maintenance/events.jsonl"),
        Path(".agents/plugins/workflow-monitor/plugin.json"),
        Path(".agents/plugins/workflow-monitor/hooks.json"),
    ):
        if not (root / relative).is_file():
            raise ProjectManagerError(f"升级后缺少文件: {relative.as_posix()}")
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
        atomic_replace(name, journal)
    finally:
        safe_unlink(name, ignore_errors=True)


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
        ensure_lean_resource_directories(root)
        journal = root / "maintenance/events.jsonl"
        timezone = read_project_config(root).get("timezone", "Asia/Shanghai")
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
            replacement = replace_root_launcher(root, shared.read_bytes())
            result["executable_replacement"] = replacement["status"]
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result["status"] = "needs-attention"
        result["linked_worktree_migration"] = {"status": "incomplete", "reason": str(exc),
                                              "next": "worktree migrate --apply"}
    return result
