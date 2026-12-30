"""Exercise the selected Paiton ROCm runtime without loading weights."""
import os
import sys

import torch

sys.path.insert(0, "/opt/ai-paiton")
from gpu import free_mib

if "PAITON_IMAGE_PROFILE" in os.environ:
    import base64
    import io
    from PIL import Image
    from image import reference_png

    # Check the edit adapter with the exact Pillow build in the selected image.
    for source_format in ("WEBP", "PNG", "JPEG"):
        sample = io.BytesIO()
        Image.new("RGB", (4, 4)).save(sample, source_format)
        normalized = base64.b64decode(reference_png(sample.getvalue()), validate=True)
        if not normalized.startswith(b"\x89PNG\r\n\x1a\n"):
            raise SystemExit(f"Reference image conversion failed for {source_format}")

if not torch.version.hip or not torch.cuda.is_available():
    raise SystemExit("The selected ROCm runtime cannot access an AMD GPU")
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
