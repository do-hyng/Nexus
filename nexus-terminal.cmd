@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0nexus_terminal\__main__.py" goto :missing_app
if defined NEXUS_PYTHON goto :use_env_python
where python >nul 2>nul
if %ERRORLEVEL% equ 0 goto :use_python
where py >nul 2>nul
if %ERRORLEVEL% equ 0 goto :use_py
>&2 echo [nexus-terminal] Python 3.10+ not found on PATH. Install Python or set NEXUS_PYTHON.
endlocal & exit /b 1

:use_env_python
"%NEXUS_PYTHON%" "%~dp0nexus_terminal" %*
endlocal & exit /b %ERRORLEVEL%

:use_python
python "%~dp0nexus_terminal" %*
endlocal & exit /b %ERRORLEVEL%

:use_py
py -3 "%~dp0nexus_terminal" %*
endlocal & exit /b %ERRORLEVEL%

:missing_app
>&2 echo [nexus-terminal] nexus_terminal folder not found next to this file.
endlocal & exit /b 1
