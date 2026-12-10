# 家庭打印服务远程客户端 —— Windows 安装脚本（需管理员运行）
# 用法：右键"以管理员身份运行 PowerShell"，执行  .\installer.ps1
# 或在管理员 CMD 中执行  powershell -ExecutionPolicy Bypass -File installer.ps1
#
# 完成内容：
#   1. 复制程序到 %ProgramFiles%\HomePrintRemote
#   2. 注册 RedMon 重定向端口监视器（redmon64.dll）
#   3. 创建重定向端口 RPT1:（打印数据转发给 homeprint-send.exe）
#   4. 创建虚拟打印机「家庭打印机（远程）」（使用系统内置 Microsoft PS Class Driver）
#   5. 打开配置界面填写服务器地址与密钥
#Requires -RunAsAdministrator
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$src        = $PSScriptRoot
$progDir    = Join-Path $env:ProgramFiles "HomePrintRemote"
$dataDir    = Join-Path $env:ProgramData  "HomePrintRemote"
$exe        = Join-Path $progDir "homeprint-send.exe"
$cfgExe     = Join-Path $progDir "homeprint-config.exe"
$printerName = "家庭打印机（远程）"
$portName    = "RPT1:"
$drivers     = @("Microsoft PS Class Driver", "Microsoft Publisher Imagesetter Class Driver")
$monKey      = "HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\Redirected Port"
$portKey     = Join-Path $monKey "Ports\$portName"

function Info($m) { Write-Host "[安装] $m" -ForegroundColor Cyan }

# ---------- 1. 目录与文件 ----------
Info "创建目录并复制程序"
New-Item -ItemType Directory -Force -Path $progDir | Out-Null
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
Copy-Item (Join-Path $src "homeprint-send.exe")   $progDir -Force
Copy-Item (Join-Path $src "homeprint-config.exe") $progDir -Force

$redmonDir = Join-Path $src "redmon"
Copy-Item (Join-Path $redmonDir "redmon64.dll") $progDir -Force
Copy-Item (Join-Path $redmonDir "redmon32.dll") $progDir -Force
Copy-Item (Join-Path $redmonDir "LICENCE")      $progDir -Force
Copy-Item (Join-Path $redmonDir "src.zip")      $progDir -Force

# RedMon 许可要求：重新分发需附源码，这里保留 LICENCE 与 src.zip，满足要求。

# ---------- 2. 安装端口监视器 DLL ----------
Info "注册 RedMon 端口监视器 DLL"
Copy-Item (Join-Path $progDir "redmon64.dll") ([Environment]::SystemDirectory) -Force
$windir = Split-Path -Parent ([Environment]::SystemDirectory)   # C:\Windows
$sysWow64 = Join-Path $windir "SysWOW64"
if (Test-Path $sysWow64) {
    Copy-Item (Join-Path $progDir "redmon32.dll") $sysWow64 -Force
}

if (-not (Test-Path $monKey)) { New-Item -Force -Path $monKey | Out-Null }
Set-ItemProperty -Path $monKey -Name "Driver" -Value "redmon64.dll" -Type String

# ---------- 3. 创建重定向端口 RPT1: ----------
Info "创建端口 $portName（打印数据 → homeprint-send.exe）"
if (-not (Test-Path $portKey)) { New-Item -Force -Path $portKey | Out-Null }
Set-ItemProperty -Path $portKey -Name "Command"      -Value $exe      -Type String
Set-ItemProperty -Path $portKey -Name "Arguments"    -Value ""        -Type String
Set-ItemProperty -Path $portKey -Name "Output"       -Value 0         -Type DWord   # 程序自行处理输出
Set-ItemProperty -Path $portKey -Name "RunUser"      -Value 1         -Type DWord   # 以提交打印的用户身份运行（读得到用户配置）
Set-ItemProperty -Path $portKey -Name "ShowWindow"   -Value 2         -Type DWord   # 隐藏窗口
Set-ItemProperty -Path $portKey -Name "Delay"        -Value 300       -Type DWord   # 等待上传完成的秒数
Set-ItemProperty -Path $portKey -Name "Printer"      -Value ""        -Type String
Set-ItemProperty -Path $portKey -Name "PrintError"   -Value 0         -Type DWord
Set-ItemProperty -Path $portKey -Name "LogFileUse"   -Value 1         -Type DWord
Set-ItemProperty -Path $portKey -Name "LogFileName"  -Value (Join-Path $dataDir "redmon.log") -Type String
Set-ItemProperty -Path $portKey -Name "LogFileDebug" -Value 0         -Type DWord
Set-ItemProperty -Path $portKey -Name "Description"  -Value "HomePrint Remote" -Type String

# ---------- 4. 重启打印服务使端口生效 ----------
Info "重启 Print Spooler"
Restart-Service Spooler -Force
Start-Sleep -Seconds 3

$portExists = $false
try { $portExists = [bool](Get-PrinterPort -Name $portName -ErrorAction SilentlyContinue) } catch {}
if (-not $portExists) {
    Write-Warning "端口 $portName 尚未生效。可稍后在 设置→打印机→服务器属性→端口 中确认，或重启电脑后重试安装。"
}

# ---------- 5. 创建虚拟打印机 ----------
Info "创建虚拟打印机「$printerName」"
$driverName = $null
foreach ($d in $drivers) {
    if (Get-PrinterDriver -Name $d -ErrorAction SilentlyContinue) { $driverName = $d; break }
}
if (-not $driverName) {
    throw "未找到系统内置 PostScript 驱动（Microsoft PS Class Driver / Publisher Imagesetter）。请在'添加打印机'里确认系统完整性。"
}
if (Get-Printer -Name $printerName -ErrorAction SilentlyContinue) {
    Info "打印机已存在，先移除再重建"
    Remove-Printer -Name $printerName
}
Add-Printer -Name $printerName -DriverName $driverName -PortName $portName
Info "打印机创建完成（驱动: $driverName，端口: $portName）"

# ---------- 6. 配置 ----------
Info "打开配置界面（填写服务器地址与 API 密钥）"
Start-Process $cfgExe

Write-Host ""
Write-Host "安装完成！" -ForegroundColor Green
Write-Host "  - 在任意软件的打印对话框中选择「$printerName」即可发到家里打印。"
Write-Host "  - 以后随时可运行 $cfgExe 修改配置 / 发测试页 / 重发待发文件。"
Write-Host "  - 日志: $dataDir\printclient.log 与 $dataDir\redmon.log"
Write-Host "  - 卸载请运行 uninstaller.ps1"
