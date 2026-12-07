"""Serverless vLLM inference host on Modal for Base and Multi-LoRA TriageLens models."""

import os
import subprocess
import time
import urllib.request

import modal

MODEL_ID = os.environ.get("TRIAGELENS_MODEL_ID", "Qwen/Qwen2.5-Coder-7B-Instruct")
MODEL_REVISION = os.environ.get(
    "TRIAGELENS_MODEL_REVISION", "c03e6d358207e414f1eca0bb1891e29f1db0e242"
)
MAX_MODEL_LEN = int(os.environ.get("TRIAGELENS_MAX_MODEL_LEN", "32768"))
LORA_ENABLED = os.environ.get("TRIAGELENS_LORA_ENABLED", "false").lower() == "true"
DEV_MODE = os.environ.get("TRIAGELENS_DEV_MODE", "0")

app = modal.App("triagelens-vllm")

vllm_image = modal.Image.debian_slim(python_version="3.12").uv_pip_install("vllm==0.15.0")

hf_cache = modal.Volume.from_name("triagelens-hf-cache", create_if_missing=True)
lora_weights = modal.Volume.from_name("triagelens-lora-weights", create_if_missing=True)
vllm_secret = modal.Secret.from_name("triagelens-vllm-secret")


@app.function(
    image=vllm_image,
    gpu="L4",
    max_containers=1,
    scaledown_window=300,
    timeout=1800,
    env={
        "VLLM_SERVER_DEV_MODE": DEV_MODE,
        "TRIAGELENS_LORA_ENABLED": "true" if LORA_ENABLED else "false",
    },
    volumes={
        "/root/.cache/huggingface": hf_cache,
        "/weights": lora_weights,
    },
    secrets=[vllm_secret],
)
@modal.concurrent(max_inputs=32)
@modal.web_server(port=8000, startup_timeout=900)
def serve() -> None:
    lora_enabled = os.environ.get("TRIAGELENS_LORA_ENABLED", "false").lower() == "true"
    if lora_enabled:
        lora_weights.reload()
    cmd = [
        "vllm",
        "serve",
        MODEL_ID,
        "--revision",
        MODEL_REVISION,
        "--served-model-name",
        MODEL_ID,
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--dtype",
        "bfloat16",
        "--max-model-len",
        str(MAX_MODEL_LEN),
        "--enable-prefix-caching",
        "--gpu-memory-utilization",
        "0.90",
        "--api-key",
        os.environ["VLLM_API_KEY"],
    ]
    if lora_enabled:
        cmd.extend(
            [
                "--enable-lora",
                "--max-loras",
                "2",
                "--max-lora-rank",
                "32",
                "--lora-dtype",
                "bfloat16",
                "--lora-modules",
                "finder-lora=/weights/finder-lora",
                "verifier-lora=/weights/verifier-lora",
            ]
        )
    subprocess.Popen(cmd)
    deadline = time.monotonic() + 840
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2) as resp:
                if resp.status == 200:
                    hf_cache.commit()
                    return
        except Exception:
            time.sleep(2)
    raise RuntimeError("vLLM server failed to become healthy before timeout")
