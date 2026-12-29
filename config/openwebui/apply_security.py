"""Apply stack security policy and synchronize managed credentials at startup."""
import os

GROUP_MARKER = "ai-stack-terminal-access-v1"
SECURITY_KEY = "ai_stack.security_defaults_v1"


async def terminal_grants(groups, group_form, owner_id):
    name = os.environ.get("OPEN_TERMINAL_ACCESS_GROUP", "Terminal-Zugriff").strip()
    if not name:
        raise ValueError("OPEN_TERMINAL_ACCESS_GROUP must not be empty")
    group = await groups.get_group_by_name(name)
    if group is not None and (group.data or {}).get("ai_stack_managed_by") != GROUP_MARKER:
        raise RuntimeError("Terminal group name is already in use; choose a distinct OPEN_TERMINAL_ACCESS_GROUP")
    if group is None:
        group = await groups.insert_new_group(owner_id, group_form(
            name=name,
            description="Members may execute commands in their personal AI Stack terminal. Add only trusted users.",
            permissions={}, data={"ai_stack_managed_by": GROUP_MARKER, "config": {"share": False}},
        ))
    if group is None:
        raise RuntimeError("Failed to create terminal access group")
    return [{"principal_type": "group", "principal_id": group.id, "permission": "read"}]


async def connection_settings(config):
    """Remove the retired CPU endpoint without moving keys or options between providers."""
    paiton = "http://paiton:8000/v1"
    old_chat = "http://llama-cpp:8000/v1"
    retired = "http://llama-cpp-small:8000/v1"
    key = os.environ["OPENAI_API_KEYS"]
    if os.environ["OPENAI_API_BASE_URLS"] != paiton or not key.strip() or ";" in key:
        raise ValueError("Expected one managed Paiton endpoint and one nonempty API key")

    previous = await config.get("openai.api_base_urls") or []
    previous_keys = await config.get("openai.api_keys") or []
    options = await config.get("openai.api_configs") or {}
    if not isinstance(previous, list) or not isinstance(previous_keys, list) or not isinstance(options, dict):
        raise ValueError("Review the saved OpenAI provider lists and connection options")
    urls, keys, indices = [], [], {}
    for index, url in enumerate(previous):
        if url.rstrip("/") == retired:
            continue
        indices[str(index)] = str(len(urls))
        if url.rstrip("/") in (old_chat, paiton):
            urls.append(paiton)
            keys.append(key)
        else:
            urls.append(url)
            keys.append(previous_keys[index] if index < len(previous_keys) else "")
    if paiton not in urls:
        urls.append(paiton)
        keys.append(key)

    # WebUI accepts both numeric indices and endpoint URLs as option keys.
    # Rebuild from the original indices so a removed entry cannot donate its
    # access restrictions or headers to the provider that follows it.
    updated = {}
    for name, value in options.items():
        if name.rstrip("/") == retired:
            continue
        if name.isdecimal():
            if name not in indices and int(name) < len(previous):
                continue
            if name not in indices and int(name) < len(urls):
                raise ValueError("Review orphaned OpenAI provider settings before adding Paiton")
            name = indices.get(name, name)
        elif name.rstrip("/") in (old_chat, paiton):
            name = paiton
        if name in updated and updated[name] != value:
            raise ValueError("Conflicting OpenAI provider settings for the same endpoint")
        updated[name] = value
    changes = {"openai.api_base_urls": urls, "openai.api_keys": keys}
    if options != updated:
        changes["openai.api_configs"] = updated
    return changes


async def apply_security(config, users, groups, group_form):
    """Return None while awaiting signup, otherwise whether cached settings changed."""
    updates = await connection_settings(config)
    # The former direct SearXNG URL no longer has a network path from WebUI.
    search_key = "web.search.searxng_query_url"
    if await config.get(search_key) == "http://searxng:8080/search?q=<query>&format=json":
        updates[search_key] = os.environ["SEARXNG_QUERY_URL"]
    owner = await users.get_first_user()
    if owner is not None:
        if owner.role != "admin":
            raise RuntimeError("First user must be an administrator")
        if os.environ.get("CLOSE_SIGNUP_AFTER_BOOTSTRAP", "true").lower() == "true":
            updates["ui.enable_signup"] = False
        if not await config.get(SECURITY_KEY):
            updates["auth.jwt_expiry"] = os.environ.get("JWT_EXPIRES_IN", "4h")
            updates["ui.default_user_role"] = "pending"
    changes = {key: value for key, value in updates.items() if await config.get(key) != value}
    if changes:
        await config.upsert(changes)
    for key, value in updates.items():
        if await config.get(key) != value:
            raise RuntimeError(f"Failed to save security setting {key}; safe to retry")
    if owner is not None:
        # Verify the terminal policy before recording a successful migration.
        from apply_open_terminal import save_connection
        grants = await terminal_grants(groups, group_form, owner.id)
        terminal_changed = await save_connection(config, grants)
        if not await config.get(SECURITY_KEY):
            await config.upsert({SECURITY_KEY: True})
            if not await config.get(SECURITY_KEY):
                raise RuntimeError("Could not verify security migration completion")
        return bool(changes) or terminal_changed
    return None
