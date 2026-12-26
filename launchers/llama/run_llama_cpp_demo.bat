@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUNBUFFERED=1"
echo Starting Model Dock demo: Llama.cpp Demo 8B
python "%~dp0..\..\demo\fake_model_server.py" --name "Llama.cpp Demo 8B" --model "llama-demo-8b" --host 0.0.0.0 --port 8089 --load-seconds 4 --gpu-mb 7168
