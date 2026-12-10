# 家庭打印服务远程客户端 —— 卸载脚本（需管理员运行）
# 用法：powershell -ExecutionPolicy Bypass -File uninstaller.ps1 [-Purge]
#   -Purge  同时删除配置、日志与待发文件（默认保留，便于重装）
#Requires -RunAsAdministrator
param([switch]$Purge)
$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"

$progDir     = Join-Path $env:ProgramFiles "HomePrintRemote"
$dataDir     = Join-Path $env:ProgramData  "HomePrintRemote"
$printerName = "家庭打印机（远程）"
$portName    = "RPT1:"
$monKey      = "HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\Redirected Port"
$portKey     = Join-Path $monKey "Ports\$portName"

function Info($m) { Write-Host "[卸载] $m" -ForegroundColor Cyan }

# 1. 删除打印机与端口
if (Get-Printer -Name $printerName -ErrorAction SilentlyContinue) {
    Info "删除打印机「$printerName」"
    Remove-Printer -Name $printerName
}
if (Test-Path $portKey) {
    Info "删除端口 $portName"
    Remove-Item $portKey -Recurse -Force
}

# 2. 注销端口监视器（仅当没有其它 RedMon 端口在用）
$otherPorts = $false
try {
    Get-ChildItem (Join-Path $monKey "Ports") -ErrorAction Stop | ForEach-Object {
        if ($_.PSChildName -ne $portName) { $otherPorts = $true }
    }
} catch {}
if (-not $otherPorts -and (Test-Path $monKey)) {
    Info "注销 RedMon 端口监视器"
    Remove-Item $monKey -Recurse -Force
    foreach ($dll in (@(Join-Path ([Environment]::SystemDirectory) "redmon64.dll"))) {
        if (Test-Path $dll) { Remove-Item $dll -Force }
    }
    $sysWow64 = Join-Path (Split-Path -Parent ([Environment]::SystemDirectory)) "SysWOW64"
    $dll32 = Join-Path $sysWow64 "redmon32.dll"
    if (Test-Path $dll32) { Remove-Item $dll32 -Force }
}

# 3. 重启打印服务
Info "重启 Print Spooler"
Restart-Service Spooler -Force

# 4. 删除程序目录
if (Test-Path $progDir) {
    Info "删除程序目录 $progDir"
    Remove-Item $progDir -Recurse -Force
}

# 5. 数据目录
if ($Purge -and (Test-Path $dataDir)) {
    Info "删除配置与数据 $dataDir"
    Remove-Item $dataDir -Recurse -Force
} else {
    Write-Host "保留配置与数据: $dataDir（如需彻底清除，运行 uninstaller.ps1 -Purge）"
}

Write-Host ""
Write-Host "卸载完成。" -ForegroundColor Green
