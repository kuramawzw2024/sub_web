@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "API_KEY=sk-bb410bc08888463295c5af988657f448"
set "SRT_LANGUAGE=zh"
set "LLM_API_KEY=sk-d0c00858fe5348239e5dabfb86c7fe16"
set "VIDEO_FILE="
set "MODEL_NAME="
set "LOCAL_OSS="

REM Switch to the directory where this script lives (so it works from any cwd)
cd /d %~dp0
echo [INFO] cwd: %cd%
echo.
echo ================================================
echo   Video subtitle generator
echo ================================================
echo.

REM Activate conda env sub_311
echo [INFO] Activating conda env: sub_311
call conda activate sub_311
if errorlevel 1 (
    echo [WARN] conda activate failed, trying conda.bat...
    call conda.bat activate sub_311
    if errorlevel 1 (
        echo [ERROR] Cannot activate conda env sub_311!
        echo Please create it first: conda create -n sub_311 python=3.11
        pause
        exit /b 1
    )
)
echo [INFO] conda env activated: sub_311
echo.

REM ============ Parse arguments ============
REM Rules:
REM   1. --llm_model ^<name^>  optional, any position (--flag value or --flag=value)
REM   2. --local-oss ^<URL^>   optional, any position (--flag value or --flag=value)
REM   3. -h / --help         print help and exit
REM   4. Other non-flag args are treated as video path; first one wins, any position
REM   5. Duplicate flags: last one wins; extra positional args: warning
REM   6. Path may contain spaces, CJK chars, [ ] ( ), etc.
REM =========================================

set "MODEL_NAME="
set "VIDEO_FILE="
set "LOCAL_OSS="
set "ALL_ARGS="

:PARSE_LOOP
REM === Capture %%~1 / %%~2 into temp vars OUTSIDE any (...) block ===
REM CMD re-scans the expansion of %%~N / %%* / %%var%% when parsing
REM (...) blocks; paths with [ ] ( ) break the block syntax.
REM A plain "set" on the top level is assignment-only, no re-scan.
set "arg1=%~1"
set "arg2=%~2"
if "!arg1!"=="" goto PARSE_DONE

REM Accumulate raw command line for debug echo (avoid using %%*)
if "!ALL_ARGS!"=="" (
    set "ALL_ARGS=!arg1!"
) else (
    set "ALL_ARGS=!ALL_ARGS! !arg1!"
)

REM === Dispatch: jump to handler label by arg1 ===
if /i "!arg1!"=="--llm_model" goto HANDLE_LLM_MODEL
if /i "!arg1!"=="--local-oss" goto HANDLE_LOCAL_OSS
if /i "!arg1!"=="-h"          goto HANDLE_HELP
if /i "!arg1!"=="--help"      goto HANDLE_HELP

REM --flag=value form (match prefix only; value after '=' is extracted in handler)
set "arg1_prefix_11=!arg1:~0,11!"
if /i "!arg1_prefix_11!"=="--llm_model" goto HANDLE_LLM_MODEL_EQ
set "arg1_prefix_11="
set "arg1_prefix_10=!arg1:~0,10!"
if /i "!arg1_prefix_10!"=="--local-oss" goto HANDLE_LOCAL_OSS_EQ
set "arg1_prefix_10="

REM Not a flag -> treat as video file path (positional arg)
goto HANDLE_VIDEO_FILE

REM ---------- --llm_model handler ----------
:HANDLE_LLM_MODEL
if "!arg2!"=="" (
    echo [ERROR] --llm_model requires a model name!
    echo Usage: process_video.bat "video" --llm_model model_name
    pause
    exit /b 1
)
set "MODEL_NAME=!arg2!"
shift
shift
goto PARSE_LOOP

:HANDLE_LLM_MODEL_EQ
REM Extract value after '=' from --llm_model=xxx (char index 12, 0-based)
set "MODEL_NAME=!arg1:~12!"
if "!MODEL_NAME!"=="" (
    echo [ERROR] --llm_model= requires a model name!
    pause
    exit /b 1
)
shift
goto PARSE_LOOP

REM ---------- --local-oss handler ----------
:HANDLE_LOCAL_OSS
if "!arg2!"=="" (
    echo [ERROR] --local-oss requires a URL!
    echo Usage: process_video.bat "video" --local-oss http://host:port
    pause
    exit /b 1
)
set "LOCAL_OSS=!arg2!"
shift
shift
goto PARSE_LOOP

:HANDLE_LOCAL_OSS_EQ
REM Extract value after '=' from --local-oss=xxx (char index 11, 0-based)
set "LOCAL_OSS=!arg1:~11!"
if "!LOCAL_OSS!"=="" (
    echo [ERROR] --local-oss= requires a URL!
    pause
    exit /b 1
)
shift
goto PARSE_LOOP

REM ---------- Video file path handler ----------
:HANDLE_VIDEO_FILE
REM arg1 was captured at top of PARSE_LOOP via set "arg1=%%~1" (safe for special chars)
if "!VIDEO_FILE!"=="" (
    set "VIDEO_FILE=!arg1!"
) else (
    echo [WARN] Ignore extra positional arg: !arg1!
)
shift
goto PARSE_LOOP

REM ---------- Help ----------
:HANDLE_HELP
echo.
echo Usage:
echo   process_video.bat [options...] "video_file_path"
echo.
echo Options (all optional, any order):
echo   --llm_model ^<name^>    LLM translation model (default: deepseek-v4-pro)
echo   --llm_model=^<name^>
echo   --local-oss ^<URL^>     Local OSS base URL (omit to use Aliyun OSS)
echo   --local-oss=^<URL^>
echo   -h, --help           Show this help and exit
echo.
echo Notes:
echo   The video file path may appear at any position and may contain
echo   spaces, CJK chars, [ ] ( ), etc.
echo.
echo Examples:
echo   process_video.bat "C:\video\test.mp4"
echo   process_video.bat "Y:\...\xvsr-744.mp4" --llm_model deepseek-v4-flash
echo   process_video.bat --llm_model deepseek-v4-flash "Y:\...\xvsr-744.mp4"
echo   process_video.bat "C:\video\test.mp4" --local-oss http://192.168.1.100:8080
echo   process_video.bat "C:\video\test.mp4" --local-oss http://... --llm_model flash
echo   process_video.bat --local-oss http://... --llm_model flash "C:\video\test.mp4"
echo   process_video.bat --llm_model=flash --local-oss=http://... "C:\video\test.mp4"
echo.
pause
exit /b 0

:PARSE_DONE

REM ---------- Required-arg check ----------
if "!VIDEO_FILE!"=="" (
    echo [ERROR] No video file path specified!
    echo Run process_video.bat --help for usage.
    pause
    exit /b 1
)

echo ================================================
echo [DEBUG] raw args: !ALL_ARGS!
echo [DEBUG] video file: !VIDEO_FILE!
if defined MODEL_NAME (
    echo [DEBUG] LLM model: !MODEL_NAME!
) else (
    echo [DEBUG] LLM model: (default^)
)
if defined LOCAL_OSS (
    echo [DEBUG] Local OSS: !LOCAL_OSS!
) else (
    echo [DEBUG] Local OSS: (not set^)
)
echo ================================================
echo.

if defined MODEL_NAME echo [INFO] Using LLM model: !MODEL_NAME!
if defined LOCAL_OSS echo [INFO] Using Local OSS: !LOCAL_OSS!

REM ============ Execute ============
REM Build optional args incrementally; unset options expand to nothing via delayed expansion
set "CMD_OPTS="
if defined MODEL_NAME set "CMD_OPTS=!CMD_OPTS! --llm_model !MODEL_NAME!"
if defined LOCAL_OSS  set "CMD_OPTS=!CMD_OPTS! --local-oss !LOCAL_OSS!"

echo [CMD] python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!"!CMD_OPTS! -i "!VIDEO_FILE!"
python gen_video_sub.py --api_key "!API_KEY!" --srt_language "!SRT_LANGUAGE!" --llm_api_key "!LLM_API_KEY!"!CMD_OPTS! -i "!VIDEO_FILE!"