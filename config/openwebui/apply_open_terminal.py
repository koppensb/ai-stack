"""Merge the managed terminal into saved Open WebUI settings; restart afterwards."""
import asyncio
import os
import sys

CONNECTION_ID = "ai-stack-open-terminal"
TERMINAL_URL = "http://terminals:3000"
TEMPLATE_ID = "ai-stack-user"
SELECTOR_KEY = "ai_stack.coding_machine_selector"
TEMPLATE_PATH = "api/v1/terminals/templates"
TEMPLATE_OWNER = "ai-stack-user-workspace-v1"


def terminal_connection():
    key = os.environ["OPEN_TERMINAL_API_KEY"]
    if not key.strip():
        raise ValueError("OPEN_TERMINAL_API_KEY must not be empty")
    return {
        "id": CONNECTION_ID,
        "name": "Open Terminal",
        "url": TERMINAL_URL,
        "server_type": "orchestrator",
        "key": key,
        "auth_type": "bearer",
        "enabled": True,
        # Fail closed until the startup helper resolves the explicit access group.
        "config": {"access_grants": []},
    }


def grant_keys(rows):
    return {(row.principal_type, row.principal_id, row.permission) for row in rows}


async def provision_machine(connection, grants, request, store):
    """Provision the user-scoped template before publishing its WebUI selector."""
    from fastapi import HTTPException

    try:
        templates = await request(connection, TEMPLATE_PATH)
    except HTTPException as error:
        if error.status_code not in (404, 422):
            raise
        # Older pinned Terminals releases provide a policy API and support
        # direct discovery. Require positive identification before using it.
        status = await request(connection, "api/v1/status")
        if not isinstance(status, dict) or "policy_count" not in status:
            raise RuntimeError("Terminals did not report a supported template or policy API.") from error
        connection["server_type"] = "terminal"
        return connection["id"]

    template = next((row for row in templates if row["id"] == TEMPLATE_ID), None)
    if template is None:
        data = {"name": "Open Terminal", "scope": "user", "ai_stack_managed_by": TEMPLATE_OWNER}
        try:
            await request(connection, TEMPLATE_PATH, method="POST", body={"id": TEMPLATE_ID, "data": data})
        except HTTPException as create_error:
            if create_error.status_code != 409:
                raise
        template = await request(connection, f"{TEMPLATE_PATH}/{TEMPLATE_ID}")

    data = template.get("data") or {}
    if (template.get("id") != TEMPLATE_ID or data.get("scope") != "user"
            or data.get("ai_stack_managed_by") != TEMPLATE_OWNER):
        raise RuntimeError(f"Expected a stack-managed user-scoped terminal template at {TEMPLATE_ID}.")
    selector = f"template:{connection['id']}:{TEMPLATE_ID}"
    expected = {(g["principal_type"], g["principal_id"], g["permission"]) for g in grants}
    if grant_keys(await store.get_grants_by_resource("machine", selector)) != expected:
        await store.set_access_grants("machine", selector, grants)
        if grant_keys(await store.get_grants_by_resource("machine", selector)) != expected:
            raise RuntimeError("Could not verify the terminal template's group access.")
    return selector


async def connection_settings(config, grants):
    from open_webui import config as webui_config

    modern = hasattr(webui_config, "MACHINE_CONNECTIONS")
    key = "machines.connections" if modern else "terminal_server.connections"
    connections = list(await config.get(key) or [])
    managed = terminal_connection()
    urls = {TERMINAL_URL, "http://open-terminal:8000"}
    matches = [i for i, c in enumerate(connections) if c.get("id") == CONNECTION_ID
               or c.get("url", "").rstrip("/") in urls]
    if len(matches) > 1:
        raise RuntimeError("Multiple Open Terminal connections match the stack configuration.")
    if matches:
        index = matches[0]
        saved = connections[index]
        if saved.get("url", "").rstrip("/") not in urls:
            raise RuntimeError("The managed terminal ID is assigned to another server.")
        managed = {**saved, **managed, "id": saved.get("id") or CONNECTION_ID,
                   "name": saved.get("name", managed["name"]), "enabled": saved.get("enabled", True),
                   "config": dict(saved.get("config") or {})}
        connections[index] = managed
    else:
        connections.append(managed)
    managed["config"]["access_grants"] = grants
    selector = managed["id"]
    if modern:
        if managed["enabled"]:
            from open_webui.models.access_grants import AccessGrants
            from open_webui.utils.machines import server_request
            selector = await provision_machine(managed, grants, server_request, AccessGrants)
        else:
            selector = await config.get(SELECTOR_KEY) or f"template:{managed['id']}:{TEMPLATE_ID}"
    else:
        managed.pop("server_type", None)

    defaults = dict(await config.get("ui.default_interface_settings") or {})
    defaults["terminalFileDisplay"] = "inline"
    return {key: connections, SELECTOR_KEY: selector, "ui.default_interface_settings": defaults}


async def save_connection(config, grants):
    settings = await connection_settings(config, grants)
    await config.upsert(settings)
    for key, value in settings.items():
        if await config.get(key) != value:
            raise RuntimeError(f"Failed to save {key}; terminal setup is safe to retry.")


async def main():
    sys.path.insert(0, "/app/backend")
    from open_webui.models.config import Config
    from open_webui.models.users import Users
    from open_webui.models.groups import Groups, GroupForm
    from apply_security import terminal_grants
    owner = await Users.get_first_user()
    if owner is None:
        print("Terminal group setup deferred until the first administrator signs up.")
        return
    if owner.role != "admin":
        raise RuntimeError("First user must be an administrator")
    grants = await terminal_grants(Groups, GroupForm, owner.id)
    await save_connection(Config, grants)
    print("Open Terminal connection saved. Restart Open WebUI and refresh the browser.")


if __name__ == "__main__":
    asyncio.run(main())
