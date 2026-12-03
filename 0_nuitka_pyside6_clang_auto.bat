nuitka --standalone ^
    --enable-plugin=pyside6 ^
    --include-qt-plugins=multimedia ^
    --windows-console-mode=disable ^
    --windows-icon-from-ico=icon.ico ^
    --include-data-files=icon.ico=icon.ico ^
    --include-module=timer_web_state ^
    --include-module=timer_web_page ^
    --include-module=timer_web_server ^
    --jobs=4 ^
    --remove-output ^
    --output-dir=build_output ^
    SimpleTimer.py

REM ===== Copy FFmpeg DLLs to output dir (required by QtMultimedia) =====
set "PYTHON_DIR=D:\Program Files\Python310"
set "PYSIDE6_DIR=%PYTHON_DIR%\lib\site-packages\PySide6"
set "OUTPUT_DIR=build_output\SimpleTimer.dist"

echo Copying FFmpeg multimedia DLLs...
copy "%PYSIDE6_DIR%\avcodec-61.dll" "%OUTPUT_DIR%\" >nul 2>&1
copy "%PYSIDE6_DIR%\avformat-61.dll" "%OUTPUT_DIR%\" >nul 2>&1
copy "%PYSIDE6_DIR%\avutil-59.dll" "%OUTPUT_DIR%\" >nul 2>&1
copy "%PYSIDE6_DIR%\swresample-5.dll" "%OUTPUT_DIR%\" >nul 2>&1
echo FFmpeg DLLs copied.

REM ===== Build-output self check: Web wall modules MUST be bundled =====
REM The v4.1.0 web wall modules are imported via try/except.
REM If Nuitka silently skips them, HAS_WEB_WALL becomes False at runtime,
REM the /wall feature disappears with no error shown to the user.
REM So verify the artifacts here and fail the build if any is missing.
set "MISSING="
dir /b /s "%OUTPUT_DIR%\timer_web_state.*"  >nul 2>&1 || set "MISSING=%MISSING% timer_web_state"
dir /b /s "%OUTPUT_DIR%\timer_web_page.*"   >nul 2>&1 || set "MISSING=%MISSING% timer_web_page"
dir /b /s "%OUTPUT_DIR%\timer_web_server.*" >nul 2>&1 || set "MISSING=%MISSING% timer_web_server"

if defined MISSING (
    echo.
    echo [ERROR] Web wall modules missing from build output:%MISSING%
    echo         This makes the /wall feature silently disappear at runtime.
    echo         Check --include-module args, or confirm the 3 .py files sit next to SimpleTimer.py.
    echo.
    exit /b 1
)
echo [OK] Web wall modules bundled: timer_web_state / timer_web_page / timer_web_server
