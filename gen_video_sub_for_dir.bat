@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

:: 设置默认API密钥
set "API_KEY=sk-bb410bc08888463295c5af988657f448"
set "SRT_LANGUAGE=zh"
set "LLM_API_KEY=sk-d0c00858fe5348239e5dabfb86c7fe16"

:: 解析参数
call :parse_args "%~1"

echo 搜索模式: !PATTERN!
echo.

:: 初始化计数器
set video_count=0

:: 使用for循环遍历匹配的文件
for %%f in ("!PATTERN!") do (
    :: 检查是否是视频文件
    for %%e in (.mp4 .mkv .avi .mov .flv .wmv .webm) do (
        if /i "%%~xf"=="%%e" (
            set /a video_count+=1
            echo ==============================================
            echo 正在处理第 !video_count! 个文件:
            echo 文件: "%%f"
            echo ==============================================
            
            python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" -i "%%f"
            
            if errorlevel 1 (
                echo 处理失败
            ) else (
                echo 处理成功
            )
            echo.
        )
    )
)

echo ==============================================
echo 批量处理完成！
echo 共处理了 !video_count! 个视频文件
echo ==============================================
pause
exit /b 0

:: ========== 函数定义 ==========

:parse_args
if "%~1"=="" (
    set "PATTERN=%cd%\*"
    exit /b 0
)

set "ARG=%~1"

:: 检查是否包含通配符
echo %ARG% | findstr /r "[\*\?]" >nul
if not errorlevel 1 (
    set "PATTERN=%ARG%"
    exit /b 0
)

:: 检查是否是目录
if exist "%ARG%\" (
    set "PATTERN=%ARG%\*"
) else (
    set "PATTERN=%ARG%"
)
exit /b 0