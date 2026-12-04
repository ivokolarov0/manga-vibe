# Stop a running MangaVibe before the installer replaces it or the uninstaller removes it (issue #365).
# Used by windows/mangavibe.iss. Exit code 10: something was running (and is stopped now); 0: nothing ran.
#
# 1. The launcher named in DATA_DIR\launcher.port (pid and port of its tray), wherever it runs from: a
#    folder made by make-folder.py shares the data folder too. It gets "quit", as from its tray's Quit,
#    so the app stops cleanly; only if it hasn't ended after -Wait seconds is it ended by force.
# 2. MangaVibe's programs still running from the install folder (a launcher without a tray, a stuck app).
param(
    [Parameter(Mandatory = $true)][string]$Folder,
    [Parameter(Mandatory = $true)][string]$DataDir,
    [int]$Wait = 40
)
$ErrorActionPreference = 'SilentlyContinue'
$was = $false

$portFile = Join-Path $DataDir 'launcher.port'
if (Test-Path -LiteralPath $portFile) {
    $info = $null
    try { $info = Get-Content -LiteralPath $portFile -Raw | ConvertFrom-Json } catch {}
    $launcherPid = 0
    if ($info -and $info.pid) { $launcherPid = [int]$info.pid }
    $proc = if ($launcherPid) { Get-Process -Id $launcherPid -ErrorAction SilentlyContinue } else { $null }
    if ($proc -and $proc.ProcessName -like 'python*') {
        $was = $true
        try {
            $client = New-Object System.Net.Sockets.TcpClient('127.0.0.1', [int]$info.port)
            $stream = $client.GetStream()
            $bytes = [System.Text.Encoding]::ASCII.GetBytes("quit`n")
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.ReadTimeout = 3000
            $null = $stream.Read((New-Object byte[] 16), 0, 16)
            $client.Close()
        } catch {}
        $end = (Get-Date).AddSeconds($Wait)
        while ((Get-Process -Id $launcherPid -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $end)) {
            Start-Sleep -Milliseconds 300
        }
        if (Get-Process -Id $launcherPid -ErrorAction SilentlyContinue) {
            & taskkill.exe /F /T /PID $launcherPid | Out-Null
        }
    }
}

# Only MangaVibe's own programs: the uninstaller (unins000.exe) runs from the folder too, and ending it
# (with its tree) would end the uninstall half way.
$prefix = $Folder.TrimEnd('\') + '\'
Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) -and
    $_.Name -match '^(python|pythonw|7z|uv)\.exe$'
} | ForEach-Object {
    $script:was = $true
    & taskkill.exe /F /T /PID $_.ProcessId | Out-Null
}

if ($was) { exit 10 } else { exit 0 }
