"""Exercise the selected ComfyUI or Paiton ROCm runtime without loading weights."""
import io
import os

import torch

if not torch.version.hip or not torch.cuda.is_available():
    raise SystemExit("The selected ROCm runtime cannot access an AMD GPU")
if "PAITON_COMMAND" in os.environ:
    import sys
    sys.path.insert(0, "/opt/ai-paiton")
    from gpu import free_mib

    if torch.cuda.device_count() != 1 or "R9700" not in torch.cuda.get_device_name(0).upper():
        raise SystemExit("Paiton requires exactly one visible Radeon AI PRO R9700")
    print(f"DRM reports {free_mib()} MiB free before installation checks")
# A small allocation and real kernel launch detect more than device enumeration.
for index in range(torch.cuda.device_count()):
    device = f"cuda:{index}"
    properties = torch.cuda.get_device_properties(index)
    arch = getattr(properties, "gcnArchName", "unknown GPU target")
    print(f"Testing {device}: {properties.name} ({arch}), "
          f"PyTorch {torch.__version__}, HIP {torch.version.hip}", flush=True)
    x = torch.ones((32, 32), device=device)
    result = x @ x
    torch.cuda.synchronize(index)
    # Verify every product on the host. A GPU comparison or reduction here
    # would test additional kernels after the matrix multiplication succeeded.
    if not torch.all(result.cpu() == 32).item():
        raise SystemExit(f"GPU computation failed on {device}")
    print(f"GPU compute OK: {torch.cuda.get_device_name(index)} (HIP {torch.version.hip})")
    del x, result

if os.environ.get('WAN_VIDEO') == 'on':
    import sys
    sys.path.insert(0, '/opt/comfyui-bundled-nodes')
    from unsloth_wan.runtime import load_weights

    device = torch.device('cuda', torch.cuda.current_device())
    model = torch.nn.Sequential(torch.nn.Linear(8, 2, bias=False))
    weights = torch.ones((2, 8)).to(torch.float8_e4m3fn)
    scales = torch.tensor([[0.5], [2.0]])
    with torch.inference_mode():
        model = load_weights(model, [('0.weight', weights, scales)], device)
        actual = model(torch.ones((1, 8), dtype=torch.bfloat16, device=device))
        if actual.tolist() != [[4.0, 16.0]]:
            raise SystemExit('Wan FP8 weight conversion or BF16 GPU multiplication failed.')
    print('Wan FP8 weights, row scales and BF16 GPU multiplication OK')

    # Exercise the same encoder and MP4 stream copy used by the bundled workflows.
    import av
    from comfy_api.latest import Types
    from unsloth_wan.vaapi import WanCreateVideoVAAPI

    frames = torch.rand((8, 128, 128, 3), device=device)
    clip, = WanCreateVideoVAAPI().encode(frames, 24)
    saved = io.BytesIO()
    clip.save_to(saved, format=Types.VideoContainer.MP4, codec=Types.VideoCodec.AUTO)
    saved.seek(0)
    with av.open(saved) as video:
        stream = video.streams.video[0]
        if stream.codec_context.name != 'h264' or sum(1 for _ in video.decode(stream)) != len(frames):
            raise SystemExit('Wan H.264 VAAPI export did not produce the expected MP4 frames.')
    print('Wan H.264 VAAPI encoding and ComfyUI MP4 export OK')
