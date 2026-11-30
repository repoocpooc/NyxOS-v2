# nyx_gpu — on-device GPU / local LLM workspace (Galaxy Fold 8, Adreno 840)

bin/      gpu wrapper: `gpu <cmd>` gives one command access to the GPU driver
drivers/  cl_copy.sh: re-copies Qualcomm OpenCL libs (re-run after system updates)
tests/    gpu_smoke: Vulkan smoke test + benchmark, OpenCL probe
models/   GGUF model files (not tracked)
logs/     benchmark/run output (not tracked)
archive/  copies of files before they are changed

Rules:
- GPU driver path is set per command via `gpu`, never globally.
- Servers bind to 127.0.0.1 only (llama-server default). Never 0.0.0.0.
- Archive before editing: cp file archive/<name>_<timestamp>
- Models only from known sources; record source + checksum in models/SOURCES.md
lib/      nyx_llm.py: shared LLM entry point (ask/ask_json/stream/Session). Tests: test_nyx_llm.py
