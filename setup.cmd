@echo off
rem Sets up everything inside this folder. Nothing is installed on drive C.
rem Run it once from a Command Prompt or PowerShell:   setup.cmd
setlocal
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
if /I "%ROOT:~0,2%"=="C:" (
  echo This folder is on drive C. Move it to another drive first, for example D:\sentry-claims-agent
  exit /b 1
)
call "%ROOT%\scripts\local-env.cmd"
if not exist "%TOOLS%\uv" (
  echo Downloading uv ^(the Python manager^) into %TOOLS%\uv ...
  powershell -NoProfile -Command "Invoke-WebRequest -Uri 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' -OutFile '%TOOLS%\uv.zip'; Expand-Archive -Force '%TOOLS%\uv.zip' '%TOOLS%\uv'; Remove-Item '%TOOLS%\uv.zip'"
  if errorlevel 1 ( echo Download failed. See README, step 2, to download uv by hand. & exit /b 1 )
)
set "UVEXE="
for /r "%TOOLS%\uv" %%F in (uv.exe) do if exist "%%F" set "UVEXE=%%F"
if not defined UVEXE ( echo Could not find uv.exe under %TOOLS%\uv. See README, step 2. & exit /b 1 )
echo Creating the Python 3.13 environment in %ROOT%\.venv ...
"%UVEXE%" venv "%ROOT%\.venv" --python 3.13
if errorlevel 1 exit /b 1
echo Installing packages ...
"%UVEXE%" pip install --python "%ROOT%\.venv\Scripts\python.exe" -r "%ROOT%\requirements.txt"
if errorlevel 1 exit /b 1
if not exist "%ROOT%\.env" copy "%ROOT%\.env.example" "%ROOT%\.env" >nul
echo.
echo Done. Next: open .env in Notepad and add your SENTRY_DSN and GEMINI_API_KEY.
echo Then try:  run.cmd test
endlocal
