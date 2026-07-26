@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "API_KEY=sk-bb410bc08888463295c5af988657f448"
set "SRT_LANGUAGE=zh"
set "LLM_API_KEY=sk-d0c00858fe5348239e5dabfb86c7fe16"
set "MODEL_OPTS="
set "VIDEO_FILE="
set "MODEL_NAME="
set "LOCAL_OSS="
set "LOCAL_OSS_OPTS="

REM 切换到脚本所在目录（无论从哪个目录执行都能正确运行）
cd /d %~dp0
echo [信息] 当前工作目录: %cd%
echo.
echo ================================================
echo   视频字幕生成脚本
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

REM ============ 参数解析 ============
REM 支持以下输入方式:
REM   1. process_video.bat --llm_model 模型名称 "视频文件路径"
REM   2. process_video.bat "视频文件路径" --llm_model 模型名称
REM   3. process_video.bat "视频文件路径"
REM   4. process_video.bat "视频文件路径" --local-oss URL
REM   5. 以上参数可自由组合
REM ================================

set "MODEL_NAME="
set "MODEL_OPTS="
set "VIDEO_FILE="
set "LOCAL_OSS="
set "LOCAL_OSS_OPTS="

:PARSE_LOOP
if "%~1"=="" goto PARSE_DONE

if /i "%~1"=="--llm_model" (
    if "%~2"=="" (
        echo [错误] --llm_model 后面缺少模型名称！
        echo 正确用法: process_video.bat "视频文件" --llm_model 模型名称
        pause
        exit /b 1
    )
    set "MODEL_NAME=%~2"
    set "MODEL_OPTS=--llm_model %~2"
    shift
    shift
    goto PARSE_LOOP
)

if /i "%~1"=="--local-oss" (
    if "%~2"=="" (
        echo [错误] --local-oss 后面缺少 URL 地址！
        echo 正确用法: process_video.bat "视频文件" --local-oss http://192.168.1.100:8080
        pause
        exit /b 1
    )
    set "LOCAL_OSS=%~2"
    set "LOCAL_OSS_OPTS=--local-oss %~2"
    shift
    shift
    goto PARSE_LOOP
)

REM 非命名参数视为视频文件路径
if "!VIDEO_FILE!"=="" (
    set "VIDEO_FILE=%~1"
) else (
    echo [警告] 忽略多余参数: %~1
)
shift
goto PARSE_LOOP

:PARSE_DONE

if "!VIDEO_FILE!"=="" (
    echo [错误] 未指定视频文件路径！
    echo.
    echo 用法:
    echo   process_video.bat "视频文件路径" [--llm_model 模型名称] [--local-oss URL]
    echo   process_video.bat --llm_model 模型名称 "视频文件路径"
    echo.
    echo 示例:
    echo   process_video.bat "C:\video\test.mp4"
    echo   process_video.bat "Y:\迅雷下载\临时存储\202603\xvsr-744\xvsr-744.mp4" --llm_model deepseek-v4-flash
    echo   process_video.bat --llm_model deepseek-v4-flash "Y:\迅雷下载\临时存储\202603\xvsr-744\xvsr-744.mp4"
    echo   process_video.bat "C:\video\test.mp4" --local-oss http://192.168.1.100:8080
    pause
    exit /b 1
)

echo ================================================
echo [调试] 原始命令行参数: %*
echo [调试] 视频文件: !VIDEO_FILE!
if defined MODEL_NAME (
    echo [调试] LLM 翻译模型: !MODEL_NAME!
) else (
    echo [调试] LLM 翻译模型: (默认^)
)
if defined LOCAL_OSS (
    echo [调试] Local OSS: !LOCAL_OSS!
) else (
    echo [调试] Local OSS: (未设置^)
)
echo ================================================
echo.

if defined MODEL_NAME (
    echo [信息] 使用 LLM 翻译模型: !MODEL_NAME!
)
if defined LOCAL_OSS (
    echo [信息] 使用 Local OSS: !LOCAL_OSS!
)

REM ============ 执行 ============
if "!MODEL_OPTS!"=="" (
    if "!LOCAL_OSS_OPTS!"=="" (
        echo [命令] python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" -i "!VIDEO_FILE!"
        python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" -i "!VIDEO_FILE!"
    ) else (
        echo [命令] python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !LOCAL_OSS_OPTS! -i "!VIDEO_FILE!"
        python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !LOCAL_OSS_OPTS! -i "!VIDEO_FILE!"
    )
) else (
    if "!LOCAL_OSS_OPTS!"=="" (
        echo [命令] python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !MODEL_OPTS! -i "!VIDEO_FILE!"
        python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !MODEL_OPTS! -i "!VIDEO_FILE!"
    ) else (
        echo [命令] python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !MODEL_OPTS! !LOCAL_OSS_OPTS! -i "!VIDEO_FILE!"
        python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!" !MODEL_OPTS! !LOCAL_OSS_OPTS! -i "!VIDEO_FILE!"
    )
)