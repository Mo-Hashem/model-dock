@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUNBUFFERED=1"
echo Starting Model Dock demo: vLLM OpenAI Demo
python "%~dp0..\..\demo\fake_model_server.py" --name "vLLM OpenAI Demo" --model "vllm-demo-4b" --host 127.0.0.1 --port 8090 --load-seconds 3.5 --gpu-mb 5120
