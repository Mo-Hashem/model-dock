@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUNBUFFERED=1"
echo Starting Model Dock demo: Too Deep Demo
python "%~dp0..\..\..\..\..\..\demo\fake_model_server.py" --name "Too Deep Demo" --model "too-deep-demo" --host 0.0.0.0 --port 8092 --load-seconds 2 --gpu-mb 4096
