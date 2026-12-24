#!/usr/bin/env python3
"""Opt-in, local installation of the personal Astra profile. No login, discovery or session changes."""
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
from freehand import session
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


def plan(home):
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
    changes = list(merge(data, preset))
    if cid:
        for key in ("model", "model_options"):
            if active.get(key) != data[key]:
                active[key] = data[key]
                changes.append(f"active connection: {key}")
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


def install(home, dry_run):
    updates = list(plan(home))  # validate everything before changing any file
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
    args = parser.parse_args()
    home = Path(os.environ.get("FREEHAND_HOME") or Path.home() / ".freehand").resolve()
    try:
        if args.dry_run:
            install(home, True)
        else:
            if osutil.is_link(home / "config.lock"):
                raise ValueError("Refusing to use a linked config.lock.")
            with session._settings_lock():
                install(home, False)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
