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
