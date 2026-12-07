"""The files of a recipe in an index laid out as conan-center-index is.

``recipes/<name>/config.yml`` says which folder has the recipe of each version, and each
folder's ``conandata.yml`` says where each version's sources are. Other entries, such as the
patches that the index's maintainers add, are kept as they are.
"""

import hashlib
import re
import urllib.request
from collections.abc import Mapping
from typing import Any

import yaml

from cxy.core.errors import CxyError


def config(text: str | None, version: str, folder: str) -> str:
    """config.yml, with a version's folder set."""
    data = _load(text, "config.yml")
    versions = _versions(data, "versions", "config.yml")
    data["versions"] = _with(versions, version, {"folder": folder})
    return _dump(data)


def folder_versions(text: str | None, folder: str) -> list[str]:
    """The versions whose recipe is in a folder, as config.yml says."""
    versions = _versions(_load(text, "config.yml"), "versions", "config.yml")
    return [
        v
        for v, entry in versions.items()
        if isinstance(entry, dict) and entry.get("folder") == folder
    ]


def conandata(text: str | None, version: str, url: str, sha256: str) -> str:
    """conandata.yml, with where a version's sources are."""
    data = _load(text, "conandata.yml")
    sources = _versions(data, "sources", "conandata.yml")
    data["sources"] = _with(sources, version, {"url": url, "sha256": sha256})
    return _dump(data)


def sha256(url: str) -> str:
    """The SHA-256 of what a URL serves."""
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            while chunk := response.read(1 << 16):
                digest.update(chunk)
    except (OSError, ValueError) as error:
        raise CxyError(f"could not download {url}: {error}") from error
    return digest.hexdigest()


def _load(text: str | None, name: str) -> dict[str, Any]:
    if text is None:
        return {}
    try:
        # Every value as a string, so that versions such as 1.10 are not read as numbers.
        data = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError as error:
        raise CxyError(f"cannot read {name}: {error}") from error
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise CxyError(f"{name} must be a mapping")
    return data


def _versions(data: Mapping[str, Any], key: str, name: str) -> dict[str, Any]:
    versions = data.get(key) or {}
    if not isinstance(versions, dict):
        raise CxyError(f"{key} in {name} must be a mapping of versions")
    return versions


def _with(versions: Mapping[str, Any], version: str, entry: Any) -> dict[str, Any]:
    """The versions with one set: a new one first, as the newest are, an old one in place."""
    if version in versions:
        return {v: entry if v == version else e for v, e in versions.items()}
    return {version: entry, **versions}


# Words that YAML reads as something other than a string.
_SPECIAL = {"true", "false", "yes", "no", "on", "off", "y", "n", "null"}


class _Dumper(yaml.SafeDumper):
    """Quotes strings other than plain words, as conan-center-index's files quote versions
    and URLs."""


def _string(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    plain = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", value) and value.lower() not in _SPECIAL
    style = None if plain else '"'
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _string)


def _dump(data: Mapping[str, Any]) -> str:
    return yaml.dump(dict(data), Dumper=_Dumper, sort_keys=False, default_flow_style=False)
