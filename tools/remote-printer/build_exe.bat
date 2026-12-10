@echo off
rem 打包远程打印客户端为两个 exe：
rem   homeprint-send.exe    控制台程序：RedMon 打印任务 + 命令行模式
rem   homeprint-config.exe  窗口程序：配置界面（双击即可打开）
rem 产物在本目录 dist\ 下，随 installer.ps1 一起分发。
setlocal
cd /d "%~dp0"

where pyinstaller >nul 2>nul || (echo 未找到 pyinstaller，先执行: pip install pyinstaller & exit /b 1)

pyinstaller --onefile --console --clean --noconfirm ^
  --name homeprint-send homeprint_send.py || exit /b 1

pyinstaller --onefile --windowed --clean --noconfirm ^
  --name homeprint-config homeprint_send.py || exit /b 1

echo.
echo 打包完成: dist\homeprint-send.exe  dist\homeprint-config.exe
endlocal
