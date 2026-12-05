param(
    [int]$StartupTimeoutSeconds = 120
)

$ErrorActionPreference = "Stop"
$frontendRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\")).Path
$baseUrl = if ($env:SGI_FRONTEND_URL) { $env:SGI_FRONTEND_URL.TrimEnd('/') } else { "http://127.0.0.1:3000" }
$healthUrl = if ($baseUrl -match "/sgi$") { "$baseUrl/login" } else { "$baseUrl/sgi/login" }
$startedProcess = $null
$stdoutLog = $null
$stderrLog = $null
$exitCode = 1
$lastHealthFailure = $null
$startupReady = $false

try {
    if (-not $env:SGI_FRONTEND_URL) {
        $logId = [guid]::NewGuid().ToString("N")
        $stdoutLog = Join-Path $env:TEMP "sgi-next-$logId.out.log"
        $stderrLog = Join-Path $env:TEMP "sgi-next-$logId.err.log"
        $startedProcess = Start-Process `
            -FilePath "node.exe" `
            -ArgumentList @("./node_modules/next/dist/bin/next", "dev", "--hostname", "127.0.0.1") `
            -WorkingDirectory $frontendRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $stdoutLog `
            -RedirectStandardError $stderrLog `
            -PassThru

        $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
        do {
            if ($startedProcess.HasExited) {
                $details = if (Test-Path -LiteralPath $stderrLog) {
                    Get-Content -Raw -LiteralPath $stderrLog
                } else {
                    ""
                }
                throw "Next.js encerrou antes de disponibilizar $healthUrl. $details"
            }
            try {
                $response = Invoke-WebRequest -UseBasicParsing -Uri $healthUrl -TimeoutSec 5
                if ($response.StatusCode -eq 200) {
                    $startupReady = $true
                    break
                }
                $lastHealthFailure = "healthcheck retornou HTTP $($response.StatusCode) em $healthUrl; esperado HTTP 200."
            } catch {
                $lastHealthFailure = "healthcheck falhou em ${healthUrl}: $($_.Exception.Message)"
            }
            Start-Sleep -Milliseconds 500
        } while ((Get-Date) -lt $deadline)

        if (-not $startupReady) {
            $diagnostic = if ($lastHealthFailure) { " Última falha: $lastHealthFailure" } else { "" }
            throw "Next.js não disponibilizou HTTP 200 em $healthUrl em até $StartupTimeoutSeconds segundos.$diagnostic"
        }
    }

    $env:SGI_FRONTEND_URL = $baseUrl
    & (Get-Command npx.cmd -ErrorAction Stop).Source playwright test -c playwright.config.ts
    $exitCode = $LASTEXITCODE
} finally {
    if ($null -ne $startedProcess -and -not $startedProcess.HasExited) {
        Stop-Process -Id $startedProcess.Id -Force -ErrorAction SilentlyContinue
        $null = $startedProcess.WaitForExit(10)
    }
    if ($exitCode -eq 0) {
        foreach ($logPath in @($stdoutLog, $stderrLog)) {
            if ($logPath -and (Test-Path -LiteralPath $logPath)) {
                Remove-Item -LiteralPath $logPath -Force -ErrorAction SilentlyContinue
            }
        }
    } elseif ($stdoutLog -or $stderrLog) {
        Write-Warning "Logs preservados para diagnóstico: stdout=$stdoutLog; stderr=$stderrLog"
    }
}

exit $exitCode
