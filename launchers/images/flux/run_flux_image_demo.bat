@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUNBUFFERED=1"
echo Starting Model Dock demo: Flux Image Demo
python "%~dp0..\..\..\demo\fake_model_server.py" --name "Flux Image Demo" --model "flux-demo" --host 0.0.0.0 --port 8091 --load-seconds 2.5 --gpu-mb 9216
