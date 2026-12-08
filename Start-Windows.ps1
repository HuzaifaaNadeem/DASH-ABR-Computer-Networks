param([ValidateSet('1', '2', '3')][string]$Mode = '1')
$ErrorActionPreference = 'Stop'
$distributions = @(& wsl.exe --list --quiet) | ForEach-Object { ($_ -replace "`0", '').Trim() }
if ($LASTEXITCODE -ne 0) { throw 'WSL could not start. Try wsl -l -v in a normal PowerShell terminal.' }
$ubuntu = $distributions | Where-Object { $_ -match '^Ubuntu' } | Select-Object -First 1
if (-not $ubuntu) { throw 'Install Ubuntu in WSL 2 using wsl --install -d Ubuntu, then launch this project again.' }
Write-Host "Using $ubuntu. The first setup requires internet and your Ubuntu sudo password."
$browserJob = $null
if ($Mode -eq '1') {
    $browserJob = Start-Job -ScriptBlock {
        for ($attempt = 0; $attempt -lt 900; $attempt++) {
            try {
                $health = Invoke-WebRequest -UseBasicParsing -Uri 'http://localhost:8080/telemetry/health' -TimeoutSec 1
                if ($health.StatusCode -eq 200) {
                    Start-Process 'http://localhost:8080/'
                    break
                }
            } catch { }
            Start-Sleep -Seconds 2
        }
    }
}
try {
    & wsl.exe -d $ubuntu --cd $PSScriptRoot bash Start-Linux.sh $Mode
    $result = $LASTEXITCODE
} finally {
    if ($browserJob) {
        Stop-Job $browserJob
        Remove-Job $browserJob
    }
}
exit $result
