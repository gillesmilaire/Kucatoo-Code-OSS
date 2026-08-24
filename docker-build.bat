@echo off
rem Build and tag the two tier images (hosting plan §2).
rem   kucatoo-code:slim — Micro/Basic (no torch, ~600-800 MB)
rem   kucatoo-code:full — Plus/Pro + the operator's own instance (~2.5-3 GB)
rem Push to the fly.io registry (after building):
rem   flyctl auth docker
rem   docker tag kucatoo-code:slim registry.fly.io/kucatoo-code:slim
rem   docker tag kucatoo-code:full registry.fly.io/kucatoo-code:full
rem   docker push registry.fly.io/kucatoo-code:slim
rem   docker push registry.fly.io/kucatoo-code:full
cd /d "%~dp0"
echo Building kucatoo-code:slim ...
docker build --build-arg BUILD=slim -t kucatoo-code:slim .
if errorlevel 1 exit /b 1
echo Building kucatoo-code:full ...
docker build --build-arg BUILD=full -t kucatoo-code:full .
if errorlevel 1 exit /b 1
echo Done building. Now tag + push to the fly.io registry:
echo   flyctl auth docker
echo   docker tag kucatoo-code:slim registry.fly.io/kucatoo-code:slim
echo   docker tag kucatoo-code:full registry.fly.io/kucatoo-code:full
echo   docker push registry.fly.io/kucatoo-code:slim
echo   docker push registry.fly.io/kucatoo-code:full
