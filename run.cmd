@echo off
rem Usage:
rem   run.cmd test                                  offline tests (no keys needed)
rem   run.cmd demo --version v3 --claim CLM-D03     triage one claim
rem   run.cmd evaluate --version v1 --set dev       score a release on the test set
rem   run.cmd report                                comparison table for the post
setlocal
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
call "%ROOT%\scripts\local-env.cmd"
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" ( echo Run setup.cmd first. & exit /b 1 )
cd /d "%ROOT%"
if /I "%~1"=="test" (
  "%PY%" -m pytest -q tests
) else (
  "%PY%" -m claims_agent.%*
)
endlocal
