"""Exercise the built ComfyUI ROCm runtime before downloading model weights."""
import io
import os

import torch

if not torch.version.hip or not torch.cuda.is_available():
    raise SystemExit("The ComfyUI ROCm runtime cannot access an AMD GPU")
# A small allocation and real kernel launch detect more than device enumeration.
for index in range(torch.cuda.device_count()):
    device = f"cuda:{index}"
    x = torch.ones((32, 32), device=device)
    result = x @ x
    torch.cuda.synchronize(index)
    if not torch.all(result == 32).item():
        raise SystemExit(f"GPU computation failed on {device}")
    print(f"GPU compute OK: {torch.cuda.get_device_name(index)} (HIP {torch.version.hip})")
    del x, result

if os.environ.get('WAN_VIDEO') == 'on':
    # SaveVideo uses PyAV. An in-memory MP4 round trip checks the image's codec build.
    import av
    encoded = io.BytesIO()
    with av.open(encoded, mode='w', format='mp4') as output:
        stream = output.add_stream('libx264', rate=24)
        stream.width = stream.height = 32
        stream.pix_fmt = 'yuv420p'
        for packet in stream.encode(av.VideoFrame(32, 32, 'yuv420p')):
            output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    encoded.seek(0)
    with av.open(encoded) as video:
        if sum(1 for frame in video.decode(video=0)) != 1:
            raise SystemExit('ComfyUI could not decode the generated MP4 test frame.')
    print('ComfyUI MP4/H.264 encoding and decoding OK')
