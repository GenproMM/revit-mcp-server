# RevitMCP: per-user logon preparation for the 2.0 fleet rollout (Group Policy).
#
# Runs as the logged-on user from a GPO logon script:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File <path>\gpo-prep.ps1
#
# Only on a machine where RevitMCP is installed, and only while Revit is closed:
#   1. Every Revit 2024+ attachment on IronPython 2.7 -> pyrevit attach <clone> 342 <year>.
#      The engine is read from the number in brackets: pyRevit prints it as
#      "IPY2712PR (2712)" or as "DEFAULT (2712)". Under 2.7 the extension loads but
#      never reads the shared secret, so every model change is refused with 401.
#      Older Revit (2020-2023) is left alone: RevitMCP does not run there and other
#      plugins may need 2.7. An attachment "for all users" (AllUsers) needs an
#      administrator: as a user the script only logs the exact command.
#   2. [routes] without host -> add host = "127.0.0.1" (and port = 48884 when absent),
#      after a timestamped backup. An existing host is never changed; a missing
#      [routes] section is only logged.
#   3. Runs <ShareRoot>\install\update.cmd, but only when OUR extension is registered
#      from that same share. A pilot user is never switched to the main payload.
#
# -EngineOnly is the administrator mode (the computer startup part of the same GPO,
# or by hand as admin): only step 1, AllUsers attachments included, log in
# %ProgramData%\RevitMCP\gpo-prep.log. It runs on every machine of the OU, so it
# acts only when some local profile has RevitMCP installed; as SYSTEM it finds only
# an all-users pyRevit (Program Files), so per-user installs are left to the logon part.
#
# At the end of every run that wrote a log, the log (and, for a user, RevitMCP's
# update.log) is copied over <ShareRoot>\gpo\01_Journals\<COMPUTER>_<user>.log
# (<COMPUTER>_SYSTEM.log for -EngineOnly). -JournalDir '' turns that off.
#
# Otherwise everything is logged to %LOCALAPPDATA%\RevitMCP\gpo-prep.log. The script
# never throws: a failed step is logged and the next one still runs. -DryRun logs
# the decisions without changing anything. ASCII only: Windows PowerShell 5.1 reads
# a BOM-less script as ANSI.

param(
    [string]$ShareRoot = '\\srv-dfs\BIM\06_RevitMCP',
    [string]$PyRevit = '',
    [switch]$DryRun,
    [switch]$SkipUpdate,
    [switch]$EngineOnly,
    [string]$ProfilesRoot = '',
    [string]$JournalDir = ''
)

$MinRevitYear = 2024
$dest = if ($EngineOnly) { Join-Path $env:ProgramData 'RevitMCP' } else { Join-Path $env:LOCALAPPDATA 'RevitMCP' }
$logFile = Join-Path $dest 'gpo-prep.log'

function Write-Log([string]$message) {
    try {
        if (-not (Test-Path -LiteralPath $dest)) { return }
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        # UTF-8 without a BOM, so "type" in cmd shows a clean first line.
        [IO.File]::AppendAllText($logFile, '[' + $stamp + '] ' + $message + "`r`n", (New-Object Text.UTF8Encoding($false)))
    } catch {}
}

function Test-Admin {
    try {
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}

function Get-OurPaths([string]$ini) {
    $line = (Select-String -LiteralPath $ini -Pattern '^\s{0,}userextensions\s{0,}=' -Encoding UTF8 |
        Select-Object -First 1).Line
    if (-not $line) { return @() }
    $json = $line -replace '^\s{0,}userextensions\s{0,}=\s{0,}', ''
    $paths = foreach ($x in ($json | ConvertFrom-Json)) { [string]$x }
    return @($paths | Where-Object { $_ -match '\\06_RevitMCP' })
}

function Get-Attachments([string]$exe) {
    # One object per "pyrevit env" attachment line; unparsable lines are logged and skipped.
    foreach ($line in @(@(& $exe env) -match 'Engine:')) {
        $engine = [regex]::Match($line, 'Engine:\s{0,}(\S+)\s{0,}\((\d+)\)')
        $year = [regex]::Match($line, 'Product:\s{0,}"[^"]{0,}?(20\d\d)')
        if (-not $engine.Success -or -not $year.Success) { Write-Log ('engine: cannot read line: ' + $line.Trim()); continue }
        New-Object PSObject -Property @{
            Clone    = ($line -split '\|')[0].Trim()
            Year     = [int]$year.Groups[1].Value
            Name     = $engine.Groups[1].Value
            Number   = $engine.Groups[2].Value
            AllUsers = [bool]($line -match '\|\s{0,}AllUsers\s{0,}$')
        }
    }
}

function Repair-Engine([string]$exe) {
    $attachments = @(Get-Attachments $exe)
    if ($attachments.Count -eq 0) { Write-Log 'engine: pyrevit env reported no attachments; nothing changed'; return }
    $isAdmin = Test-Admin
    $changed = $false
    foreach ($a in $attachments) {
        $label = 'Revit ' + $a.Year + ' (' + $a.Name + ' ' + $a.Number + $(if ($a.AllUsers) { ', AllUsers' } else { '' }) + ')'
        if ($a.Year -lt $MinRevitYear) { Write-Log ('engine: ' + $label + ' left as is; RevitMCP needs Revit ' + $MinRevitYear + '+'); continue }
        if (-not $a.Number.StartsWith('27')) { Write-Log ('engine: ' + $label + ' ok'); continue }
        $arguments = @('attach', $a.Clone, '342', [string]$a.Year)
        if ($a.AllUsers) { $arguments += '--allusers' }
        $command = 'pyrevit ' + ($arguments -join ' ')
        if ($a.AllUsers -and -not $isAdmin) {
            Write-Log ('engine: ' + $label + ' is IronPython 2.7 for all users; needs an administrator: ' + $command +
                ' (the startup part of the policy does it at the next computer restart)')
            continue
        }
        if ($DryRun) { Write-Log ('engine: ' + $label + ' DRY RUN would run ' + $command); continue }
        & $exe @arguments | Out-Null
        Write-Log ('engine: ' + $label + ' -> ' + $command + ', exit ' + $LASTEXITCODE)
        $changed = $true
    }
    if ($changed) {
        $left = @(Get-Attachments $exe | Where-Object { $_.Year -ge $MinRevitYear -and $_.Number.StartsWith('27') })
        if ($left.Count) { Write-Log ('engine: STILL IronPython 2.7 for Revit ' + (($left | ForEach-Object { $_.Year }) -join ', ') + '; needs the maintainer') }
        else { Write-Log ('engine: Revit ' + $MinRevitYear + '+ now on IPY342') }
    }
}

function Repair-RoutesHost([string]$ini) {
    $bytes = [IO.File]::ReadAllBytes($ini)
    $bom = $bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF
    $text = (New-Object Text.UTF8Encoding($false)).GetString($bytes)
    if ($bom) { $text = $text.Substring(1) }
    $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $m = [regex]::Match($text, '(?ms)^\[routes\][ \t]{0,}\r?\n(.{0,}?)(?=^\[|\z)')
    if (-not $m.Success) { Write-Log 'routes: no [routes] section; not created (Routes is off on this machine)'; return }
    $body = $m.Groups[1].Value
    if ($body -match '(?im)^[ \t]{0,}host[ \t]{0,}=') { Write-Log 'routes: host already set; kept'; return }
    $add = 'host = "127.0.0.1"' + $nl
    if ($body -notmatch '(?im)^[ \t]{0,}port[ \t]{0,}=') { $add += 'port = 48884' + $nl }
    if ($DryRun) { Write-Log ('routes: DRY RUN would add ' + $add.Trim().Replace($nl, '; ')); return }
    $backup = Join-Path $dest ('pyRevit_config.before-gpo-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.ini')
    [IO.File]::WriteAllBytes($backup, $bytes)
    [IO.File]::WriteAllText($ini, $text.Insert($m.Groups[1].Index, $add), (New-Object Text.UTF8Encoding($bom)))
    Write-Log ('routes: added ' + $add.Trim().Replace($nl, '; ') + '; backup ' + $backup)
}

function Invoke-Update([string[]]$ourPaths) {
    $prefix = $ShareRoot.TrimEnd('\') + '\'
    $fromShare = @($ourPaths | Where-Object { $_.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
    if ($fromShare.Count -eq 0) {
        Write-Log ('update: skipped; our extension is not registered from ' + $ShareRoot + ' (' + ($ourPaths -join '; ') + ')')
        return
    }
    $update = Join-Path $ShareRoot 'install\update.cmd'
    if (-not (Test-Path -LiteralPath $update)) { Write-Log ('update: skipped; ' + $update + ' not reachable'); return }
    if ($DryRun) { Write-Log ('update: DRY RUN would run ' + $update); return }
    cmd /c ('"' + $update + '" < nul') | Out-Null
    Write-Log ('update: ran ' + $update + ', exit ' + $LASTEXITCODE)
}

function Get-ProfilesWithRevitMcp {
    $root = $ProfilesRoot
    if (-not $root) { $root = Split-Path -Parent $env:PUBLIC }  # C:\Users
    return @(Get-ChildItem -LiteralPath $root -Directory -Force -ErrorAction SilentlyContinue | Where-Object {
        Test-Path -LiteralPath (Join-Path $_.FullName 'AppData\Local\RevitMCP\current-version.txt')
    } | ForEach-Object { $_.Name })
}

function Find-PyRevit {
    if ($PyRevit) { return $PyRevit }
    $found = (Get-Command pyrevit -ErrorAction SilentlyContinue).Source
    if ($found) { return $found }
    return @("$env:APPDATA\pyRevit-Master\bin\pyrevit.exe", "$env:ProgramFiles\pyRevit-Master\bin\pyrevit.exe") |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

function Copy-Journal {
    # Overwrites <journal dir>\<COMPUTER>_<user>.log (and _update.log) with the local logs.
    # Never fails the run: a missing folder or a denied write is logged locally only.
    if (-not $JournalDir) { return }
    try {
        if (-not (Test-Path -LiteralPath $JournalDir)) { Write-Log ('journal: ' + $JournalDir + ' not reachable; not copied'); return }
        $who = if ($EngineOnly) { 'SYSTEM' } else { $env:USERNAME }
        $base = ($env:COMPUTERNAME + '_' + $who) -replace '[^\w.-]', '_'
        Copy-Item -LiteralPath $logFile -Destination (Join-Path $JournalDir ($base + '.log')) -Force -ErrorAction Stop
        $updateLog = Join-Path $dest 'update.log'
        if (-not $EngineOnly -and (Test-Path -LiteralPath $updateLog)) {
            Copy-Item -LiteralPath $updateLog -Destination (Join-Path $JournalDir ($base + '_update.log')) -Force -ErrorAction Stop
        }
    } catch { Write-Log ('journal: not copied: ' + $_.Exception.Message) }
}

if (-not $PSBoundParameters.ContainsKey('JournalDir')) { $JournalDir = Join-Path $ShareRoot 'gpo\01_Journals' }
$started = $false
try {
    if ($EngineOnly) {
        $profiles = Get-ProfilesWithRevitMcp
        if ($profiles.Count -eq 0) { return }  # nobody on this machine has RevitMCP: no log, no change
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        $started = $true
        Write-Log ('start: engine only, user ' + $env:USERNAME + ', admin ' + (Test-Admin) +
            ', RevitMCP profiles ' + ($profiles -join ', ') + $(if ($DryRun) { ', DRY RUN' } else { '' }))
    } else {
        $versionFile = Join-Path $dest 'current-version.txt'
        if (-not (Test-Path -LiteralPath $versionFile)) { return }  # RevitMCP is not installed for this user: no log, no change
        $started = $true
        $version = (Get-Content -LiteralPath $versionFile -TotalCount 1 -ErrorAction SilentlyContinue)
        Write-Log ('start: user ' + $env:USERNAME + ', RevitMCP ' + ([string]$version).Trim() + ', share ' + $ShareRoot +
            $(if ($DryRun) { ', DRY RUN' } else { '' }))
    }
    if (@(Get-Process Revit -ErrorAction SilentlyContinue).Count) { Write-Log 'stop: Revit is running; nothing changed'; return }

    $exe = Find-PyRevit
    if ($exe) {
        try { Repair-Engine $exe } catch { Write-Log ('engine: ERROR ' + $_.Exception.Message) }
    } else { Write-Log 'engine: pyrevit.exe not found; skipped' }

    if (-not $EngineOnly) {
        $ini = Join-Path $env:APPDATA 'pyRevit\pyRevit_config.ini'
        if (Test-Path -LiteralPath $ini) {
            try { Repair-RoutesHost $ini } catch { Write-Log ('routes: ERROR ' + $_.Exception.Message) }
        } else { Write-Log 'routes: pyRevit_config.ini not found; skipped' }

        if ($SkipUpdate) { Write-Log 'update: skipped by -SkipUpdate' }
        elseif (Test-Path -LiteralPath $ini) {
            try { Invoke-Update (Get-OurPaths $ini) } catch { Write-Log ('update: ERROR ' + $_.Exception.Message) }
        }
    }
    Write-Log 'done'
} catch {
    Write-Log ('ERROR ' + $_.Exception.Message)
} finally {
    if ($started) { Copy-Journal }
}
