"""Read user policy only. A project cannot set the caller's preferences or permissions."""

from pathlib import Path
import sys


def section(name):
    path = Path.home() / ".config/rex-collab/config.toml"
    if not path.exists():
        return {}
    if sys.version_info < (3, 11):
        raise ValueError("User configuration requires Python 3.11+")
    import tomllib
    with path.open("rb") as stream:
        value = tomllib.load(stream).get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"Invalid [{name}] table")
    return value
