"""
Centralized environment, Streamlit Secrets, and validation logic for AI provider configuration.

Configuration precedence (highest to lowest):
1. OS environment variables (`os.environ`)
2. Streamlit Secrets (`st.secrets`, top-level `AI_*` keys or `[ai]` section)
3. Project-root `.env` file (`<project_root>/.env`)
4. Application defaults (`AI_PROVIDER=demo`, provider-specific default model/base URL)
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

AI_CONFIG_KEYS: Tuple[str, ...] = ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL", "AI_BASE_URL")
SUPPORTED_REAL_PROVIDERS: Tuple[str, ...] = ("openai", "openai-compatible", "gemini")
SUPPORTED_AI_PROVIDERS: Tuple[str, ...] = ("demo", "openai", "openai-compatible", "gemini")
UNSUPPORTED_NATIVE_PROVIDERS: Tuple[str, ...] = ("anthropic",)

_GEMINI_MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Tracks AI_* variables injected into os.environ by load_ai_environment() so that
# Streamlit Secrets continue taking precedence over .env values even if load_ai_environment()
# was called first, while true OS/deployment variables always take highest precedence.
_DOTENV_INJECTED_VALUES: Dict[str, str] = {}


class AIConfigurationError(ValueError):
    """Raised when AI provider environment or configuration settings are invalid."""


@dataclass(frozen=True)
class AIConfig:
    """Validated, normalized configuration for selecting and initializing an AI provider."""

    provider_name: str
    api_key: str = ""
    model_name: str = ""
    base_url: str = ""


def load_ai_environment(env_path: Optional[Union[str, Path]] = None) -> bool:
    """
    Load environment variables from the project root .env file without overriding
    variables already defined in the runtime or deployment environment.

    Args:
        env_path: Optional explicit path to a .env file (defaults to <project_root>/.env).

    Returns:
        True if a .env file was found and loaded, False otherwise.
    """
    for key in list(_DOTENV_INJECTED_VALUES.keys()):
        if key not in os.environ:
            _DOTENV_INJECTED_VALUES.pop(key, None)

    target_path = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    if not target_path.is_file():
        return False

    pre_existing_keys = set(os.environ.keys())
    loaded = bool(load_dotenv(dotenv_path=target_path, override=False))
    if loaded:
        for key in AI_CONFIG_KEYS:
            if key not in pre_existing_keys and key in os.environ:
                _DOTENV_INJECTED_VALUES[key] = os.environ[key]
    return loaded


def _read_dotenv_ai_values(env_path: Optional[Union[str, Path]] = None) -> Dict[str, str]:
    """Read AI_* key/value pairs from the project-root (or explicit) .env file without mutating os.environ."""
    target_path = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    if not target_path.is_file():
        return {}
    try:
        raw_values = dotenv_values(dotenv_path=target_path)
    except Exception:
        return {}

    result: Dict[str, str] = {}
    for key in AI_CONFIG_KEYS:
        if key in raw_values and raw_values[key] is not None:
            result[key] = str(raw_values[key])
    return result


def _safe_mapping_get(mapping: Any, key: str) -> Any:
    """Safely read a key from a dict-like or Streamlit Secrets object."""
    try:
        if key in mapping:
            return mapping[key]
    except Exception:
        pass
    try:
        return mapping.get(key)
    except Exception:
        return None


def read_streamlit_secrets(secrets_mapping: Optional[Mapping[str, Any]] = None) -> Dict[str, str]:
    """
    Safely read AI configuration keys from Streamlit `st.secrets`.

    Supports both top-level `AI_*` keys and an optional `[ai]` section in `secrets.toml`.
    Returns an empty dictionary when Streamlit secrets are missing or inaccessible.
    """
    secrets_obj: Any = secrets_mapping
    if secrets_obj is None:
        try:
            import streamlit as st

            secrets_obj = getattr(st, "secrets", None)
        except Exception:
            return {}

    if secrets_obj is None:
        return {}

    resolved: Dict[str, str] = {}

    # 1. Top-level AI_* keys
    for key in AI_CONFIG_KEYS:
        try:
            has_key = key in secrets_obj
        except Exception:
            return {}
        if has_key:
            val = _safe_mapping_get(secrets_obj, key)
            if val is not None and not isinstance(val, Mapping):
                resolved[key] = str(val)

    # 2. Optional [ai] section fallback for keys not set at top level
    try:
        has_ai_section = "ai" in secrets_obj
    except Exception:
        has_ai_section = False

    if has_ai_section:
        ai_section = _safe_mapping_get(secrets_obj, "ai")
        if isinstance(ai_section, Mapping):
            for key in AI_CONFIG_KEYS:
                if key not in resolved:
                    try:
                        in_section = key in ai_section
                    except Exception:
                        in_section = False
                    if in_section:
                        val = _safe_mapping_get(ai_section, key)
                        if val is not None and not isinstance(val, Mapping):
                            resolved[key] = str(val)

    return resolved


def _get_true_os_env_value(key: str) -> Optional[str]:
    """
    Return the OS/deployment environment variable value if present and not merely
    injected by load_ai_environment() from a .env file.
    """
    if key not in os.environ:
        return None
    val = os.environ[key]
    if key in _DOTENV_INJECTED_VALUES and _DOTENV_INJECTED_VALUES[key] == val:
        return None
    return val


def resolve_ai_setting_with_source(
    key: str,
    explicit_value: Optional[str] = None,
    *,
    secrets_map: Optional[Mapping[str, str]] = None,
    dotenv_map: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[str], str]:
    """
    Resolve an AI configuration setting and its provenance source using strict precedence:
    explicit argument -> OS env -> Streamlit Secrets -> .env -> default.
    """
    if explicit_value is not None:
        return explicit_value, "argument"

    os_val = _get_true_os_env_value(key)
    if os_val is not None:
        return os_val, "env"

    if secrets_map is not None and key in secrets_map:
        return secrets_map[key], "secrets"

    if dotenv_map is not None and key in dotenv_map:
        return dotenv_map[key], "dotenv"

    return None, "default"


def resolve_ai_setting(
    key: str,
    explicit_value: Optional[str] = None,
    *,
    secrets_map: Optional[Mapping[str, str]] = None,
    dotenv_map: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Resolve an AI configuration setting using strict precedence."""
    value, _ = resolve_ai_setting_with_source(
        key,
        explicit_value,
        secrets_map=secrets_map,
        dotenv_map=dotenv_map,
    )
    return value


def normalize_provider_name(provider_name: Optional[str]) -> str:
    """Normalize provider identifier aliases (defaults empty/None to 'demo')."""
    if provider_name is None:
        return "demo"
    cleaned = provider_name.strip().lower()
    if not cleaned:
        return "demo"
    if cleaned == "openai_compatible":
        return "openai-compatible"
    return cleaned


def _validate_base_url(base_url: str, default_hint: str = DEFAULT_OPENAI_BASE_URL) -> str:
    """Validate that a base URL is a well-formed http(s) URL."""
    cleaned = base_url.strip()
    if not cleaned:
        raise AIConfigurationError(
            "AI_BASE_URL cannot be empty. Provide a valid http:// or https:// URL "
            f"(for example, {default_hint}), or omit AI_BASE_URL to use the provider default."
        )
    if any(ch.isspace() for ch in cleaned):
        raise AIConfigurationError(
            "Invalid AI_BASE_URL: URL must not contain whitespace. "
            f"Use a valid http:// or https:// endpoint such as {default_hint}."
        )
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AIConfigurationError(
            f"Invalid AI_BASE_URL '{cleaned}'. Expected a valid http:// or https:// URL "
            f"(for example, {default_hint})."
        )
    return cleaned.rstrip("/")


def _validate_gemini_model(raw_model: Optional[str]) -> str:
    """Validate and normalize a Gemini model identifier for URL path safety."""
    if raw_model is None:
        return DEFAULT_GEMINI_MODEL

    cleaned = raw_model.strip()
    if not cleaned:
        raise AIConfigurationError(
            "AI_MODEL cannot be empty when AI_PROVIDER='gemini'. "
            f"Set AI_MODEL (for example, AI_MODEL={DEFAULT_GEMINI_MODEL}) or omit it to use the default."
        )
    if cleaned.lower().startswith("models/"):
        cleaned = cleaned[len("models/"):].strip()

    if not cleaned or not _GEMINI_MODEL_PATTERN.fullmatch(cleaned) or ".." in cleaned:
        raise AIConfigurationError(
            f"Invalid AI_MODEL '{raw_model.strip()}' for AI_PROVIDER='gemini'. "
            f"Provide a valid Gemini model ID such as '{DEFAULT_GEMINI_MODEL}'."
        )
    return cleaned


def _is_incompatible_openai_url(url: str) -> bool:
    """Detect whether a base URL targets OpenAI or an OpenAI /chat/completions endpoint."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower().rstrip("/")
    return host == "api.openai.com" or host.endswith(".openai.com") or path.endswith("/chat/completions")


def validate_ai_config(
    provider_name: Optional[str] = None,
    api_key: Optional[str] = None,
    model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    require_api_key: bool = True,
    env_path: Optional[Union[str, Path]] = None,
    secrets_mapping: Optional[Mapping[str, Any]] = None,
) -> AIConfig:
    """
    Validate AI provider configuration from explicit arguments, OS environment variables,
    Streamlit Secrets, and project-root .env.

    Never includes secret API key material in raised error messages.
    """
    secrets_map = read_streamlit_secrets(secrets_mapping=secrets_mapping)
    dotenv_map = _read_dotenv_ai_values(env_path=env_path)

    raw_provider, provider_source = resolve_ai_setting_with_source(
        "AI_PROVIDER",
        provider_name,
        secrets_map=secrets_map,
        dotenv_map=dotenv_map,
    )
    normalized_provider = normalize_provider_name(raw_provider)

    if normalized_provider not in SUPPORTED_AI_PROVIDERS:
        if normalized_provider in UNSUPPORTED_NATIVE_PROVIDERS:
            raise AIConfigurationError(
                f"Unsupported AI_PROVIDER '{normalized_provider}'. Native '{normalized_provider}' API "
                "requests are not implemented in Pitch Practice Partner; only 'demo', 'openai', "
                "'openai-compatible', and 'gemini' are supported. "
                "Set AI_PROVIDER=demo for offline Demo Mode, or configure AI_PROVIDER=openai-compatible "
                "with an OpenAI-compatible AI_BASE_URL and AI_MODEL."
            )
        raise AIConfigurationError(
            f"Unsupported AI_PROVIDER '{normalized_provider}'. Supported providers are: "
            f"{', '.join(SUPPORTED_AI_PROVIDERS)}. Set AI_PROVIDER=demo for offline Demo Mode, "
            "or use AI_PROVIDER=openai or AI_PROVIDER=gemini with AI_API_KEY."
        )

    if normalized_provider == "demo":
        return AIConfig(
            provider_name="demo",
            api_key="",
            model_name="demo-rule-engine",
            base_url="",
        )

    # Resolve API key without leaking it in any error message
    raw_key = resolve_ai_setting(
        "AI_API_KEY",
        api_key,
        secrets_map=secrets_map,
        dotenv_map=dotenv_map,
    )
    clean_key = raw_key.strip() if isinstance(raw_key, str) else ""
    if require_api_key and not clean_key:
        raise AIConfigurationError(
            f"AI_API_KEY is required when AI_PROVIDER='{normalized_provider}'. "
            "Set AI_API_KEY in your environment variables, Streamlit Secrets, or project root .env file, "
            "or set AI_PROVIDER=demo to run in offline Demo Mode without credentials."
        )

    # Resolve model name (distinguish unset from explicitly blank)
    raw_model = resolve_ai_setting(
        "AI_MODEL",
        model_name,
        secrets_map=secrets_map,
        dotenv_map=dotenv_map,
    )

    if normalized_provider == "openai":
        if raw_model is None:
            clean_model = DEFAULT_OPENAI_MODEL
        else:
            clean_model = raw_model.strip()
            if not clean_model:
                raise AIConfigurationError(
                    "AI_MODEL cannot be empty when AI_PROVIDER='openai'. "
                    f"Set AI_MODEL (for example, AI_MODEL={DEFAULT_OPENAI_MODEL}) or omit it to use the default."
                )
    elif normalized_provider == "gemini":
        clean_model = _validate_gemini_model(raw_model)
    else:  # openai-compatible
        if raw_model is None or not raw_model.strip():
            raise AIConfigurationError(
                "AI_MODEL is required when AI_PROVIDER='openai-compatible'. "
                "Set AI_MODEL in your environment, Streamlit Secrets, or .env file to the target model identifier."
            )
        clean_model = raw_model.strip()

    # Resolve base URL (distinguish unset from explicitly blank)
    raw_base, base_source = resolve_ai_setting_with_source(
        "AI_BASE_URL",
        base_url,
        secrets_map=secrets_map,
        dotenv_map=dotenv_map,
    )

    if normalized_provider == "openai":
        if raw_base is None:
            clean_base = DEFAULT_OPENAI_BASE_URL
        else:
            clean_base = _validate_base_url(raw_base, DEFAULT_OPENAI_BASE_URL)
    elif normalized_provider == "gemini":
        if raw_base is None:
            clean_base = DEFAULT_GEMINI_BASE_URL
        else:
            # Prevent a leftover OpenAI default URL in .env from breaking or receiving keys
            # when AI_PROVIDER=gemini was configured in a higher-priority source.
            if (
                base_source == "dotenv"
                and provider_source in {"argument", "env", "secrets"}
                and raw_base.strip().rstrip("/") == DEFAULT_OPENAI_BASE_URL
            ):
                clean_base = DEFAULT_GEMINI_BASE_URL
            else:
                clean_base = _validate_base_url(raw_base, DEFAULT_GEMINI_BASE_URL)
                if _is_incompatible_openai_url(clean_base):
                    raise AIConfigurationError(
                        f"Incompatible AI_BASE_URL '{clean_base}' for AI_PROVIDER='gemini'. "
                        "Remove or unset the OpenAI AI_BASE_URL, or set it to Gemini's base URL "
                        f"({DEFAULT_GEMINI_BASE_URL})."
                    )
    else:  # openai-compatible
        if raw_base is None or not raw_base.strip():
            raise AIConfigurationError(
                "AI_BASE_URL is required when AI_PROVIDER='openai-compatible'. "
                "Provide a valid OpenAI-compatible http:// or https:// base URL in AI_BASE_URL "
                "(for example, http://localhost:11434/v1)."
            )
        clean_base = _validate_base_url(raw_base, "http://localhost:11434/v1")

    return AIConfig(
        provider_name=normalized_provider,
        api_key=clean_key,
        model_name=clean_model,
        base_url=clean_base,
    )
