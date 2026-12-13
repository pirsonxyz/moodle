"""Profile and credential management for the Moodle Antigravity plugin."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_CONFIG_DIR = Path.home() / ".config" / "moodle-antigravity"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"


class ConfigError(RuntimeError):
    """Raised when Moodle configuration is missing or invalid."""


@dataclass(frozen=True)
class MoodleProfile:
    """Resolved Moodle connection profile."""

    name: str
    base_url: str
    token: str
    source: str

    def masked_token(self) -> str:
        """Return a masked token safe for display."""
        if len(self.token) <= 8:
            return "****"
        return f"{self.token[:4]}...{self.token[-4:]}"


def normalize_base_url(url: str) -> str:
    """Normalize a Moodle base URL (ensure scheme, strip trailing slash)."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ConfigError("Moodle base URL cannot be empty.")
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    return cleaned


def get_config_path() -> Path:
    """Return the active config file path (overrideable via MOODLE_CONFIG_PATH)."""
    override = os.environ.get("MOODLE_CONFIG_PATH", "").strip()
    return Path(override).expanduser() if override else DEFAULT_CONFIG_PATH


def load_raw_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load the JSON config file or return an empty structure."""
    path = config_path or get_config_path()
    if not path.exists():
        return {"default_profile": "default", "profiles": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to read Moodle config at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid config format at {path}: expected JSON object.")
    data.setdefault("default_profile", "default")
    data.setdefault("profiles", {})
    return data


def save_raw_config(data: dict[str, Any], config_path: Path | None = None) -> Path:
    """Persist config atomically with 0600 permissions."""
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    tmp_path.replace(path)
    os.chmod(path, 0o600)
    return path


def upsert_profile(
    name: str,
    base_url: str,
    token: str,
    set_default: bool = True,
    config_path: Path | None = None,
) -> Path:
    """Create or update a named Moodle profile."""
    profile_name = (name or "default").strip()
    if not profile_name:
        raise ConfigError("Profile name cannot be empty.")
    cleaned_token = token.strip()
    if not cleaned_token:
        raise ConfigError("Moodle token cannot be empty.")
    cleaned_url = normalize_base_url(base_url)

    data = load_raw_config(config_path)
    data["profiles"][profile_name] = {
        "base_url": cleaned_url,
        "token": cleaned_token,
    }
    if set_default or not data.get("default_profile"):
        data["default_profile"] = profile_name
    return save_raw_config(data, config_path)


def list_profiles(config_path: Path | None = None) -> dict[str, Any]:
    """Return configured profiles with masked tokens (never exposing raw secrets)."""
    data = load_raw_config(config_path)
    default_name = data.get("default_profile", "default")
    profiles_out: list[dict[str, Any]] = []

    for name, entry in sorted(data.get("profiles", {}).items()):
        if not isinstance(entry, dict):
            continue
        token = str(entry.get("token", ""))
        masked = "****" if len(token) <= 8 else f"{token[:4]}...{token[-4:]}"
        profiles_out.append(
            {
                "name": name,
                "base_url": entry.get("base_url", ""),
                "token_preview": masked,
                "is_default": name == default_name,
            }
        )

    env_url = os.environ.get("MOODLE_URL", "").strip()
    env_token = os.environ.get("MOODLE_TOKEN", "").strip()
    return {
        "config_path": str(config_path or get_config_path()),
        "default_profile": default_name,
        "env_configured": bool(env_url and env_token),
        "profiles": profiles_out,
    }


def resolve_profile(profile_name: str | None = None, config_path: Path | None = None) -> MoodleProfile:
    """Resolve a Moodle profile from explicit profile name, config file, or env vars."""
    data = load_raw_config(config_path)
    profiles = data.get("profiles", {})

    if profile_name:
        entry = profiles.get(profile_name)
        if not entry:
            available = ", ".join(sorted(profiles.keys())) or "ninguno"
            raise ConfigError(
                f"Perfil '{profile_name}' no encontrado. Perfiles disponibles: {available}."
            )
        return MoodleProfile(
            name=profile_name,
            base_url=normalize_base_url(str(entry["base_url"])),
            token=str(entry["token"]).strip(),
            source=f"config:{profile_name}",
        )

    # Check environment variables first when no explicit profile is requested
    env_url = os.environ.get("MOODLE_URL", "").strip()
    env_token = os.environ.get("MOODLE_TOKEN", "").strip()
    if env_url and env_token:
        return MoodleProfile(
            name="env",
            base_url=normalize_base_url(env_url),
            token=env_token,
            source="env",
        )

    default_name = data.get("default_profile", "default")
    entry = profiles.get(default_name)
    if not entry and profiles:
        first_name = sorted(profiles.keys())[0]
        entry = profiles[first_name]
        default_name = first_name

    if entry and entry.get("base_url") and entry.get("token"):
        return MoodleProfile(
            name=default_name,
            base_url=normalize_base_url(str(entry["base_url"])),
            token=str(entry["token"]).strip(),
            source=f"config:{default_name}",
        )

    raise ConfigError(
        "Moodle no está configurado todavía. Usa `moodle_configure_profile` (con URL + token "
        "o usuario/contraseña), ejecuta `scripts/setup_profile.py`, o define MOODLE_URL y MOODLE_TOKEN."
    )
