"""Load the versioned Stickman Engine scene JSON Schema (standard library only)."""
import json
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("scene.schema.json")


def load_scene_schema():
    """Return the schema as a dictionary; raise a clear error if it is unavailable or malformed."""
    try:
        with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
            schema = json.load(handle)
    except OSError as exc:
        raise RuntimeError("Stickman scene schema file could not be read") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("Stickman scene schema is not valid JSON") from exc

    if not isinstance(schema, dict):
        raise RuntimeError("Stickman scene schema root must be a JSON object")
    if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
        raise RuntimeError("Stickman scene schema must use JSON Schema Draft 2020-12")
    if schema.get("properties", {}).get("schema_version", {}).get("const") != SCHEMA_VERSION:
        raise RuntimeError("Stickman scene schema version does not match the loader")
    return schema
