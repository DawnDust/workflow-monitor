$ErrorActionPreference = 'Stop'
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
