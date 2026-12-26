Model Dock demo launchers
==========================

Every matching run*.bat here starts demo/fake_model_server.py, a harmless fake
model server that logs its fake loading progress and answers /health and
/v1/models. Replace these files with your real launchers, or point the root
folder in Settings at the folder that holds them.

Files in this folder tree:
- run_chat_demo.bat ............... depth 0, http://<host>:8088
- llama/run_llama_cpp_demo.bat ..... depth 1, http://<host>:8089
- vllm/run_vllm_openai_demo.bat ... depth 1, loopback only (127.0.0.1:8090)
- images/flux/run_flux_image_demo.bat  depth 2, http://<host>:8091
- deep/level1/level2/level3/run_too_deep.bat  depth 4, hidden at the default
  scan depth of 3; raise the folder depth to 4 to see it
- helper_notes.bat ................ ignored (no "run" in the filename)
