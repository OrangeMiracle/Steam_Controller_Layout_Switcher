@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo [1/3] 清理旧构建产物...
if exist "build\SteamControllerSwitcher" rmdir /s /q "build\SteamControllerSwitcher"
if exist "dist\Steam手柄方案切换器" rmdir /s /q "dist\Steam手柄方案切换器"

echo [2/3] 使用 PyInstaller (--onedir --noconsole) 打包独立运行版...
python -m PyInstaller --noconfirm --clean "SteamControllerSwitcher.spec"
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] PyInstaller 打包失败！
    exit /b %ERRORLEVEL%
)

echo [3/3] 打包完成！输出路径：
echo %~dp0dist\Steam手柄方案切换器\Steam手柄方案切换器.exe
exit /b 0
