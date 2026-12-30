"""Resolve a pinned upstream Muse launcher into an offline Compose override."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from compose_settings import read_settings

REPO = "https://github.com/Eliovp-BV/paiton-vllm-plugin.git"
QWEN = "ghcr.io/eliovp/paiton-vllm-plugin:qwen-image21-mxfp4-rdna4-v1.1.0"
ENV = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/root")}
MAX_IMAGES = 8
CHAT_IDLE_SECONDS = 3600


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
    if not re.fullmatch("[0-9a-f]{40}", values["PAITON_REF"]):
        raise ValueError("Specify a reviewed 40-character upstream commit with --paiton-ref")
    if values["AMD_VISIBLE_DEVICES"] not in ("0", "all"):
        raise ValueError("Paiton supports AMD_VISIBLE_DEVICES=0 or all on a single R9700")
    if values["PAITON_HANDOFF"] not in ("sleep", "restart"):
        raise ValueError("PAITON_HANDOFF must be sleep or restart")
    for key in ("PAITON_START_SECONDS", "PAITON_DRAIN_SECONDS", "PAITON_IMAGE_SECONDS"):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", values.get(key, "")) or int(values[key]) > 86400:
            raise ValueError(f"{key} must be an integer from 1 to 86400 seconds")
    for key in ("PAITON_FREE_MIB", "PAITON_CONTEXT", "PAITON_PARALLEL"):
        if not re.fullmatch(r"[1-9][0-9]*", values[key]):
            raise ValueError(f"{key} must be a positive integer")
    minimum = 29440 if profile == "original" else 25600
    if not minimum <= int(values["PAITON_FREE_MIB"]) < 32768:
        raise ValueError(f"PAITON_FREE_MIB must be {minimum} to 32767 MiB for profile {profile}")
    if values["PAITON_VISION"] not in ("true", "false") or values["PAITON_WEIGHTS"] not in ("3bit-r2", "4bit-r2"):
        raise ValueError("Use PAITON_VISION=true|false and PAITON_WEIGHTS=3bit-r2|4bit-r2")
    limit = 524288 if values["PAITON_VISION"] == "true" else 1048576
    if int(values["PAITON_CONTEXT"]) > limit:
        raise ValueError(f"PAITON_CONTEXT must be 1..{limit}")
    if values["ROCM_GFX_TARGETS"] != "gfx1201":
        raise ValueError("Paiton requires one R9700 (gfx1201)")
    if values["IMAGE_SIZE"] not in ("1024x1024", "2048x2048") or values.get("IMAGE_EDIT_SIZE", "1024x1024") != "1024x1024":
        raise ValueError("Paiton requires 1024x1024 or 2048x2048 generation and 1024x1024 edits")


def parse_launch(text, cache):
    """Import only model-specific parameters. Ignore upstream host networking and privileges."""
    commands = re.findall(r"(?:^|\s)docker\s+run\s+([^\n]+)", text.replace("\\\n", " "))
    if len(commands) != 1:
        raise ValueError("Expected one docker run command from the pinned Muse --dry-run")
    args = shlex.split(commands[0])
    volumes, environment, entrypoint = [], {}, None
    while args and args[0].startswith("-"):
        flag, equal, value = args.pop(0).partition("=")
        if flag in ("--rm", "-i", "-t", "-it", "--init", "-d", "--detach", "--interactive", "--tty"):
            continue
        if not equal:
            if not args:
                raise ValueError(f"Missing value for Muse launcher flag {flag}")
            value = args.pop(0)
        if flag == "--mount":
            fields = dict(part.partition("=")[::2] for part in value.split(","))
            if fields.get("type") != "bind" or fields.keys() - {
                "type", "source", "src", "target", "dst", "destination", "readonly", "ro"
            }:
                raise ValueError("Unsupported Muse mount. Expected a cache bind mount")
            source = fields.get("src") or fields.get("source")
            target = fields.get("dst") or fields.get("destination") or fields.get("target")
            if not source or not target:
                raise ValueError("Missing Muse mount source or target")
            flag = "-v"
            value = f"{source}:{target}" + (":ro" if "readonly" in fields or "ro" in fields else "")
        if flag in ("--volume", "-v"):
            source, target, *options = value.split(":")
            if (not Path(source).is_absolute() or not Path(source).resolve().is_relative_to(cache.resolve())
                    or not target.startswith("/") or options not in ([], ["ro"], ["rw"])):
                raise ValueError("Muse launcher requires an unexpected mount outside its prepared cache")
            if not Path(source).exists():
                if options == ["ro"]:
                    raise ValueError("Expected read-only Muse files in the prepared cache")
                Path(source).mkdir(parents=True, exist_ok=True)
            volumes.append(value)
        elif flag in ("--env", "-e"):
            name, sep, val = value.partition("=")
            if not sep or not re.fullmatch("[A-Z_][A-Z_0-9]*", name) or re.search("KEY|TOKEN$|SECRET|PASSWORD", name):
                raise ValueError(f"Unsupported Muse environment key: {name}")
            environment[name] = val
        elif flag == "--entrypoint":
            entrypoint = [value]
        elif flag not in ("--device", "--group-add", "--ipc", "--shm-size", "--security-opt",
                          "--cap-add", "--name", "--ulimit", "-p", "--publish", "--pull", "--network",
                          "--runtime", "--gpus", "--label", "--stop-timeout"):
            raise ValueError(f"Unsupported Muse launcher flag {flag}; review the pinned revision")
    if not args or not volumes or not re.fullmatch(r"ghcr.io/eliovp(?:-bv)?/[a-zA-Z0-9._:@/-]+", args[0]):
        raise ValueError("Expected an ElioVP GHCR image and prepared Muse cache mounts")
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
    environment.update(PAITON_COMMAND=json.dumps(command), PAITON_FREE_MIB=values["PAITON_FREE_MIB"],
                       HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONUNBUFFERED="1",
                       AMD_VISIBLE_DEVICES=values["AMD_VISIBLE_DEVICES"])
    volumes.extend([f"{root}/config/paiton:/opt/ai-paiton:ro", "paiton-gpu:/run/ai-gpu"])
    service = dict(image=info["Id"], network_mode="none", restart="unless-stopped", init=True,
                   runtime="amd", shm_size=values["PAITON_SHM_SIZE"], volumes=volumes,
                   entrypoint=["python3", f"/opt/ai-paiton/{role}.py"], command=[],
                   environment=environment,
                   labels={"ai-stack.paiton.image": image})
    if role == "chat":
        volumes.append("paiton-api:/run/ai-api")
        service["healthcheck"] = {
            "test": ["CMD", "python3", "/opt/ai-paiton/health.py"],
            "interval": "15s", "timeout": "5s", "retries": 8,
            "start_period": f"{int(values['PAITON_START_SECONDS']) * 2 + 90}s"}
        service["secrets"] = ["paiton_api_key"]
        environment["PAITON_HANDOFF"] = values["PAITON_HANDOFF"]
        service["labels"]["ai-stack.paiton.ref"] = values["PAITON_REF"]
    else:
        service["healthcheck"] = {
            "test": ["CMD", "python3", "/opt/ai-paiton/health.py"],
            "interval": "15s", "timeout": "5s", "retries": 4}
        volumes.append("paiton-image-api:/run/ai-api")
        environment["PAITON_IMAGE_PROFILE"] = values["PAITON_IMAGE_PROFILE"]
        # Docker resolves the value by name from the client environment.
        env = download_env(values)
        auth = ["--env", "HF_TOKEN"] if "HF_TOKEN" in env else []
        subprocess.run(["docker", "run", "--rm", "--pull", "never", *auth, "-v", volumes[0],
                        info["Id"], "--model", values["PAITON_IMAGE_PROFILE"], "--download-only"],
                       check=True, env=env)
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


def prepare(root, values):
    validate(values)
    profile = values["PAITON_IMAGE_PROFILE"]
    cache = root / "data/paiton"
    muse = cache / "muse"
    muse.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        git = ["git", "-C", directory]
        for action in (["init", "-q"], ["fetch", "--depth=1", REPO, values["PAITON_REF"]],
                       ["checkout", "--detach", "FETCH_HEAD"]):
            subprocess.run(git + action, check=True, env=ENV)
        if output(*git, "rev-parse", "HEAD") != values["PAITON_REF"]:
            raise ValueError("Paiton checkout did not match PAITON_REF")
        launcher = ["bash", "models/Muse-Glimmer-1.5-30B/run-muse-glimmer.sh",
                    "--cache", str(muse), "--weights", values["PAITON_WEIGHTS"],
                    "--max-model-len", values["PAITON_CONTEXT"], "--max-num-seqs", values["PAITON_PARALLEL"]]
        if values["PAITON_VISION"] == "true":
            launcher.append("--vision")
        subprocess.run(launcher + ["--download-only"], check=True, env=download_env(values), cwd=directory)
        plan = subprocess.check_output(launcher + ["--offline", "--dry-run"], cwd=directory,
                                       text=True, env=ENV, stderr=subprocess.STDOUT)
        chat = worker(root, *parse_launch(plan, muse), "chat", values)
    qwen = cache / "image"
    qwen.mkdir(exist_ok=True)
    image = worker(root, QWEN, ["--model", profile, "--offline"], None,
                   [f"{qwen}:/cache"], {}, "image", values)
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
