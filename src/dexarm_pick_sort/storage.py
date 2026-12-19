"""JSON-backed settings persistence for DexArm Pick & Sort."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_config_path


@dataclass(frozen=True)
class Macro:
    id: str
    name: str
    code: str


@dataclass
class Settings:
    macros: list[Macro] = field(default_factory=list)
    device: str = ""
    baudrate: int = 115200


class SettingsStore:
    """Load and atomically save application settings as versioned JSON."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else user_config_path("dexarm-pick-sort") / "settings.json"

    def load(self) -> Settings:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Settings()
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"Could not read settings file {self.path}: {exc}") from exc

        try:
            data = json.loads(raw, object_pairs_hook=_unique_object)
        except (json.JSONDecodeError, _DuplicateKeyError) as exc:
            raise ValueError(f"Invalid settings JSON in {self.path}: {exc}") from exc

        return _decode_settings(data, self.path)

    def save(self, settings: Settings) -> None:
        data = _encode_settings(settings)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                temp_path = temp_file.name
                json.dump(data, temp_file, ensure_ascii=False, indent=2)
                temp_file.write("\n")
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.replace(temp_path, self.path)
        except OSError:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            raise


class _DuplicateKeyError(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError(f"duplicate field {key!r}")
        result[key] = value
    return result


def _decode_settings(data: Any, path: Path) -> Settings:
    if not isinstance(data, dict):
        raise ValueError(f"Invalid settings in {path}: root must be an object")
    _require_fields(data, {"version", "device", "baudrate", "macros"}, "settings", path)
    version = data["version"]
    if type(version) is not int:
        raise ValueError(f"Invalid settings in {path}: version must be an integer")
    if version != 1:
        raise ValueError(f"Unsupported settings version {version} in {path}")
    device = data["device"]
    if not isinstance(device, str):
        raise ValueError(f"Invalid settings in {path}: device must be a string")
    baudrate = data["baudrate"]
    if type(baudrate) is not int or baudrate <= 0:
        raise ValueError(f"Invalid settings in {path}: baudrate must be a positive integer")
    macros_data = data["macros"]
    if not isinstance(macros_data, list):
        raise ValueError(f"Invalid settings in {path}: macros must be an array")
    macros: list[Macro] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(macros_data):
        label = f"macro at index {index}"
        if not isinstance(item, dict):
            raise ValueError(f"Invalid settings in {path}: {label} must be an object")
        _require_fields(item, {"id", "name", "code"}, label, path)
        macro_id, name, code = item["id"], item["name"], item["code"]
        if not isinstance(macro_id, str) or not macro_id:
            raise ValueError(f"Invalid settings in {path}: {label} id must be a nonempty string")
        if macro_id in seen_ids:
            raise ValueError(f"Invalid settings in {path}: duplicate macro id {macro_id!r}")
        seen_ids.add(macro_id)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Invalid settings in {path}: {label} name must be nonempty")
        if not isinstance(code, str) or not code:
            raise ValueError(f"Invalid settings in {path}: {label} code must be a nonempty string")
        macros.append(Macro(id=macro_id, name=name, code=code))
    return Settings(macros=macros, device=device, baudrate=baudrate)


def _require_fields(data: dict[str, Any], expected: set[str], label: str, path: Path) -> None:
    missing = expected - data.keys()
    extra = data.keys() - expected
    if missing:
        raise ValueError(f"Invalid settings in {path}: {label} missing field(s): {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"Invalid settings in {path}: {label} has unknown field(s): {', '.join(sorted(extra))}")


def _encode_settings(settings: Settings) -> dict[str, Any]:
    # Validate through the same rules as loaded data before touching the destination.
    data = {
        "version": 1,
        "device": settings.device,
        "baudrate": settings.baudrate,
        "macros": [
            {"id": macro.id, "name": macro.name, "code": macro.code}
            for macro in settings.macros
        ],
    }
    # Reuse decoder validation while keeping errors independent of a file read.
    _decode_settings(data, Path("<settings>"))
    return data
