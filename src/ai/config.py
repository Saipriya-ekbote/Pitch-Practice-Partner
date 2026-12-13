"""
Centralized environment loading and validation for AI provider configuration.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple, Union
from urllib.parse import urlparse

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

SUPPORTED_REAL_PROVIDERS: Tuple[str, ...] = ("openai", "openai-compatible")
SUPPORTED_AI_PROVIDERS: Tuple[str, ...] = ("demo", "openai", "openai-compatible")
UNSUPPORTED_NATIVE_PROVIDERS: Tuple[str, ...] = ("gemini", "anthropic")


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
    target_path = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    if not target_path.is_file():
        return False
    return bool(load_dotenv(dotenv_path=target_path, override=False))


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


def _validate_base_url(base_url: str) -> str:
    """Validate that a base URL is a well-formed http(s) URL."""
    cleaned = base_url.strip()
    if not cleaned:
        raise AIConfigurationError(
            "AI_BASE_URL cannot be empty. Provide a valid http:// or https:// URL "
            "(for example, https://api.openai.com/v1), or omit AI_BASE_URL when using AI_PROVIDER=openai."
        )
    if any(ch.isspace() for ch in cleaned):
        raise AIConfigurationError(
            "Invalid AI_BASE_URL: URL must not contain whitespace. "
            "Use a valid http:// or https:// endpoint such as https://api.openai.com/v1."
        )
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AIConfigurationError(
            f"Invalid AI_BASE_URL '{cleaned}'. Expected a valid http:// or https:// URL "
            "(for example, https://api.openai.com/v1)."
        )
    return cleaned.rstrip("/")


def validate_ai_config(
    provider_name: Optional[str] = None,
    api_key: Optional[str] = None,
    model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    require_api_key: bool = True,
) -> AIConfig:
    """
    Validate AI provider configuration from explicit arguments or environment variables.

    Never includes secret API key material in raised error messages.
    """
    raw_provider = provider_name if provider_name is not None else os.getenv("AI_PROVIDER")
    normalized_provider = normalize_provider_name(raw_provider)

    if normalized_provider not in SUPPORTED_AI_PROVIDERS:
        if normalized_provider in UNSUPPORTED_NATIVE_PROVIDERS:
            raise AIConfigurationError(
                f"Unsupported AI_PROVIDER '{normalized_provider}'. Native '{normalized_provider}' API "
                "requests are not implemented in Pitch Practice Partner; only 'demo', 'openai', and "
                "OpenAI-compatible '/chat/completions' endpoints ('openai-compatible') are supported. "
                "Set AI_PROVIDER=demo for offline Demo Mode, or configure AI_PROVIDER=openai-compatible "
                "with an OpenAI-compatible AI_BASE_URL and AI_MODEL."
            )
        raise AIConfigurationError(
            f"Unsupported AI_PROVIDER '{normalized_provider}'. Supported providers are: "
            f"{', '.join(SUPPORTED_AI_PROVIDERS)}. Set AI_PROVIDER=demo for offline Demo Mode, "
            "or use AI_PROVIDER=openai with AI_API_KEY."
        )

    if normalized_provider == "demo":
        return AIConfig(
            provider_name="demo",
            api_key="",
            model_name="demo-rule-engine",
            base_url="",
        )

    # Resolve API key without leaking it in any error message
    raw_key = api_key if api_key is not None else os.getenv("AI_API_KEY", "")
    clean_key = raw_key.strip() if isinstance(raw_key, str) else ""
    if require_api_key and not clean_key:
        raise AIConfigurationError(
            f"AI_API_KEY is required when AI_PROVIDER='{normalized_provider}'. "
            "Set AI_API_KEY in your project root .env file or deployment environment, "
            "or set AI_PROVIDER=demo to run in offline Demo Mode without credentials."
        )

    # Resolve model name (distinguish unset from explicitly blank)
    env_model_present = "AI_MODEL" in os.environ
    raw_model = model_name if model_name is not None else (os.environ["AI_MODEL"] if env_model_present else None)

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
    else:  # openai-compatible
        if raw_model is None or not raw_model.strip():
            raise AIConfigurationError(
                "AI_MODEL is required when AI_PROVIDER='openai-compatible'. "
                "Set AI_MODEL in your .env file or deployment environment to the target model identifier."
            )
        clean_model = raw_model.strip()

    # Resolve base URL (distinguish unset from explicitly blank)
    env_base_present = "AI_BASE_URL" in os.environ
    raw_base = base_url if base_url is not None else (os.environ["AI_BASE_URL"] if env_base_present else None)

    if normalized_provider == "openai":
        if raw_base is None:
            clean_base = DEFAULT_OPENAI_BASE_URL
        else:
            clean_base = _validate_base_url(raw_base)
    else:  # openai-compatible
        if raw_base is None or not raw_base.strip():
            raise AIConfigurationError(
                "AI_BASE_URL is required when AI_PROVIDER='openai-compatible'. "
                "Provide a valid OpenAI-compatible http:// or https:// base URL in AI_BASE_URL "
                "(for example, http://localhost:11434/v1)."
            )
        clean_base = _validate_base_url(raw_base)

    return AIConfig(
        provider_name=normalized_provider,
        api_key=clean_key,
        model_name=clean_model,
        base_url=clean_base,
    )
