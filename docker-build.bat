@echo off
rem Build and tag the two tier images (hosting plan §2).
rem   kucatoo-code:slim — Micro/Basic (no torch, ~600-800 MB)
rem   kucatoo-code:full — Plus/Pro + the operator's own instance (~2.5-3 GB)
rem Push:  docker push kucatoo-code:slim && docker push kucatoo-code:full
cd /d "%~dp0"
echo Building kucatoo-code:slim ...
docker build --build-arg BUILD=slim -t kucatoo-code:slim .
if errorlevel 1 exit /b 1
echo Building kucatoo-code:full ...
docker build --build-arg BUILD=full -t kucatoo-code:full .
if errorlevel 1 exit /b 1
echo Done. Push: docker push kucatoo-code:slim ^&^& docker push kucatoo-code:full
