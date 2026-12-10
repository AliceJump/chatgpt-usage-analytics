param([int]$Port = 0)
$ErrorActionPreference = 'Stop'
$projectPath = $PSScriptRoot
if ($Port -le 0) {
    $cfgFile = Join-Path $projectPath 'config.json'
    if (Test-Path -LiteralPath $cfgFile) {
        try {
            $cfgObj = Get-Content -LiteralPath $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfgObj.port) { $Port = [int]$cfgObj.port }
        } catch { }
    }
    if ($Port -le 0) { $Port = 18473 }
}
$runtimePath = Join-Path $projectPath '.private/ingest-env/Scripts/python.exe'
$serviceUrl = "http://127.0.0.1:$Port"
if (!(Test-Path -LiteralPath $runtimePath)) {
    $venvPath = Join-Path $projectPath '.private/ingest-env'
    uv venv --python 3.13 $venvPath
    if ($LASTEXITCODE -ne 0) { throw '无法建立审计运行环境' }
    uv pip install --python $runtimePath zstandard==0.25.0
    if ($LASTEXITCODE -ne 0) { throw '无法安装 Zstandard 归档支持' }
}
$serverScript = Join-Path $projectPath 'serve.py'
if (!(Test-Path -LiteralPath (Join-Path $projectPath '.private/dashboard.json'))) {
    & $runtimePath (Join-Path $projectPath 'dashboard.py')
    if ($LASTEXITCODE -ne 0) { throw '审计快照生成失败' }
}
try {
    $ready = Invoke-RestMethod "$serviceUrl/health" -TimeoutSec 3 -NoProxy
    if ($ready.ready -and $ready.app -eq 'chatgpt-usage-analytics') { Write-Output "$serviceUrl/"; return }
} catch { }
$serviceProcess = Start-Process -FilePath $runtimePath -ArgumentList @("`"$serverScript`"", '--port', $Port) -WorkingDirectory $projectPath -WindowStyle Hidden -PassThru
for ($attempt = 0; $attempt -lt 25; $attempt++) {
    if ($serviceProcess.HasExited) { throw '服务未能启动，请检查端口是否被占用' }
    try {
        $ready = Invoke-RestMethod "$serviceUrl/health" -TimeoutSec 2 -NoProxy
        if ($ready.ready -and $ready.app -eq 'chatgpt-usage-analytics') { Write-Output "$serviceUrl/"; return }
    } catch { }
    Start-Sleep -Milliseconds 200
}
throw '服务未在预期时间响应'