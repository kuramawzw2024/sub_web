@echo off
chcp 65001 >nul



echo ================================================
echo   视频字幕生成 Web 应用启动脚本
echo ================================================
echo.


REM 切换到脚本所在目录（无论从哪个目录执行都能正确运行）
cd /d %~dp0
echo [信息] 当前工作目录: %cd%
echo.
echo ================================================
echo    Web 应用启动脚本
echo ================================================
echo.



REM 激活 conda 环境 sub_311
echo [信息] 正在激活 conda 环境: sub_311
call conda activate sub_311
if errorlevel 1 (
    echo [警告] conda activate 失败，尝试使用 conda.bat...
    call conda.bat activate sub_311
    if errorlevel 1 (
        echo [错误] 无法激活 conda 环境 sub_311！
        echo 请确认已创建该环境: conda create -n sub_311 python=3.11
        pause
        exit /b 1
    )
)
echo [信息] conda 环境已激活: sub_311
echo.

REM 检查 Python 是否安装
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python！
    pause
    exit /b 1
)

REM 检查 Flask 是否安装
python -c "import flask" >nul 2>&1
if errorlevel 1 (
    echo [信息] 正在安装依赖包 Flask...
    python -m pip install flask
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接！
        pause
        exit /b 1
    )
)

echo.
echo [信息] 正在启动 Web 应用...
echo [信息] 请在浏览器中访问: http://127.0.0.1:8282
echo [信息] 按 Ctrl+C 退出
echo ================================================
echo.

python app.py --port 8282

pause