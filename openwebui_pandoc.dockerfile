# syntax=docker/dockerfile:1.7
ARG OPENWEBUI_VERSION=latest
# Resolve the bundled executable independently of the WebUI image's Python packages.
FROM python:3.12-slim AS pandoc-wheel
RUN python -m pip install --no-cache-dir --no-deps --only-binary=:all: \
        --target /opt/ai-stack-pandoc pypandoc-binary==1.17 \
    && test -x /opt/ai-stack-pandoc/pypandoc/files/pandoc

FROM openwebui/open-webui:${OPENWEBUI_VERSION}
COPY --from=pandoc-wheel /opt/ai-stack-pandoc /opt/ai-stack-pandoc
ENV PYPANDOC_PANDOC=/opt/ai-stack-pandoc/pypandoc/files/pandoc

# Some base images omit the wrapper. In that case make the isolated wheel
# importable by the same Python interpreter that starts Open WebUI.
RUN python - <<'PY_WRAPPER'
from importlib.util import find_spec
from pathlib import Path
from sysconfig import get_path

if find_spec("pypandoc") is None:
    (Path(get_path("purelib")) / "ai-stack-pandoc.pth").write_text(
        "/opt/ai-stack-pandoc\n", encoding="utf-8"
    )
PY_WRAPPER

RUN python - <<'PY_VERIFY'
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import pypandoc

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    source = root / "probe.md"
    odt = root / "probe.odt"
    docx = root / "probe.docx"
    marker = "AI stack Pandoc conversion check"
    source.write_text(marker, encoding="utf-8")
    pypandoc.convert_file(str(source), "odt", format="markdown",
                          outputfile=str(odt), sandbox=True)
    pypandoc.convert_file(str(odt), "docx", format="odt",
                          outputfile=str(docx), sandbox=True)
    with ZipFile(docx) as archive:
        if "[Content_Types].xml" not in archive.namelist():
            raise RuntimeError("Pandoc produced a DOCX without content types")
    text = pypandoc.convert_file(str(docx), "plain", format="docx", sandbox=True)
    if marker not in text:
        raise RuntimeError("Pandoc did not preserve text in the ODT/DOCX round trip")
print(f"Verified sandboxed ODT/DOCX conversion with Pandoc {pypandoc.get_pandoc_version()}")
PY_VERIFY

# Open WebUI mixes unprefixed HTTP routes with /api/upload/image and /ws.
# Keep saved connection roots intact and adapt only the bundled ComfyUI server.
RUN python - <<'PY_COMFY_API'
from pathlib import Path
import re

backend = Path("/app/backend/open_webui")
adapter = backend / "utils/images/comfyui.py"
helper = '''

def _ai_stack_comfy_api(url):
    if url in ("http://comfyui:8188", "http://comfyui:8188/"):
        return "http://comfyui:8188/api"
    return url
'''

for path in (adapter, backend / "routers/images.py", backend / "routers/videos.py"):
    if path != adapter and not path.exists():
        continue
    source = path.read_text()
    seen = set()
    routes = {"object_info", "system_stats"}
    if path == adapter:
        routes.update({"prompt", "history", "view", "upload"})

    def prefix(match):
        base, api, route = match.groups()
        seen.add(route)
        if api or route not in routes or base.startswith("_ai_stack_comfy_api("):
            return match.group()
        return "{_ai_stack_comfy_api(" + base + ")}/" + route

    # Recognize both upstream URL forms, including builds already using /api.
    patched = re.sub(r"""(?<=f['"])\{([^{}\n]+)\}(/api)?/(\w+)(?=[/?'"])""", prefix, source)
    if path == adapter:
        for route in ("prompt", "history", "view"):
            if route not in seen:
                raise SystemExit(f"Unsupported Open WebUI ComfyUI adapter: check the /{route} URL in {path}")
    if patched != source:
        patched += helper
        compile(patched, str(path), "exec")
        path.write_text(patched)
PY_COMFY_API
