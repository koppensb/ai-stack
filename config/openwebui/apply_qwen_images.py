"""Install the private Paiton image provider and synchronize managed WebUI settings."""
import asyncio
import hashlib
import json
import os
import sys

from apply_context_compaction import task_setting
from apply_openwebui_parameters import migrate_default_model, migrate_image_prompt_defaults, migrate_task_models
from apply_security import connection_settings
from start import TASK_PROMPTS, TASK_MODEL_PARAMS

PROVIDER_ID = "ai-stack-paiton-image"
URL = "http://paiton-images:8000/v1"
OLD_URL = "http://comfyui:8188"


# Canonical fingerprints for the four retired generation and edit templates.
# A customized graph may use the same loader, so its node names alone are insufficient.
BUNDLED_GRAPHS = {
    "f6b294db135096350e49169dcb10ea72365888dd9d2b4b69fd9b1cdec8b17480",
    "bf69984edabc2d3c3d30b2b11655a01fba9c0d279533ce3e6e3422fc12cea1aa",
    "09d44b58098aa1c945f75e5ef67a8c575cd3308eb0a4738b1680efd62972ef78",
    "dce41eca8f489a37d174a8223db3429ecefb29455b6a36192dab89f340d42faf",
}


def bundled_workflow(workflow):
    """Recognize managed templates regardless of JSON whitespace and key order."""
    if isinstance(workflow, str):
        try:
            workflow = json.loads(workflow)
        except ValueError:
            return False
    if not isinstance(workflow, dict):
        return False
    return hashlib.sha256(json.dumps(workflow, sort_keys=True).encode()).hexdigest() in BUNDLED_GRAPHS


async def retire_connections(config):
    updates = {}
    if await config.get("ai_stack.wan_video_v1"):
        saved = list(await config.get("videos.connections") or [])
        remaining = [entry for entry in saved if not (
            entry.get("id") in ("ai-stack-wan22-text", "ai-stack-wan22-image")
            and entry.get("type") == "comfyui" and entry.get("url") == OLD_URL
        )]
        if saved != remaining:
            updates["videos.connections"] = remaining
        if not remaining:
            updates["video_generation.enable"] = False
    for prefix in ("image_generation.comfyui", "images.edit.comfyui"):
        if (await config.get(prefix + ".base_url") == OLD_URL
                and bundled_workflow(await config.get(prefix + ".workflow"))):
            updates.update({prefix + ".base_url": "", prefix + ".nodes": [], prefix + ".workflow": ""})
    return updates


async def provider_settings(config, api):
    model = os.environ["IMAGE_GENERATION_MODEL"]
    if (model != os.environ["IMAGE_EDIT_MODEL"] or model not in ("paiton-qwen-turbo", "paiton-qwen-original")
            or os.environ["IMAGES_OPENAI_API_BASE_URL"] != URL or os.environ["IMAGES_EDIT_OPENAI_API_BASE_URL"] != URL):
        raise ValueError("Expected the same local Paiton model and URL for generation and editing")
    size, edit_size = os.environ["IMAGE_SIZE"], os.environ["IMAGE_EDIT_SIZE"]
    if api is None:
        # Older WebUI builds persist one engine per operation. Avoid forwarding any
        # previously configured third-party provider key to the local image worker.
        updates = {}
        for prefix, dimensions in (("image_generation", size), ("images.edit", edit_size)):
            updates.update({prefix + ".engine": "openai", prefix + ".model": model,
                            prefix + ".size": dimensions, prefix + ".openai.api_base_url": URL,
                            prefix + ".openai.api_key": ""})
        return updates

    key = api.IMAGE_CONNECTIONS_CONFIG_KEY
    saved = list(await config.get(key) or [])
    keep = []
    previous = None
    for entry in saved:
        settings = entry.get("config") or {}
        if entry.get("id") == PROVIDER_ID:
            if entry.get("type") != "openai" or entry.get("url") != URL:
                raise ValueError(f"Unrelated image connection uses {PROVIDER_ID}")
        elif not (entry.get("type") == "comfyui" and entry.get("url") == OLD_URL
                  and bundled_workflow(settings.get("workflow"))):
            keep.append(entry)
            continue
        if previous is not None and any(previous.get(k) != settings.get(k) for k in ("access_grants", "enable")):
            raise ValueError("Conflicting local image permissions. Review image connections before migration.")
        previous = settings
    options = dict(previous or {})
    for old in ("workflow", "nodes", "edit_workflow", "edit_nodes", "steps", "edit_steps"):
        options.pop(old, None)
    options.setdefault("enable", True)
    options.setdefault("access_grants", [])
    options.update(auth_type="none", model_ids=[model], size=size, edit_size=edit_size,
                   image_generation=True, image_edit=True)
    keep.append({"id": PROVIDER_ID, "name": "Paiton Qwen Image", "type": "openai", "url": URL,
                 "key": "", "config": options})
    ref = api.get_image_model_ref(PROVIDER_ID, model)
    return {key: keep, api.IMAGE_GENERATION_DEFAULT_MODEL_CONFIG_KEY: ref,
            api.IMAGE_EDIT_DEFAULT_MODEL_CONFIG_KEY: ref}


async def apply(config, api):
    updates = {
        await task_setting(config, "task.model.params"): TASK_MODEL_PARAMS,
        **{await task_setting(config, key): template for _, key, template in TASK_PROMPTS},
        "image_generation.enable": os.environ["ENABLE_IMAGE_GENERATION"].lower() == "true",
        "images.edit.enable": os.environ["ENABLE_IMAGE_EDIT"].lower() == "true",
        **await retire_connections(config),
        **await provider_settings(config, api),
        **await connection_settings(config),
    }
    await config.upsert(updates)
    for key, value in updates.items():
        if await config.get(key) != value:
            raise RuntimeError(f"Failed to persist {key}. Check Open WebUI configuration and retry.")
    await migrate_default_model(config)
    await migrate_task_models(config)
    await migrate_image_prompt_defaults(config)


async def main():
    sys.path.insert(0, "/app/backend")
    from open_webui.models.config import Config
    try:
        import open_webui.utils.images.connections as api
    except ModuleNotFoundError as error:
        if error.name != "open_webui.utils.images.connections":
            raise
        api = None
    await apply(Config, api)
    print("Paiton image generation and editing configured. Restart Open WebUI to refresh its settings.")


if __name__ == "__main__":
    asyncio.run(main())
