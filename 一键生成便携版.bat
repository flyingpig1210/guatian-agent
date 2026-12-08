@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

echo ==========================================
echo   正在生成吃瓜复盘面板便携版（单文件）
echo ==========================================
echo.

python "%~dp0build_portable.py"
if errorlevel 1 goto fail

echo.
echo 生成成功：本目录下的「吃瓜复盘面板-便携版_日期_时间.html」
echo 把这一个文件发给别人即可，双击就能打开。
echo.
pause
exit /b 0

:fail
echo.
echo *** 生成失败 ***
echo 请把上面显示的错误信息截图发给维护者，不要手动改文件。
echo.
pause
exit /b 1
