"""Load / save specs, JSON Schema export, and the version-migration hook."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from .schema import SCHEMA_VERSION, Spec

# A migration takes the raw dict of version X and returns the raw dict of the next version.
# Register with @migration("1.0.0") ... it must set data["schema_version"] to the new version.
Migration = Callable[[dict], dict]
_MIGRATIONS: dict[str, Migration] = {}


def migration(from_version: str) -> Callable[[Migration], Migration]:
    def deco(fn: Migration) -> Migration:
        _MIGRATIONS[from_version] = fn
        return fn

    return deco


def migrate(data: dict) -> dict:
    """Upgrade a raw spec dict to SCHEMA_VERSION by chaining registered migrations."""
    seen: set[str] = set()
    version = str(data.get("schema_version", "0.0.0"))
    while version != SCHEMA_VERSION:
        if version in seen:
            raise ValueError(f"migration loop at schema_version {version}")
        seen.add(version)
        fn = _MIGRATIONS.get(version)
        if fn is None:
            raise ValueError(
                f"spec schema_version {version} is not supported (current {SCHEMA_VERSION}) "
                "and no migration is registered for it"
            )
        data = fn(dict(data))
        version = str(data.get("schema_version"))
    return data


@migration("1.0.0")
def _from_1_0_0(data: dict) -> dict:
    """1.1.0 only adds the provenance method "estimate"; 1.0.0 data is valid as is."""
    data["schema_version"] = "1.1.0"
    return data


@migration("0.9.0")
def _from_0_9_0(data: dict) -> dict:
    """Example/early-draft format: `tread` was a bare list of lugs. Kept as a worked example."""
    tread = data.get("tread")
    if isinstance(tread, list):
        data["tread"] = {"lugs": tread}
    data["schema_version"] = "1.0.0"
    return data


def to_json(spec: Spec, *, indent: int = 2) -> str:
    return spec.model_dump_json(indent=indent)


def from_json(text: str) -> Spec:
    return Spec.model_validate(migrate(json.loads(text)))


def save_spec(spec: Spec, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_json(spec), encoding="utf-8")
    return path


def load_spec(path: str | Path) -> Spec:
    return from_json(Path(path).read_text(encoding="utf-8"))


def json_schema() -> dict:
    schema = Spec.model_json_schema()
    schema["$id"] = f"https://sole2cad.local/schema/spec-{SCHEMA_VERSION}.json"
    schema["title"] = f"sole2cad spec {SCHEMA_VERSION}"
    return schema


def write_json_schema(path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json_schema(), indent=2), encoding="utf-8")
    return path
