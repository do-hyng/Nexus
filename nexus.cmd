@echo off
setlocal DisableDelayedExpansion
set "NEXUS_RUN="
if exist "%~dp0run.py" set "NEXUS_RUN=%~dp0run.py"
if not defined NEXUS_RUN if exist "%~dp0scripts\runtime\run.py" set "NEXUS_RUN=%~dp0scripts\runtime\run.py"
if not defined NEXUS_RUN if exist "%USERPROFILE%\.agents\skills\nexus\scripts\runtime\run.py" set "NEXUS_RUN=%USERPROFILE%\.agents\skills\nexus\scripts\runtime\run.py"
if not defined NEXUS_RUN goto :missing_run

if defined NEXUS_PYTHON goto :use_env_python
where python >nul 2>nul
if %ERRORLEVEL% equ 0 goto :use_python
where py >nul 2>nul
if %ERRORLEVEL% equ 0 goto :use_py
goto :missing_python

:use_env_python
"%NEXUS_PYTHON%" "%NEXUS_RUN%" %*
set "NEXUS_EXIT=%ERRORLEVEL%"
endlocal & exit /b %NEXUS_EXIT%

:use_python
python "%NEXUS_RUN%" %*
set "NEXUS_EXIT=%ERRORLEVEL%"
endlocal & exit /b %NEXUS_EXIT%

:use_py
py -3 "%NEXUS_RUN%" %*
set "NEXUS_EXIT=%ERRORLEVEL%"
endlocal & exit /b %NEXUS_EXIT%

:missing_run
>&2 echo [nexus] Runtime entrypoint run.py not found.
endlocal & exit /b 1

:missing_python
>&2 echo [nexus] Python 3 not found on PATH. Set NEXUS_PYTHON or install Python 3.
endlocal & exit /b 1
