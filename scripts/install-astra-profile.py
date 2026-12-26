#!/usr/bin/env python3
"""Opt-in, local installation of the Astra and Mistral profile. No login, discovery or session changes."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "profiles/astra"
sys.path.insert(0, str(ROOT / "src"))
from freehand import connections, session
from freehand.runtime import auth, osutil, providers


def merge(settings, preset, prefix=""):
    """Overlay profile leaves, preserving e.g. other models and compaction overrides."""
    for key, value in preset.items():
        if isinstance(value, dict):
            if settings.get(key) is None:
                settings[key] = {}
            if not isinstance(settings[key], dict):
                raise ValueError(f"Expected an object at {prefix}{key}")
            yield from merge(settings[key], value, f"{prefix}{key}.")
        elif value != settings.get(key) or type(value) is not type(settings.get(key)):
            settings[key] = value
            yield f"{prefix}{key} = {value}"


def check_connection(data):
    if (data.get("provider", providers.RESPONSES) != providers.RESPONSES or data.get("gateway")
            or str(data.get("api_base") or auth.RESOURCE).rstrip("/") != auth.RESOURCE):
        raise ValueError("Select the OpenAI Responses connection before installing the Astra profile.")


def migrate_budget(data):
    # Earlier versions of this profile put Astra's three budgets at the root. An overlay alone would
    # leave them there forever. Don't erase a person's own cross-model fallback or other overrides.
    previous = {"threshold_tokens": 220000, "reserve_tokens": 32768, "keep_recent_tokens": 50000}
    compaction = data.get("compaction") or {}
    astra = (data.get("model_options") or {}).get("gpt-6.3-astra", {})
    if (data.get("model") == "gpt-6.3-astra" and astra.get("context_window") == 272000
            and astra.get("reasoning_effort") == "max" and compaction.get("enabled")
            and "openai-responses/gpt-6.3-astra" not in compaction.get("model_overrides", {})
            and all(compaction.get(k) == v for k, v in previous.items())):
        for key in previous:
            del compaction[key]
        yield "Remove the old global 220000-token budget before applying model-specific budgets"


def add_mistral(profiles, preset):
    # A connection ID or display name alone is not permission to change the endpoint or key variable.
    matches = connections.matching_ids(profiles, preset["config"])
    if len(matches) > 1:
        raise ValueError("Multiple matching Mistral connections. Choose a single profile before installing.")
    if not matches:
        if "mistral" in profiles:
            raise ValueError("The mistral connection ID is already in use for a different service or credential.")
        if len(profiles) >= 100:
            raise ValueError("At most 100 connections may be saved. No room for Mistral.")
        config = connections.validate(preset["config"])
        profiles["mistral"] = preset
        yield f"Add Mistral connection ({config['api_key_env']}; default model {config['model']})"
        return
    # Keep an existing name, default model, authentication method and discovery preference.
    profile = profiles[matches[0]]
    options = {"model_options": preset["config"]["model_options"]}
    yield from merge(profile["config"], options, "Mistral.")
    connections.validate(profile["config"])
    if profile.get("models"):
        models = connections.clean_models(profile["models"])
        missing = [model for model in preset["models"] if model not in models]
        if missing:
            profile["models"] = connections.clean_models(models + missing)
            yield f"Add {', '.join(missing)} to saved Mistral models"


def plan(home, fast):
    config = home / "config.json"
    roles = sorted((PROFILE / "agents").glob("*.md"))
    files = {home / "AGENTS.md": ROOT / "docs/AGENTS.global.md"}
    files.update({home / "agents" / role.name: role for role in roles})
    for path in (home / "agents", config, *files):
        if osutil.is_link(path):
            raise ValueError(f"Not replacing a linked path: {path}")
    original = config.read_bytes() if config.exists() else None
    data = session.read_settings_file(config)
    check_connection(data)
    cid = data.get("active_connection")
    if cid:
        profiles = data.get("connections")
        if not (isinstance(cid, str) and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict)
                and isinstance(profiles[cid].get("config"), dict)):
            raise ValueError("Invalid active connection. Repair it before installing.")
        active = profiles[cid]["config"]
        check_connection(active)
        # Freehand mirrors the top-level connection settings on its next write. Don't silently discard
        # per-model settings that exist only in a stale or manually edited mirror.
        options = active.get("model_options")
        if options is not None and options != data.get("model_options", {}):
            raise ValueError("Reconcile model_options in the active connection and top-level config before installing.")
    preset = session.read_settings_file(PROFILE / "config.json")
    if fast is not None:
        # A connection-wide tier would also send a billable request on other Responses models.
        preset["model_options"]["gpt-6.3-astra"]["service_tier"] = "priority" if fast else "default"
    mistral = preset.pop("connections")["mistral"]
    changes = list(migrate_budget(data))
    changes.extend(merge(data, preset))
    # Validate saved profiles and give a flat OpenAI configuration a named home for switching back.
    named = connections.materialize(data)
    if not cid:
        data = named
        changes.append("Keep the existing OpenAI settings as the active connection")
    else:
        for key in ("model", "model_options"):
            if active.get(key) != data[key]:
                active[key] = data[key]
                changes.append(f"active connection: {key}")
    changes.extend(add_mistral(data["connections"], mistral))
    for path, source in files.items():
        old = path.read_bytes() if path.exists() else None
        new = source.read_bytes()
        if old != new:
            yield path, old, new
    if changes:
        for change in changes:
            print(f"  {change}")
        new = (json.dumps(data, indent=1, ensure_ascii=False, allow_nan=False) + "\n").encode()
        yield config, original, new


def write(path, content):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(content)
            out.close()
            osutil.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def install(home, dry_run, fast):
    updates = list(plan(home, fast))  # validate everything before changing any file
    for path, old, _ in updates:
        print("Create" if old is None else "Replace", path)
    if not updates:
        print("Astra profile is up to date.")
        return
    if dry_run:
        print("Preview only. Existing files will be backed up before replacement.")
        return
    if any(old is not None for _, old, _ in updates):
        backup = Path(tempfile.mkdtemp(prefix="astra-backup-", dir=home))
        print("Backup:", backup)
        for path, old, _ in updates:
            if old is not None:
                write(backup / path.relative_to(home), old)
    for path, old, new in updates:
        if osutil.is_link(path.parent) or osutil.is_link(path) or (path.read_bytes() if path.exists() else None) != old:
            raise ValueError(f"Changed during installation: {path}. Check the file before retrying.")
        write(path, new)
    print("Installed. Start a new session to use the profile.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="preview without writing to the Freehand home")
    parser.add_argument("--fast", action=argparse.BooleanOptionalAction,
                        help="request Fast (preset; higher usage) or Standard for Astra only")
    args = parser.parse_args()
    home = Path(os.environ.get("FREEHAND_HOME") or Path.home() / ".freehand").resolve()
    try:
        if args.dry_run:
            install(home, True, args.fast)
        else:
            if osutil.is_link(home / "config.lock"):
                raise ValueError("Refusing to use a linked config.lock.")
            with session._settings_lock():
                install(home, False, args.fast)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
