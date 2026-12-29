"""Resolve single-line deployment settings through Compose, without shell evaluation."""
import json
import os
from pathlib import Path
import re
import subprocess


def read_settings(*paths: Path):
    # config --environment emits unframed lines, even for multiline secrets.
    # Ask Compose to serialize the resolved assignments as JSON instead.
    names = set()
    command = ["docker", "compose"]
    for path in paths:
        command.extend(["--env-file", str(path)])
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
            if not match:
                raise ValueError(f"{path.name} line {number}: expected one NAME=value per line")
            value = match[2]
            if value.startswith(("'", '"')) and not re.fullmatch(
                    r"""('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*(?:#.*)?""", value):
                raise ValueError(f"{path.name} line {number}: expected a single-line quoted value")
            names.add(match[1])
    env = {name: "${" + name + "-}" for name in sorted(names)}
    # Compose versions differ in whether config re-escapes dollars for use
    # as a second Compose file. Probe the renderer without changing user keys.
    probe = "AI_STACK_DOLLAR_PROBE"
    while probe in names:
        probe += "_"
    env[probe] = "$$"
    document = {"services": {"bootstrap": {"image": "busybox", "environment": env}}}
    result = subprocess.run(command + ["-f", "-", "config", "--format", "json"],
                            input=json.dumps(document), text=True, capture_output=True,
                            env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/root")})
    if result.returncode:
        raise ValueError("Compose could not resolve the deployment settings. Check dotenv syntax and references.")
    values = json.loads(result.stdout)["services"]["bootstrap"].get("environment", {})
    dollar = values.pop(probe, None)
    if dollar not in ("$", "$$"):
        raise ValueError("Unsupported Compose dollar escaping")
    for name, value in values.items():
        if not isinstance(value, str) or any(c in value for c in "\r\n\x00"):
            raise ValueError(f"{name} must be a single-line string")
        values[name] = value.replace(dollar, "$")
    return values
