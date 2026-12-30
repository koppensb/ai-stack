"""Resolve one Paiton revision and prepare offline chat and image workers."""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from compose_settings import read_settings

REPO = "https://github.com/Eliovp-BV/paiton-vllm-plugin.git"
REGISTRY = "ghcr.io/eliovp/paiton-vllm-plugin"
IMAGE_PREFIX = REGISTRY + ":qwen-image21-mxfp4-rdna4-"
IMAGE_MODEL = "qwen-image-2.1"
VERSION = r"v[0-9]+\.[0-9]+\.[0-9]+"
ENV = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/root")}
MAX_IMAGES = 8
CHAT_IDLE_SECONDS = 3600


@dataclass(frozen=True)
class ChatModel:
    launcher: str
    cache: str
    backend: str
    context_limits: dict[str, int]


CHAT_MODELS = {
    "muse-glimmer-1.5-30b": ChatModel("models/Muse-Glimmer-1.5-30B/run-muse-glimmer.sh",
                                     "muse", "glimmer", {"3bit-r2": 1048576, "4bit-r2": 1048576}),
    "qwen4-35b-a3b": ChatModel("models/Qwen4-35B-A3B/run-qwen4-35b.sh",
                               "qwen4-35b", "qwen4", {"3bit": 499712, "4bit": 262144}),
}


def output(*args):
    return subprocess.check_output(args, text=True, env=ENV).strip()


def download_env(values):
    """Limit the Compose-resolved Hub credential to the download subprocess."""
    token = values.get("HF_TOKEN")
    return {**ENV, "HF_TOKEN": token} if token else ENV


def validate(values):
    profile = values["PAITON_IMAGE_PROFILE"]
    if profile not in ("turbo", "original"):
        raise ValueError("PAITON_IMAGE_PROFILE must be turbo or original")
    if values["PAITON_REF"] != "latest" and not re.fullmatch("[0-9a-f]{40}", values["PAITON_REF"]):
        raise ValueError("PAITON_REF must be latest or a full lowercase commit SHA")
    if values["PAITON_IMAGE_MODEL"] != IMAGE_MODEL:
        raise ValueError(f"Only PAITON_IMAGE_MODEL={IMAGE_MODEL} supports the installed image API")
    if values["PAITON_IMAGE_VERSION"] != "latest" and not re.fullmatch(VERSION, values["PAITON_IMAGE_VERSION"]):
        raise ValueError("PAITON_IMAGE_VERSION must be latest or vMAJOR.MINOR.PATCH")
    model = CHAT_MODELS.get(values["PAITON_CHAT_MODEL"])
    if model is None:
        raise ValueError(f"PAITON_CHAT_MODEL must be one of {', '.join(CHAT_MODELS)}")
    if values["AMD_VISIBLE_DEVICES"] not in ("0", "all"):
        raise ValueError("Paiton supports AMD_VISIBLE_DEVICES=0 or all on a single R9700")
    if values["PAITON_HANDOFF"] not in ("sleep", "restart"):
        raise ValueError("PAITON_HANDOFF must be sleep or restart")
    for key in ("PAITON_START_SECONDS", "PAITON_DRAIN_SECONDS", "PAITON_IMAGE_SECONDS"):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", values.get(key, "")) or int(values[key]) > 86400:
            raise ValueError(f"{key} must be an integer from 1 to 86400 seconds")
    for key in ("PAITON_FREE_MIB", "PAITON_CHAT_CONTEXT", "PAITON_CHAT_PARALLEL"):
        if not re.fullmatch(r"[1-9][0-9]*", values[key]):
            raise ValueError(f"{key} must be a positive integer")
    minimum = 29440 if profile == "original" else 25600
    if not minimum <= int(values["PAITON_FREE_MIB"]) < 32768:
        raise ValueError(f"PAITON_FREE_MIB must be {minimum} to 32767 MiB for profile {profile}")
    if values["PAITON_CHAT_VISION"] not in ("true", "false"):
        raise ValueError("PAITON_CHAT_VISION must be true or false")
    weights = values["PAITON_CHAT_WEIGHTS"]
    if weights not in model.context_limits:
        raise ValueError(f"PAITON_CHAT_WEIGHTS for {model.backend} must be one of {', '.join(model.context_limits)}")
    limit = model.context_limits[weights]
    if values["PAITON_CHAT_VISION"] == "true":
        limit = min(limit, 524288)
    minimum = 4096 if model.backend == "qwen4" else 1
    if not minimum <= int(values["PAITON_CHAT_CONTEXT"]) <= limit:
        raise ValueError(f"PAITON_CHAT_CONTEXT for {model.backend} {weights} must be {minimum}..{limit}")
    if model.backend == "qwen4" and not 4 <= int(values["PAITON_CHAT_PARALLEL"]) <= 16:
        raise ValueError("Qwen4 requires PAITON_CHAT_PARALLEL=4..16")
    if values["ROCM_GFX_TARGETS"] != "gfx1201":
        raise ValueError("Paiton requires one R9700 (gfx1201)")
    if values["IMAGE_SIZE"] not in ("1024x1024", "2048x2048") or values.get("IMAGE_EDIT_SIZE", "1024x1024") != "1024x1024":
        raise ValueError("Paiton requires 1024x1024 or 2048x2048 generation and 1024x1024 edits")


def parse_launch(text, cache, preview=None):
    """Import only model-specific parameters. Ignore upstream host networking and privileges."""
    commands = re.findall(r"(?:^|\s)docker\s+run\s+([^\n]+)", text.replace("\\\n", " "))
    if len(commands) != 1:
        raise ValueError("Expected one docker run command from the selected chat --dry-run")
    args = shlex.split(commands[0])
    volumes, environment, entrypoint = [], {}, None
    while args and args[0].startswith("-"):
        flag, equal, value = args.pop(0).partition("=")
        if flag in ("--rm", "-i", "-t", "-it", "--init", "-d", "--detach", "--interactive", "--tty"):
            continue
        if not equal:
            if not args:
                raise ValueError(f"Missing value for chat launcher flag {flag}")
            value = args.pop(0)
        if flag == "--mount":
            fields = dict(part.partition("=")[::2] for part in value.split(","))
            if fields.get("type") != "bind" or fields.keys() - {
                "type", "source", "src", "target", "dst", "destination", "readonly", "ro"
            }:
                raise ValueError("Unsupported chat mount. Expected a cache bind mount")
            source = fields.get("src") or fields.get("source")
            target = fields.get("dst") or fields.get("destination") or fields.get("target")
            if not source or not target:
                raise ValueError("Missing chat mount source or target")
            flag = "-v"
            value = f"{source}:{target}" + (":ro" if "readonly" in fields or "ro" in fields else "")
        if flag in ("--volume", "-v"):
            source, target, *options = value.split(":")
            if preview is not None:
                if not Path(source).is_relative_to(preview):
                    raise ValueError("Unexpected host mount in the Paiton dry run")
                source = str(cache / Path(source).relative_to(preview))
                value = ":".join([source, target, *options])
            if (not Path(source).is_absolute() or not Path(source).resolve().is_relative_to(cache.resolve())
                    or not target.startswith("/") or options not in ([], ["ro"], ["rw"])):
                raise ValueError("Chat launcher requires an unexpected mount outside its prepared cache")
            if not Path(source).exists():
                if options == ["ro"]:
                    raise ValueError("Expected read-only chat files in the prepared cache")
                Path(source).mkdir(parents=True, exist_ok=True)
            volumes.append(value)
        elif flag in ("--env", "-e"):
            name, sep, val = value.partition("=")
            if not sep or not re.fullmatch("[A-Z_][A-Z_0-9]*", name) or re.search("KEY|TOKEN$|SECRET|PASSWORD", name):
                raise ValueError(f"Unsupported chat environment key: {name}")
            environment[name] = val
        elif flag == "--entrypoint":
            entrypoint = [value]
        elif flag not in ("--device", "--group-add", "--ipc", "--shm-size", "--security-opt",
                          "--cap-add", "--name", "--ulimit", "-p", "--publish", "--pull", "--network",
                          "--runtime", "--gpus", "--label", "--stop-timeout"):
            raise ValueError(f"Unsupported chat launcher flag {flag}; review the selected revision")
    if not args or not volumes or not re.fullmatch(
            re.escape(REGISTRY) + r"(?::[a-zA-Z0-9._-]+(?:@sha256:[0-9a-f]{64})?|@sha256:[0-9a-f]{64})", args[0]):
        raise ValueError("Expected an ElioVP GHCR image and prepared chat cache mounts")
    return args[0], args[1:], entrypoint, volumes, environment


def worker(root, image, args, entrypoint, volumes, environment, role, values):
    subprocess.run(["docker", "image", "pull", image], check=True, env=ENV)
    info = json.loads(output("docker", "image", "inspect", image))[0]
    if info["Architecture"] != "amd64" or info["Os"] != "linux":
        raise ValueError("Paiton requires Linux amd64 images")
    cfg = info["Config"]
    command = (entrypoint if entrypoint is not None else cfg.get("Entrypoint") or []) + (args or cfg.get("Cmd") or [])
    if not command:
        raise ValueError("Missing Paiton container command")
    # Download inside the same immutable image that will serve the model.
    # Only the model cache is mounted, with no Docker socket or GPU access.
    env = download_env(values)
    auth = ["--env", "HF_TOKEN"] if "HF_TOKEN" in env else []
    mounts = [item for volume in volumes for item in ("-v", volume)]
    download = [arg for arg in args if arg != "--offline"] + ["--download-only"]
    settings = [item for name, value in environment.items() for item in ("--env", f"{name}={value}")]
    override = ["--entrypoint", entrypoint[0]] if entrypoint else []
    subprocess.run(["docker", "run", "--rm", "--pull", "never", *auth, *settings, *mounts, *override,
                    info["Id"], *download], check=True, env=env)
    environment.update(PAITON_COMMAND=json.dumps(command), PAITON_FREE_MIB=values["PAITON_FREE_MIB"],
                       HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONUNBUFFERED="1",
                       AMD_VISIBLE_DEVICES=values["AMD_VISIBLE_DEVICES"])
    volumes.extend([f"{root}/config/paiton:/opt/ai-paiton:ro", "paiton-gpu:/run/ai-gpu"])
    service = dict(image=info["Id"], network_mode="none", restart="unless-stopped", init=True,
                   runtime="amd", shm_size=values["PAITON_SHM_SIZE"], volumes=volumes,
                   entrypoint=["python3", f"/opt/ai-paiton/{role}.py"], command=[],
                   environment=environment,
                   labels={"ai-stack.paiton.image": image})
    service["labels"]["ai-stack.paiton.model"] = values[f"PAITON_{role.upper()}_MODEL"]
    if role == "chat":
        environment["PAITON_BACKEND_MODEL"] = CHAT_MODELS[values["PAITON_CHAT_MODEL"]].backend
        volumes.append("paiton-api:/run/ai-api")
        service["healthcheck"] = {
            "test": ["CMD", "python3", "/opt/ai-paiton/health.py"],
            "interval": "15s", "timeout": "5s", "retries": 8,
            "start_period": f"{int(values['PAITON_START_SECONDS']) * 2 + 90}s"}
        service["secrets"] = ["paiton_api_key"]
        environment["PAITON_HANDOFF"] = values["PAITON_HANDOFF"]
    else:
        service["healthcheck"] = {
            "test": ["CMD", "python3", "/opt/ai-paiton/health.py"],
            "interval": "15s", "timeout": "5s", "retries": 4}
        volumes.append("paiton-image-api:/run/ai-api")
        environment["PAITON_IMAGE_PROFILE"] = values["PAITON_IMAGE_PROFILE"]
    return service


def configure_timeouts(services, values):
    """Budget one queued batch, a full render and a possible cold restart of Big."""
    start = int(values["PAITON_START_SECONDS"])
    drain = int(values["PAITON_DRAIN_SECONDS"])
    per_image = int(values["PAITON_IMAGE_SECONDS"])
    # Include upload parsing, VRAM checks, process teardown and scheduling slack.
    batch = drain + start + MAX_IMAGES * per_image + 120
    # A failed sleep-enabled launch can require a second launch without sleep.
    # An image may queue behind a yield and itself need to yield to Big.
    resume = 2 * start + 240
    queue = batch + resume
    image_wait = 2 * queue
    chat_wait = 2 * batch + resume
    chat_proxy = chat_wait + CHAT_IDLE_SECONDS + 60
    image_proxy = image_wait + 60
    services["paiton-chat"]["environment"].update(
        PAITON_START_SECONDS=str(start), PAITON_CHAT_WAIT_SECONDS=str(chat_wait),
        PAITON_CHAT_IDLE_SECONDS=str(CHAT_IDLE_SECONDS))
    services["paiton-image"]["environment"].update(
        PAITON_START_SECONDS=str(start), PAITON_DRAIN_SECONDS=str(drain),
        PAITON_IMAGE_SECONDS=str(per_image), PAITON_MAX_IMAGES=str(MAX_IMAGES),
        PAITON_QUEUE_SECONDS=str(queue), PAITON_RESUME_SECONDS=str(resume))
    for name, seconds in (("paiton", chat_proxy), ("paiton-images", image_proxy),
                          ("nginx", max(chat_proxy, image_proxy) + 60)):
        services[name]["environment"] = {"PAITON_PROXY_SECONDS": str(seconds)}


def fetch_revision(directory, requested):
    """Fetch once so both workers resolve against the same snapshot."""
    git = ["git", "-C", str(directory)]
    ref = "HEAD" if requested == "latest" else requested
    for action in (["init", "-q"], ["fetch", "--no-tags", "--depth=1", REPO, ref],
                   ["checkout", "--detach", "FETCH_HEAD"]):
        subprocess.run(git + action, check=True, env=ENV)
    commit = output(*git, "rev-parse", "HEAD")
    if not re.fullmatch("[0-9a-f]{40}", commit) or requested not in ("latest", commit):
        raise ValueError("Paiton checkout did not match the requested revision")
    print(f"Resolved Paiton {requested} to {commit}", flush=True)
    return commit


def image_reference(directory, version):
    """Read the model-specific RDNA4 tag as data. Never execute the image launcher."""
    if version != "latest":
        return IMAGE_PREFIX + version
    # Some releases construct the tag from shell variables. In that case the
    # model guide contains the exact equivalent standalone docker run command.
    for filename in ("serve-docker.sh", "README.md"):
        path = "models/Qwen-Image-2.1/" + filename
        source = output("git", "-C", str(directory), "show", "HEAD:" + path)
        versions = set(re.findall(re.escape(IMAGE_PREFIX) + "(" + VERSION + r")(?![a-zA-Z0-9._-])", source))
        if len(versions) == 1:
            return IMAGE_PREFIX + versions.pop()
        if versions:
            raise ValueError(f"Ambiguous Qwen Image RDNA4 versions in {path}. Set PAITON_IMAGE_VERSION explicitly.")
    raise ValueError("No compatible Qwen Image RDNA4 version in the selected Paiton revision")


def chat_plan(directory, cache, model, values):
    """Get launch arguments without giving a moving upstream script host privileges."""
    launcher = directory / model.launcher
    if not launcher.is_file() or not launcher.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"Missing Paiton launcher {model.launcher}")
    # PrivateTmp keeps the dry run away from real model data. Only the parsed
    # cache bind source is mapped back to the selected persistent cache.
    preview = Path("/tmp/paiton-preview")
    command = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
               "--working-directory=" + str(directory), "--property=DynamicUser=yes",
               "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
               "--property=ProtectHome=yes", "--property=PrivateNetwork=yes",
               "--property=PrivateTmp=yes", "--property=TemporaryFileSystem=/run:ro",
               "--property=RuntimeMaxSec=60", "--property=MemoryMax=512M",
               "--property=TasksMax=64", "--setenv=HOME=/tmp",
               "/bin/bash", model.launcher, "--cache", str(preview),
               "--weights", values["PAITON_CHAT_WEIGHTS"], "--max-model-len", values["PAITON_CHAT_CONTEXT"],
               "--max-num-seqs", values["PAITON_CHAT_PARALLEL"]]
    if values["PAITON_CHAT_VISION"] == "true":
        command.append("--vision")
    command.append("--dry-run")
    result = subprocess.run(command, env=ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"Paiton dry run failed for {model.launcher}. Check model options and systemd support.")
    plan = result.stdout + "\n" + result.stderr
    image, args, entrypoint, volumes, environment = parse_launch(plan, cache, preview)
    tag = image.removeprefix(REGISTRY + ":")
    if image.startswith(REGISTRY + ":") and not tag.startswith(values["PAITON_CHAT_MODEL"] + "-"):
        raise ValueError(f"Unexpected image tag from {model.launcher}")
    if "--offline" not in args:
        args.append("--offline")
    return image, args, entrypoint, volumes, environment


def prepare(root, values):
    validate(values)
    profile = values["PAITON_IMAGE_PROFILE"]
    model = CHAT_MODELS[values["PAITON_CHAT_MODEL"]]
    cache = root / "data/paiton"
    chat_cache = cache / model.cache
    chat_cache.mkdir(parents=True, exist_ok=True)
    # The unprivileged transient service cannot see the host's /tmp.
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        directory = Path(temporary)
        commit = fetch_revision(directory, values["PAITON_REF"])
        directory.chmod(0o755)
        image_ref = image_reference(directory, values["PAITON_IMAGE_VERSION"])
        plan = chat_plan(directory, chat_cache, model, values)
    print(f"Paiton chat image: {plan[0]}\nPaiton image generation: {image_ref}", flush=True)
    chat = worker(root, *plan, "chat", values)
    qwen = cache / "image"
    qwen.mkdir(exist_ok=True)
    image = worker(root, image_ref, ["--model", profile, "--offline"], None,
                   [f"{qwen}:/cache"], {}, "image", values)
    for service in (chat, image):
        service["labels"]["ai-stack.paiton.ref"] = commit
    services = {
        "paiton-chat": chat,
        "paiton-image": image,
        "paiton": {"depends_on": ["paiton-chat"]},
        "paiton-images": {"depends_on": ["paiton-image"]},
        "nginx": {},
    }
    configure_timeouts(services, values)
    # Preserve literal dollar signs in upstream command arguments during Compose interpolation.
    return json.dumps({"services": services}, indent=2).replace("$", "$$") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    root = parser.parse_args().root.resolve()
    values = read_settings(root / ".env")
    override = prepare(root, values)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as file:
        file.write(override)
    staging = Path(file.name)
    try:
        subprocess.run(["docker", "compose", "--env-file", str(root / ".env"), "-f", str(root / "docker-compose.yml"),
                        "-f", str(staging), "config", "--quiet"], env=ENV, check=True)
        staging.replace(root / "compose.gpu.yml")
    finally:
        staging.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
