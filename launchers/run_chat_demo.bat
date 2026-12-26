@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUNBUFFERED=1"
echo Starting Model Dock demo: Chat Demo 7B
python "%~dp0..\demo\fake_model_server.py" --name "Chat Demo 7B" --model "chat-demo-7b" --host 0.0.0.0 --port 8088 --load-seconds 3 --gpu-mb 6144
