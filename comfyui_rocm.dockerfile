# syntax=docker/dockerfile:1.7

ARG ROCM_PYTORCH_IMAGE=rocm/pytorch:rocm10.2.0_ubuntu26.04_py3.14_pytorch_release_2.15.0
FROM ${ROCM_PYTORCH_IMAGE}

ARG DEBIAN_FRONTEND=noninteractive

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTORCH_ALLOC_CONF=expandable_segments:True

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        ffmpeg \
        git \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt

# The AMD base image already provides the matching ROCm builds of torch,
# torchvision and torchaudio. A normal requirements install keeps them instead
# of replacing them with incompatible wheels from PyPI.
# The installer passes a full commit; direct builds can also select a release tag.
ARG COMFYUI_REF=latest
RUN git clone --filter=blob:none https://github.com/Comfy-Org/ComfyUI.git \
        /opt/ComfyUI \
    && cd /opt/ComfyUI \
    && if [ "${COMFYUI_REF}" = latest ]; then \
        COMFYUI_REF="$(curl --fail --silent --show-error --location --retry 3 \
            https://api.github.com/repos/Comfy-Org/ComfyUI/releases/latest \
            | python3 -c 'import json, sys; tag = json.load(sys.stdin)["tag_name"]; assert isinstance(tag, str) and tag; print(tag)')"; \
       fi \
    && git checkout --detach "${COMFYUI_REF}" \
    && printf 'ComfyUI release: %s\n' "${COMFYUI_REF}" \
    && python3 -m pip install -r requirements.txt \
    && python3 -c "import torch; assert torch.version.hip, 'ROCm-enabled PyTorch is required'; print('PyTorch', torch.__version__, 'ROCm', torch.version.hip)"

# The leejet fork supports the qwen_image21 GGUF architecture.
# Keep bundled nodes outside the bind-mounted custom_nodes directory.
# Install dependencies at build time because ComfyUI has no runtime Internet access.
ARG COMFYUI_GGUF_REF=main
RUN git clone --filter=blob:none https://github.com/leejet/ComfyUI-GGUF.git \
        /opt/comfyui-bundled-nodes/ComfyUI-GGUF \
    && cd /opt/comfyui-bundled-nodes/ComfyUI-GGUF \
    && git checkout --detach "${COMFYUI_GGUF_REF}" \
    && python3 -c "from pathlib import Path; assert 'qwen_image21' in Path('loader.py').read_text(), 'Qwen Image 2.1 GGUF support required'" \
    && python3 -m pip install -r requirements.txt \
    && python3 -c "import gguf, torch; assert torch.version.hip, 'ROCm-enabled PyTorch is required'" \
    && printf 'bundled_nodes:\n  custom_nodes: /opt/comfyui-bundled-nodes\n' \
        > /opt/ComfyUI/extra_model_paths.yaml

# Keep ComfyUI's installed Transformers release in the Wan dependency solve:
# both libraries need a compatible huggingface-hub in this interpreter.
RUN python3 -c "from importlib.metadata import version; print(*(f'{p}=={version(p)}' for p in ('torch', 'torchvision', 'torchaudio', 'transformers')), sep='\n')" > /tmp/wan-constraints.txt
RUN python3 -m pip install -c /tmp/wan-constraints.txt transformers 'diffusers==0.43.0' accelerate ftfy sentencepiece protobuf
RUN python3 -c "from diffusers import WanPipeline, WanImageToVideoPipeline; from transformers import UMT5EncoderModel; import torch; assert torch.version.hip, 'ROCm-enabled PyTorch is required'"
COPY config/comfyui/unsloth_qwen_image.py /opt/comfyui-bundled-nodes/unsloth_qwen_image.py
COPY config/comfyui/unsloth_wan/ /opt/comfyui-bundled-nodes/unsloth_wan/

COPY config/comfyui/paiton_image.py /opt/comfyui-bundled-nodes/paiton_image.py
COPY config/paiton/gpu.py /opt/ComfyUI/ai_stack_gpu.py

WORKDIR /opt/ComfyUI

# Open WebUI resumes chat after the worker publishes completion. Release GPU
# allocations synchronously before that boundary, not via asynchronous /api/free.
# Keep this build-time patch guarded: an upstream worker change needs review.
ARG PAITON_MANAGED=0
RUN python3 - <<'PY_HANDOFF'
import ast
import os
import textwrap
from pathlib import Path

managed = os.environ.get("PAITON_MANAGED") == "1"

def completion_site(tree):
    """Recognize the serial worker and the async loop introduced in ComfyUI 0.48."""
    workers = {node.name: node for node in tree.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name in ("prompt_worker", "prompt_worker_loop")}
    if "prompt_worker" not in workers:
        raise SystemExit("Unsupported ComfyUI worker: prompt_worker was not found")
    sites = [(worker, node) for worker in workers.values() for node in ast.walk(worker)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr == "task_done" and isinstance(node.func.value, ast.Name)
             and node.func.value.id == "q"]
    if len(sites) != 1:
        raise SystemExit(f"Unsupported ComfyUI worker: expected one q.task_done call, found {len(sites)}")
    worker, call = sites[0]
    async_loop = worker.name == "prompt_worker_loop"
    if async_loop:
        handlers = [node for node in worker.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_prompt"]
        if (not isinstance(worker, ast.AsyncFunctionDef) or len(handlers) != 1
                or call not in ast.walk(handlers[0])
                or "e" not in [arg.arg for arg in worker.args.args]):
            raise SystemExit("Unsupported ComfyUI worker: expected run_prompt inside prompt_worker_loop")
    owner = "run" if async_loop else "e"
    fields = {node.attr for node in ast.walk(call) if isinstance(node, ast.Attribute)
              and isinstance(node.value, ast.Name) and node.value.id == owner}
    if not {"history_result", "success", "status_messages"} <= fields:
        raise SystemExit(f"Unsupported ComfyUI worker: expected completion results on {owner}")
    if not any(isinstance(node, ast.Expr) and node.value is call for node in ast.walk(worker)):
        raise SystemExit("Unsupported ComfyUI worker: expected standalone q.task_done")
    if not managed:
        return call.lineno - 1, async_loop, None
    method = "execute_async" if async_loop else "execute"
    calls = [node for node in ast.walk(worker) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == method
             and isinstance(node.func.value, ast.Name) and node.func.value.id == "e"]
    if len(calls) != 1 or calls[0].lineno >= call.lineno or calls[0].end_lineno != calls[0].lineno:
        raise SystemExit("Unsupported ComfyUI worker: expected one executor call before completion")
    return call.lineno - 1, async_loop, calls[0].lineno - 1


path = Path("main.py")
source = path.read_text()
anchor, async_loop, start = completion_site(ast.parse(source))
lines = source.splitlines(keepends=True)
indent = lines[anchor][:len(lines[anchor]) - len(lines[anchor].lstrip())]
cleanup = """\
handoff_started = time.perf_counter()
try:
    comfy.model_management.unload_all_models()
    e.reset()
    gc.collect()
    comfy.model_management.soft_empty_cache(force=True)
    logging.info("AI stack: ComfyUI VRAM released before completion (%.2fs)",
                 time.perf_counter() - handoff_started)
except Exception:
    logging.exception("AI stack: ComfyUI VRAM handoff failed; coordinator cleanup required")
"""
if async_loop:
    # execute_async removes the completed run before returning its separate results.
    # Resetting shared caches while another run is suspended would break that job.
    cleanup = "if not e.runs:\n" + textwrap.indent(cleanup, "    ")
else:
    # The serial executor owns the results itself and reset() can clear them.
    cleanup = """\
handoff_history = e.history_result
handoff_success = e.success
handoff_messages = e.status_messages
""" + cleanup + """\
finally:
    e.history_result = handoff_history
    e.success = handoff_success
    e.status_messages = handoff_messages
"""
marker = "# AI_STACK_VRAM_HANDOFF"
block = textwrap.indent(marker + "\n" + cleanup, indent)
# Hold the GPU through cleanup for every entry point, including native Wan jobs.
# Admission errors must still reach q.task_done and the waiting WebSocket.
if managed and not lines[start].startswith(indent + ("run = await e.execute_async(" if async_loop else "e.execute(")):
    raise SystemExit("Unsupported ComfyUI worker: unexpected executor call or indentation")
guard = """\
import ai_stack_gpu
import contextlib
with contextlib.ExitStack() as gpu_stack:
    try:
        gpu_stack.enter_context(ai_stack_gpu.workflow())
    except (OSError, RuntimeError) as error:
        logging.exception("GPU admission failed")
        detail = {"prompt_id": prompt_id, "exception_message": str(error),
                  "exception_type": type(error).__name__, "node_id": "", "node_type": "GPU",
                  "executed": [], "traceback": [], "current_inputs": {}, "current_outputs": []}
        server_instance.send_sync("execution_error", detail, item[3].get("client_id"))
"""
if async_loop:
    guard += """\
        from types import SimpleNamespace
        run = SimpleNamespace(history_result={}, success=False, status_messages=[("execution_error", detail)],
                              client_id=item[3].get("client_id"))
"""
else:
    guard += """\
        e.history_result, e.success, e.status_messages = {}, False, [("execution_error", detail)]
"""
guard += "    else:\n"
if managed:
    lines[start:anchor] = [textwrap.indent(guard, indent),
                           textwrap.indent("".join(lines[start:anchor]) + block, "        ")]
else:
    lines.insert(anchor, block)
patched = "".join(lines)
new_anchor, new_async, new_start = completion_site(ast.parse(patched))
if (patched.count(marker) != 1 or new_async != async_loop
        or (managed and not new_start < new_anchor)
        or (not managed and new_anchor != anchor + block.count("\n"))):
    raise SystemExit("VRAM handoff patch verification failed")
path.write_text(patched)
PY_HANDOFF

RUN python3 -c "from pathlib import Path; assert 'class TextEncodeQwenImage21' in Path('comfy_extras/nodes_qwen.py').read_text(), 'Update ComfyUI for Qwen Image 2.1 support'"

RUN mkdir -p input output user models custom_nodes

VOLUME ["/opt/ComfyUI/input", "/opt/ComfyUI/output", "/opt/ComfyUI/user", "/opt/ComfyUI/models", "/opt/ComfyUI/custom_nodes"]

EXPOSE 8188

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=10 \
    CMD curl -fsS http://127.0.0.1:8188/api/system_stats >/dev/null || exit 1

ENTRYPOINT ["python3", "main.py"]
CMD ["--listen", "0.0.0.0", "--port", "8188"]
