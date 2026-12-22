@echo off
setlocal
cd /d "%~dp0"
pushd frontend
call npm ci || exit /b 1
call npm run build || exit /b 1
popd
python -m PyInstaller --clean --noconfirm build.spec || exit /b 1
echo Build completed in dist
