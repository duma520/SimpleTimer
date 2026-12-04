@echo off
setlocal

REM ===== SimpleTimer Nuitka build script (v4.1.4) =====
REM Pure ASCII only, CRLF line endings. cmd runs at code page 936;
REM non-ASCII bytes here get mangled or break parsing.

set "PYTHON_EXE=D:\Program Files\Python310\python.exe"
set "PYSIDE6_DIR=D:\Program Files\Python310\lib\site-packages\PySide6"
set "OUTPUT_DIR=build_output\SimpleTimer.dist"
set "TARGET_EXE=%OUTPUT_DIR%\SimpleTimer.exe"

REM ===== Step 0/4: pre-check running process =====
REM If an old SimpleTimer.exe is still running it holds a lock on the very
REM file we are about to link. The linker then fails with the unhelpful
REM "...SimpleTimer.exe: Access is denied." plus "FATAL: Failed unexpectedly
REM in Scons C backend compilation. Catch it here, before the long build.
echo === Step 0/4: pre-check ===
tasklist /FI "IMAGENAME eq SimpleTimer.exe" /FO CSV /NH 2>nul | findstr /I "SimpleTimer.exe" >nul 2>&1
if not errorlevel 1 (
    echo.
    echo [ERROR] SimpleTimer.exe is still running.
    echo         It locks the target file, so the link step would fail with
    echo         "Access is denied" only after a ~16 minute compile.
    echo         Close the running SimpleTimer window, then re-run this script.
    echo.
    tasklist /FI "IMAGENAME eq SimpleTimer.exe" /FO CSV /NH
    echo.
    exit /b 1
)
echo [OK] no running SimpleTimer.exe

REM ===== Step 1/4: build =====
REM NOTE: call the interpreter as "python -m nuitka" instead of the bare
REM "nuitka" wrapper. "nuitka" is nuitka.cmd; invoking another .cmd
REM without CALL hands control to it permanently, so every line after it
REM in this script would never run. That was the real bug: the FFmpeg
REM copy step and the self-check below were silently skipped.
echo === Step 1/4: Nuitka build ===
"%PYTHON_EXE%" -m nuitka --standalone ^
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
if errorlevel 1 (
    echo.
    echo [ERROR] Nuitka build failed. See the output above.
    exit /b 1
)

REM ===== Step 2/4: copy FFmpeg DLLs (required by QtMultimedia) =====
echo === Step 2/4: copy FFmpeg multimedia DLLs ===
copy /y "%PYSIDE6_DIR%\avcodec-61.dll"    "%OUTPUT_DIR%\" >nul 2>&1
copy /y "%PYSIDE6_DIR%\avformat-61.dll"   "%OUTPUT_DIR%\" >nul 2>&1
copy /y "%PYSIDE6_DIR%\avutil-59.dll"     "%OUTPUT_DIR%\" >nul 2>&1
copy /y "%PYSIDE6_DIR%\swresample-5.dll"  "%OUTPUT_DIR%\" >nul 2>&1

REM ===== Step 3/4: verify the build output =====
REM Two kinds of silent failure are guarded here:
REM   (a) the v4.1.0 web wall modules are imported via try/except, so if
REM       Nuitka skipped them HAS_WEB_WALL becomes False at runtime and
REM       /wall disappears with no error shown to the user.
REM   (b) missing FFmpeg DLLs break sound playback the same way.
REM
REM The web wall modules are compiled INTO the exe by --include-module,
REM so they never appear as separate files. Checking for files here is
REM wrong and always reports missing. Grep the exe for the module names.
echo === Step 3/4: verify build output ===
set "MISSING="
if not exist "%TARGET_EXE%" set "MISSING=%MISSING% SimpleTimer.exe"
if exist "%TARGET_EXE%" findstr /C:timer_web_state  "%TARGET_EXE%" >nul 2>&1 || set "MISSING=%MISSING% timer_web_state"
if exist "%TARGET_EXE%" findstr /C:timer_web_page   "%TARGET_EXE%" >nul 2>&1 || set "MISSING=%MISSING% timer_web_page"
if exist "%TARGET_EXE%" findstr /C:timer_web_server "%TARGET_EXE%" >nul 2>&1 || set "MISSING=%MISSING% timer_web_server"
if not exist "%OUTPUT_DIR%\avcodec-61.dll"   set "MISSING=%MISSING% avcodec-61.dll"
if not exist "%OUTPUT_DIR%\avformat-61.dll"  set "MISSING=%MISSING% avformat-61.dll"
if not exist "%OUTPUT_DIR%\avutil-59.dll"    set "MISSING=%MISSING% avutil-59.dll"
if not exist "%OUTPUT_DIR%\swresample-5.dll" set "MISSING=%MISSING% swresample-5.dll"

if defined MISSING (
    echo.
    echo [ERROR] Build output incomplete:%MISSING%
    echo         timer_web_* missing means /wall silently disappears at runtime.
    echo         Check the --include-module args, or confirm the 3 .py files
    echo         sit next to SimpleTimer.py.
    echo         *.dll missing means sound playback fails without any message.
    echo.
    exit /b 1
)

echo [OK] Build output verified: SimpleTimer.exe + 3 web wall modules + 4 FFmpeg DLLs
endlocal
exit /b 0
