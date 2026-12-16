@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0" || exit /b 1

echo 正在打包，请先关闭切换器。保留已有设置和其他自建文件。
python -B -m PyInstaller --noconfirm --workpath "build/release" "SteamControllerSwitcher.spec"
if errorlevel 1 (
    echo [ERROR] 打包失败，请查看上方错误信息。
    exit /b 1
)

echo 打包完成：
echo "%~dp0dist\Steam手柄方案切换器\Steam手柄方案切换器.exe"
echo "%~dp0dist\Steam手柄方案切换器.zip"
exit /b 0
