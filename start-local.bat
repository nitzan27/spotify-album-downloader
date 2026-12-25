@echo off
rem Runs the web app on this computer. Downloads then use your home connection,
rem which YouTube rarely challenges, so no cookies.txt is needed.
cd /d "%~dp0"

for %%P in (python npm ffmpeg) do (
  where %%P >nul 2>nul || (echo Please install %%P and make sure it is on your PATH, then run this again.& goto :failed)
)
if not exist .env (echo Missing .env file with your Spotify credentials - see README.md.& goto :failed)

if not exist .venv\Scripts\python.exe (python -m venv .venv || goto :failed)
echo Updating...
.venv\Scripts\python -m pip install --quiet --upgrade -r requirements.txt || goto :failed

pushd web\frontend
call npm ci --no-audit --no-fund --loglevel=error || (popd & goto :failed)
call npm run build --silent || (popd & goto :failed)
popd

echo.
echo Open http://127.0.0.1:8000 - close this window to stop.
start "" /b cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:8000"
.venv\Scripts\python -m uvicorn web.app:app --host 127.0.0.1 --port 8000 --workers 1

:failed
echo.
pause
