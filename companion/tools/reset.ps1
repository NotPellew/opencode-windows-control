# Resets the voice companion. It does exactly four things and nothing else:
#   1. stops companion processes (uv / python / owc-voice.exe whose command line has the
#      token "owc-voice") together with their child process trees,
#   2. deletes %LOCALAPPDATA%\opencode-windows-control\state.json,
#   3. deletes the folder %LOCALAPPDATA%\owc-voice\notes (the companion's scratch notes),
#   4. resets the demo fixtures to their seed state (fixtures\reset.py; chats, games, log).
# -DryRun lists what would be done without doing it.
param([switch]$DryRun)

$ErrorActionPreference = 'Stop'
function Say($past, $would) { if ($DryRun) { Write-Output "Would $would" } else { Write-Output $past } }

$local = $env:LOCALAPPDATA
if ([string]::IsNullOrWhiteSpace($local) -or -not (Test-Path -LiteralPath $local -PathType Container)) {
    Write-Output 'LOCALAPPDATA is not set to an existing folder; nothing was changed.'
    exit 1
}

# --- 1. companion processes ----------------------------------------------------------------
$all = @(Get-CimInstance Win32_Process)
$byParent = @{}
foreach ($p in $all) {
    if (-not $byParent.ContainsKey([int]$p.ParentProcessId)) { $byParent[[int]$p.ParentProcessId] = @() }
    $byParent[[int]$p.ParentProcessId] += $p
}

# Never touch this script, the shell around it, or anything above them.
$protected = @{}
$cursor = [int]$PID
while ($cursor -gt 0 -and -not $protected.ContainsKey($cursor)) {
    $protected[$cursor] = $true
    $parent = $all | Where-Object { [int]$_.ProcessId -eq $cursor } | Select-Object -First 1
    if ($null -eq $parent) { break }
    $cursor = [int]$parent.ParentProcessId
}

$launchers = '^(uv|python|pythonw|owc-voice)\.exe$'
$token = '(?i)(^|[\s"''\\/])owc-voice(\.exe)?($|[\s"''])'
$roots = @($all | Where-Object {
    $_.Name -match $launchers -and $_.CommandLine -and $_.CommandLine -match $token -and -not $protected.ContainsKey([int]$_.ProcessId)
})

function Get-Descendants($processId) {
    foreach ($child in @($byParent[[int]$processId])) {
        if ($null -eq $child) { continue }
        Get-Descendants $child.ProcessId
        $child
    }
}

$victims = @{}
foreach ($root in $roots) {
    foreach ($d in @(Get-Descendants $root.ProcessId)) { $victims[[int]$d.ProcessId] = $d }  # children before parents
    $victims[[int]$root.ProcessId] = $root
}
foreach ($id in @($victims.Keys)) { if ($protected.ContainsKey($id)) { $victims.Remove($id) } }

if ($victims.Count -eq 0) {
    Write-Output 'No companion process was running.'
} else {
    foreach ($v in $victims.Values) {
        if (-not $DryRun) { Stop-Process -Id $v.ProcessId -Force -ErrorAction SilentlyContinue }
        Say ("Stopped process {0} (PID {1})" -f $v.Name, $v.ProcessId) ("stop process {0} (PID {1})" -f $v.Name, $v.ProcessId)
    }
}

# --- 2. the run-state file -----------------------------------------------------------------
$state = Join-Path $local 'opencode-windows-control\state.json'
if (Test-Path -LiteralPath $state -PathType Leaf) {
    if (-not $DryRun) { Remove-Item -LiteralPath $state -Force }
    Say "Deleted $state" "delete $state"
} else {
    Write-Output "No run-state file at $state."
}

# --- 3. the scratch notes folder (only this one) -------------------------------------------
$notes = Join-Path $local 'owc-voice\notes'
if (Test-Path -LiteralPath $notes -PathType Container) {
    $item = Get-Item -LiteralPath $notes -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Output "Skipped ${notes}: it is a link, not a plain folder."
    } else {
        if (-not $DryRun) { Remove-Item -LiteralPath $notes -Recurse -Force }
        Say "Deleted folder $notes" "delete folder $notes"
    }
} else {
    Write-Output "No notes folder at $notes."
}

# --- 4. the demo fixtures (their own reset; it never touches anything outside fixtures\state) ---
$fixtures = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'fixtures\reset.py'
if (Test-Path -LiteralPath $fixtures -PathType Leaf) {
    if ($DryRun) {
        Write-Output "Would reset the demo fixtures ($fixtures)"
    } else {
        & uv run --no-project python $fixtures
        if ($LASTEXITCODE -ne 0) { Write-Output "Resetting the demo fixtures failed (exit $LASTEXITCODE)." }
    }
} else {
    Write-Output "No demo fixtures at $fixtures."
}
exit 0
