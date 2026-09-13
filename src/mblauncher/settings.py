"""Per-user JSON settings for the launcher and the server manager."""
import copy
import json
import os
import sys


def config_dir():
    """MB_LAUNCHER_HOME, else the platform's per-user config folder."""
    env = os.environ.get("MB_LAUNCHER_HOME")
    if env:
        return env
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or home, "MoonBreakers")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "MoonBreakers")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "moonbreakers")


def merge(defaults, data):
    """defaults overlaid with data, recursing into dicts; unknown keys in data are kept."""
    out = copy.deepcopy(defaults)
    for key, value in (data or {}).items():
        if isinstance(out.get(key), dict) and isinstance(value, dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def load(name, defaults, path=None):
    path = path or os.path.join(config_dir(), name)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return copy.deepcopy(defaults)
    except (OSError, ValueError):
        try:                                   # keep the broken file for the user, start fresh
            os.replace(path, path + ".bad")
        except OSError:
            pass
        return copy.deepcopy(defaults)
    return merge(defaults, data)


def save(name, data, path=None):
    path = path or os.path.join(config_dir(), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)
    return path
