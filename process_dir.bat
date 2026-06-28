@echo off
chcp 65001 >nul
setlocal

set "API_KEY=sk-bb410bc08888463295c5af988657f448"
set "SRT_LANGUAGE=zh"
set "LLM_API_KEY=sk-d0c00858fe5348239e5dabfb86c7fe16"
set "VIDEO_EXTS=.mp4 .mkv .avi .mov .flv .wmv .webm"
set "count=0"

if "%~1"=="" (
    set "SEARCH=%cd%\*"
    goto :run
)

set "ARG=%~1"

REM === 优先级1: 扩展名是视频格式 → 具体文件 ===
for %%e in (%VIDEO_EXTS%) do (
    if /i "%~x1"=="%%e" (
        set "SEARCH=%ARG%"
        goto :run
    )
)

REM === 优先级2: 含 * 或 ? → 通配符模式（用字符串替换，不用管道）===
set "CHK=%ARG:*=%"
if not "%CHK%"=="%ARG%" (
    set "SEARCH=%ARG%"
    goto :run
)

set "CHK=%ARG:?=%"
if not "%CHK%"=="%ARG%" (
    set "SEARCH=%ARG%"
    goto :run
)

REM === 其他 → 当作目录 ===
set "SEARCH=%ARG%\*"

:run
echo 搜索模式: %SEARCH%
echo.

for %%f in ("%SEARCH%") do call :do_file "%%f"

echo ==============================================
echo 批量处理完成！
echo 共处理了 %count% 个视频文件
echo ==============================================
pause
exit /b 0

:do_file
set "fp=%~1"
for %%e in (%VIDEO_EXTS%) do (
    if /i "%~x1"=="%%e" (
        set /a count=count+1
        echo ==============================================
        echo 正在处理第 %count% 个文件:
        echo 文件: "%fp%"
        echo ==============================================
        python gen_video_sub.py --api_key "%API_KEY%" --srt_language "%SRT_LANGUAGE%" --llm_api_key "%LLM_API_KEY%" -i "%fp%"
        echo.
    )
)
exit /b 0