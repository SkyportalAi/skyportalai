@echo off
rem Starts the skyportalai MCP server with uv. A machine without a uv that works gets one just for this plugin.
rem "--prepare [data folder]" downloads what the server needs, prints "ready" and leaves.
rem stdout carries the MCP messages, so this script only speaks on stderr. macOS and Linux use skyportalai-mcp.
setlocal EnableExtensions DisableDelayedExpansion
rem cmd.exe looks for programs in the current folder first, and that folder is whatever project is open.
set "NoDefaultCurrentDirectoryInExePath=1"
set "system=%SystemRoot%\System32"

rem uv sees these variables too, so no name starts with UV_.
set "release=0.13.15"
set "releases=https://github.com/astral-sh/uv/releases/download"

set "mode=%~1"
set "data=%~2"
if not defined data set "data=%CLAUDE_PLUGIN_DATA%"
if defined data set "data=%data:/=\%"
for /f "usebackq tokens=1,2 delims=:, " %%A in ("%~dp0..\.claude-plugin\plugin.json") do (
  if "%%~A"=="version" set "version=%%~B"
)

set "uv="
for %%I in (uv.exe) do set "found=%%~$PATH:I"
rem Reading the help proves that it runs and knows these options: old versions and broken shims don't. Only the probe
rem has --python-preference: it came with uv 0.2.22, the first version that downloads the right Python.
set "probe=tool run --no-build --python-preference managed --python 3 --from x --help"
for %%P in (
  "%found%"
  "%USERPROFILE%\.local\bin\uv.exe"
  "%USERPROFILE%\.cargo\bin\uv.exe"
  "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"
) do if not defined uv if exist %%P %%P %probe% >nul 2>&1 && set "uv=%%~P"
if defined uv goto start

set "uv=%data%\uv-%release%\uv.exe"
if not exist "%uv%" call :fetch || exit /b 1
rem Everything stays in the plugin's folder, which Claude Code deletes with the plugin.
set "UV_CACHE_DIR=%data%\cache"
set "UV_PYTHON_INSTALL_DIR=%data%\python"
set "UV_TOOL_DIR=%data%\tools"
set "UV_PYTHON_PREFERENCE=only-managed"

:start
rem --no-build installs wheels only, so no compiler is needed: for a package without a wheel for this machine, uv
rem takes an older version that has one.
rem The upper limit keeps a new Python out until the packages the server uses support it.
set server=tool run --no-build --python ">=3.11,<3.15" --from "skyportalai[mcp]==%version%" skyportalai-mcp
if "%mode%"=="--prepare" goto prepare
"%uv%" %server%
exit /b %errorlevel%

:prepare
"%uv%" %server% <nul
if not "%errorlevel%"=="0" exit /b %errorlevel%
echo ready
exit /b 0

:fetch
set "build=x86_64-pc-windows-msvc"
set "sha256=acd56d3aa1f34368c52f7f5d3230abdf3e17f43247c396c0096821f5219b5c6c"
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "build=aarch64-pc-windows-msvc"
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "sha256=3992b7145b046670430ef0b7797c6df30072f934c944cc3cd0ef67630eef2055"
>&2 echo skyportalai: downloading uv %release%
set "problem=cannot write to the plugin's data folder"
if not defined data goto give_up
rem Two sessions that start in the same second get the same random number, hence the second number. The data folder is
rem made first: when mkdir has to make both, it also succeeds for a folder that another session has just made.
mkdir "%data%" 2>nul
set "slot=%data%\fetch.%RANDOM%"
set "new="
for /l %%N in (1,1,9) do if not defined new mkdir "%slot%.%%N" 2>nul && set "new=%slot%.%%N"
if not defined new goto give_up
set "problem=could not download uv"
rem Claude Code stops waiting after 30 s, so a connection that stalls has to fail sooner.
"%system%\curl.exe" -fsSL --connect-timeout 8 --speed-limit 10000 --speed-time 5 --retry 1 ^
  -o "%new%\uv.zip" "%releases%/%release%/uv-%build%.zip" || goto fetched
set "problem=the uv download does not match its checksum"
"%system%\certutil.exe" -hashfile "%new%\uv.zip" SHA256 | "%system%\findstr.exe" /i /x "%sha256%" >nul || goto fetched
set "problem=could not unpack uv"
"%system%\tar.exe" -xf "%new%\uv.zip" -C "%new%" uv.exe || goto fetched
mkdir "%data%\uv-%release%" 2>nul
move /y "%new%\uv.exe" "%uv%" >nul
:fetched
rmdir /s /q "%new%" 2>nul
rem Looking for the file, not at how the download went: another session may have put it there meanwhile.
if not exist "%uv%" goto give_up
for /d %%D in ("%data%\fetch.*" "%data%\uv-*") do if /i not "%%~nxD"=="uv-%release%" rmdir /s /q "%%~D" 2>nul
exit /b 0

:give_up
>&2 echo skyportalai: %problem%
>&2 echo skyportalai: To install uv yourself: https://docs.astral.sh/uv/getting-started/installation/
exit /b 1
