"""
Phase 9B — AI Provider Configuration & Environment Loading Tests.

Covers .env loading independent of CWD, deployment environment precedence,
provider validation, OpenAI-compatible request handling (mocked),
package exports, Demo Mode credential-free execution, and secret redaction.
"""

import io
import json
import logging
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import streamlit as st

import app
import src.ai as ai_pkg
from src.ai import (
    AIConfig,
    AIConfigurationError,
    AIProvider,
    DemoProvider,
    ProviderStatus,
    RealAIProvider,
    SUPPORTED_AI_PROVIDERS,
    SUPPORTED_REAL_PROVIDERS,
    get_ai_provider,
    load_ai_environment,
    read_streamlit_secrets,
    validate_ai_config,
)
from src.ai.config import (
    DEFAULT_ENV_PATH,
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_OPENAI_MODEL,
    PROJECT_ROOT,
    _DOTENV_INJECTED_VALUES,
)


@pytest.fixture
def clean_ai_env(monkeypatch):
    """Ensure AI_* environment variables and mocked st.secrets start clean for each test."""
    for var in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL", "AI_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    _DOTENV_INJECTED_VALUES.clear()
    monkeypatch.setattr(st, "secrets", {})


# ==============================================================================
# 1. Package Exports & Metadata
# ==============================================================================

def test_src_ai_package_exports():
    """Verify RealAIProvider and configuration helpers are exported from src.ai."""
    expected_exports = {
        "AIConfig",
        "AIConfigurationError",
        "AIProvider",
        "DemoProvider",
        "ProviderStatus",
        "RealAIProvider",
        "SUPPORTED_AI_PROVIDERS",
        "SUPPORTED_REAL_PROVIDERS",
        "get_ai_provider",
        "load_ai_environment",
        "read_streamlit_secrets",
        "validate_ai_config",
    }
    assert expected_exports.issubset(set(ai_pkg.__all__))
    for name in expected_exports:
        assert hasattr(ai_pkg, name)
    assert issubclass(RealAIProvider, AIProvider)
    assert issubclass(DemoProvider, AIProvider)
    assert "openai" in SUPPORTED_REAL_PROVIDERS
    assert "openai-compatible" in SUPPORTED_REAL_PROVIDERS
    assert "gemini" in SUPPORTED_REAL_PROVIDERS
    assert "gemini" in SUPPORTED_AI_PROVIDERS
    assert "anthropic" not in SUPPORTED_AI_PROVIDERS


# ==============================================================================
# 2. .env Loading & Deployment Environment Precedence
# ==============================================================================

def test_default_env_path_is_project_root():
    """Verify DEFAULT_ENV_PATH resolves to <project_root>/.env independent of CWD."""
    assert DEFAULT_ENV_PATH == PROJECT_ROOT / ".env"
    assert (PROJECT_ROOT / "app.py").is_file()


def test_load_dotenv_independent_of_cwd(tmp_path, monkeypatch, clean_ai_env):
    """Verify .env loads from explicit/project-root path even when terminal CWD differs."""
    env_file = tmp_path / "repo_root" / ".env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        "AI_PROVIDER=openai\nAI_API_KEY=sk-from-dotenv-123456\nAI_MODEL=gpt-4o-mini\n",
        encoding="utf-8",
    )

    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    loaded = load_ai_environment(env_path=env_file)
    assert loaded is True

    provider = get_ai_provider(env_path=env_file)
    assert isinstance(provider, RealAIProvider)
    assert provider.provider_name == "openai"
    assert provider.model_name == "gpt-4o-mini"
    assert provider.base_url == DEFAULT_OPENAI_BASE_URL


def test_existing_env_vars_take_precedence_over_dotenv(tmp_path, monkeypatch, clean_ai_env):
    """Verify deployment platform environment variables override .env values."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=demo\nAI_API_KEY=sk-dotenv-should-not-win\nAI_MODEL=dotenv-model\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_API_KEY", "sk-platform-env-wins-999999")
    monkeypatch.setenv("AI_MODEL", "gpt-4.1-mini")

    loaded = load_ai_environment(env_path=env_file)
    assert loaded is True

    provider = get_ai_provider(env_path=env_file)
    assert isinstance(provider, RealAIProvider)
    assert provider.provider_name == "openai"
    assert provider.api_key == "sk-platform-env-wins-999999"
    assert provider.model_name == "gpt-4.1-mini"


# ==============================================================================
# 3. Demo Mode Without Credentials
# ==============================================================================

def test_demo_mode_works_without_credentials(tmp_path, monkeypatch, clean_ai_env):
    """Verify Demo Mode works out of the box when no API key or .env exists."""
    missing_env = tmp_path / "missing.env"
    provider = get_ai_provider(env_path=missing_env)
    assert isinstance(provider, DemoProvider)
    status = provider.get_status()
    assert status.is_demo is True
    assert status.is_connected is False

    reply = provider.generate_roleplay_response(
        system_prompt="System prompt",
        conversation_history=[],
        user_message="We improved latency by 40% using Redis caching and horizontal sharding.",
        scenario_context={"persona_name": "CTO", "persona_role": "CTO", "difficulty": "Intermediate"},
    )
    assert "[DEMO MODE]" in reply


def test_explicit_demo_provider_ignores_missing_key(tmp_path, monkeypatch, clean_ai_env):
    """Verify AI_PROVIDER=demo succeeds without API key, model, or base URL."""
    monkeypatch.setenv("AI_PROVIDER", "demo")
    provider = get_ai_provider(env_path=tmp_path / "none.env")
    assert isinstance(provider, DemoProvider)


# ==============================================================================
# 4. Configuration Validation Errors & Secret Safety
# ==============================================================================

def test_missing_api_key_raises_clear_error(tmp_path, monkeypatch, clean_ai_env):
    """Verify missing AI_API_KEY with real provider raises actionable AIConfigurationError."""
    monkeypatch.setenv("AI_PROVIDER", "openai")
    with pytest.raises(AIConfigurationError) as exc:
        get_ai_provider(env_path=tmp_path / "none.env")

    msg = str(exc.value)
    assert "AI_API_KEY" in msg
    assert "AI_PROVIDER=demo" in msg


def test_missing_model_configuration_raises_error(tmp_path, monkeypatch, clean_ai_env):
    """Verify blank AI_MODEL for openai and missing AI_MODEL for openai-compatible fail clearly."""
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_API_KEY", "sk-secret-value-abc123")
    monkeypatch.setenv("AI_MODEL", "   ")

    with pytest.raises(AIConfigurationError) as exc_openai:
        get_ai_provider(env_path=tmp_path / "none.env")
    assert "AI_MODEL" in str(exc_openai.value)
    assert "sk-secret-value-abc123" not in str(exc_openai.value)

    # openai-compatible requires explicit AI_MODEL and AI_BASE_URL
    monkeypatch.setenv("AI_PROVIDER", "openai-compatible")
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")

    with pytest.raises(AIConfigurationError) as exc_compat:
        get_ai_provider(env_path=tmp_path / "none.env")
    assert "AI_MODEL" in str(exc_compat.value)
    assert "sk-secret-value-abc123" not in str(exc_compat.value)


@pytest.mark.parametrize("bad_provider", ["anthropic", "cohere", "bedrock"])
def test_unsupported_provider_raises_clear_error(tmp_path, monkeypatch, clean_ai_env, bad_provider):
    """Verify unsupported providers (including anthropic) fail clearly without leaking secrets."""
    secret = "sk-super-secret-do-not-leak-98765"
    monkeypatch.setenv("AI_PROVIDER", bad_provider)
    monkeypatch.setenv("AI_API_KEY", secret)

    with pytest.raises(AIConfigurationError) as exc:
        get_ai_provider(env_path=tmp_path / "none.env")

    msg = str(exc.value)
    assert bad_provider in msg.lower()
    assert "demo" in msg.lower()
    assert "openai" in msg.lower()
    assert secret not in msg


def test_invalid_or_missing_base_url_validation(tmp_path, monkeypatch, clean_ai_env):
    """Verify invalid URLs and missing AI_BASE_URL for openai-compatible raise AIConfigurationError."""
    secret = "sk-url-test-secret-55555"
    monkeypatch.setenv("AI_PROVIDER", "openai-compatible")
    monkeypatch.setenv("AI_API_KEY", secret)
    monkeypatch.setenv("AI_MODEL", "llama-3.1-8b")

    # Missing AI_BASE_URL for openai-compatible
    with pytest.raises(AIConfigurationError) as exc_missing:
        get_ai_provider(env_path=tmp_path / "none.env")
    assert "AI_BASE_URL" in str(exc_missing.value)
    assert secret not in str(exc_missing.value)

    # Invalid URL scheme
    monkeypatch.setenv("AI_BASE_URL", "ftp://invalid.example.com/v1")
    with pytest.raises(AIConfigurationError) as exc_scheme:
        get_ai_provider(env_path=tmp_path / "none.env")
    assert "http://" in str(exc_scheme.value)
    assert secret not in str(exc_scheme.value)

    # Empty AI_BASE_URL for openai
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_BASE_URL", "")
    with pytest.raises(AIConfigurationError) as exc_empty:
        get_ai_provider(env_path=tmp_path / "none.env")
    assert "AI_BASE_URL" in str(exc_empty.value)


# ==============================================================================
# 5. Provider Initialization & Mocked Chat Completions
# ==============================================================================

def test_openai_compatible_provider_initialization_and_mocked_request(tmp_path, monkeypatch, clean_ai_env):
    """Verify openai_compatible normalizes, initializes, and sends OpenAI chat completion payload."""
    secret = "sk-compat-secret-000111"
    monkeypatch.setenv("AI_PROVIDER", "openai_compatible")
    monkeypatch.setenv("AI_API_KEY", secret)
    monkeypatch.setenv("AI_MODEL", "mistral-small")
    monkeypatch.setenv("AI_BASE_URL", "https://llm.local.example/v1/")

    provider = get_ai_provider(env_path=tmp_path / "none.env")
    assert isinstance(provider, RealAIProvider)
    assert provider.provider_name == "openai-compatible"
    assert provider.model_name == "mistral-small"
    assert provider.base_url == "https://llm.local.example/v1"

    status = provider.get_status()
    assert status.is_connected is True
    assert status.is_demo is False
    assert secret not in status.status_message
    assert secret[:4] not in status.status_message
    assert secret not in repr(provider)

    mock_response = MagicMock()
    mock_response.read.return_value = json.dumps({
        "choices": [{"message": {"content": "How did you benchmark latency under peak load?"}}]
    }).encode("utf-8")
    mock_response.__enter__ = MagicMock(return_value=mock_response)
    mock_response.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_response) as mock_urlopen:
        reply = provider.generate_roleplay_response(
            system_prompt="You are a skeptical CTO.",
            conversation_history=[{"role": "assistant", "content": "Tell me about your stack."}],
            user_message="We built an async inference gateway.",
            scenario_context={"persona_name": "Skeptical CTO"},
        )

    assert reply == "How did you benchmark latency under peak load?"
    req = mock_urlopen.call_args[0][0]
    assert req.full_url == "https://llm.local.example/v1/chat/completions"
    assert req.get_header("Authorization") == f"Bearer {secret}"
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "mistral-small"
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][-1]["content"] == "We built an async inference gateway."


# ==============================================================================
# 6. Secret Redaction in Error Paths & Streamlit Fallback
# ==============================================================================

def test_api_key_never_appears_in_errors_or_logs(caplog):
    """Verify API keys are scrubbed from error responses, HTTP errors, and logs."""
    secret = "sk-never-leak-this-secret-token-xyz"
    provider = RealAIProvider(
        api_key=secret,
        provider_name="openai",
        model_name=DEFAULT_OPENAI_MODEL,
        base_url=DEFAULT_OPENAI_BASE_URL,
    )

    # 1. Unexpected exception whose string contains the secret key
    with caplog.at_level(logging.ERROR):
        with patch("urllib.request.urlopen", side_effect=RuntimeError(f"Request failed using key {secret}")):
            reply_exc = provider.generate_roleplay_response(
                system_prompt="sys",
                conversation_history=[],
                user_message="We use distributed caching and automated failover.",
                scenario_context={"persona_name": "CTO"},
            )

    assert secret not in reply_exc
    assert "[DEMO MODE]" in reply_exc
    assert secret not in caplog.text

    # 2. HTTP error
    caplog.clear()
    http_err = urllib.error.HTTPError(
        url="https://api.openai.com/v1/chat/completions",
        code=401,
        msg=f"Unauthorized for {secret}",
        hdrs=None,
        fp=io.BytesIO(b""),
    )
    with caplog.at_level(logging.ERROR):
        with patch("urllib.request.urlopen", side_effect=http_err):
            reply_http = provider.generate_roleplay_response(
                system_prompt="sys",
                conversation_history=[],
                user_message="We use distributed caching and automated failover.",
                scenario_context={"persona_name": "CTO"},
            )

    assert secret not in reply_http
    assert "[AI Provider Connection Error (401)]" in reply_http
    assert secret not in caplog.text


def test_app_init_session_state_handles_invalid_ai_config_gracefully(monkeypatch, clean_ai_env):
    """Verify app startup falls back safely to DemoProvider and records a secret-free config notice."""
    secret = "sk-app-init-secret-12345"
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    monkeypatch.setenv("AI_API_KEY", secret)

    class _DummyState(dict):
        def __getattr__(self, name):
            return self.get(name)

        def __setattr__(self, name, value):
            self[name] = value

    dummy_ss = _DummyState()
    with patch.object(app.st, "session_state", dummy_ss):
        app.init_session_state()

    assert isinstance(dummy_ss.ai_provider, DemoProvider)
    assert dummy_ss.ai_config_error is not None
    assert "anthropic" in dummy_ss.ai_config_error.lower()
    assert secret not in dummy_ss.ai_config_error


# ==============================================================================
# 7. Phase 9C — Streamlit Secrets Integration & 4-Tier Precedence
# ==============================================================================

def test_streamlit_secrets_loads_openai_and_nested_ai_section(tmp_path, monkeypatch, clean_ai_env):
    """Verify AI config loads from mocked st.secrets (top-level and [ai] table)."""
    secret_top = "sk-streamlit-secret-top-111"
    monkeypatch.setattr(
        st,
        "secrets",
        {
            "AI_PROVIDER": "openai",
            "AI_API_KEY": secret_top,
            "AI_MODEL": "gpt-4o-mini",
        },
    )

    provider = get_ai_provider(env_path=tmp_path / "missing.env")
    assert isinstance(provider, RealAIProvider)
    assert provider.provider_name == "openai"
    assert provider.api_key == secret_top
    assert provider.model_name == "gpt-4o-mini"
    assert provider.base_url == DEFAULT_OPENAI_BASE_URL

    # Nested [ai] section with openai-compatible
    secret_nested = "sk-streamlit-secret-nested-222"
    monkeypatch.setattr(
        st,
        "secrets",
        {
            "ai": {
                "AI_PROVIDER": "openai-compatible",
                "AI_API_KEY": secret_nested,
                "AI_MODEL": "llama-3.3-70b",
                "AI_BASE_URL": "https://gateway.example.com/v1/",
            }
        },
    )

    compat_provider = get_ai_provider(env_path=tmp_path / "missing.env")
    assert isinstance(compat_provider, RealAIProvider)
    assert compat_provider.provider_name == "openai-compatible"
    assert compat_provider.api_key == secret_nested
    assert compat_provider.model_name == "llama-3.3-70b"
    assert compat_provider.base_url == "https://gateway.example.com/v1"


def test_os_env_takes_precedence_over_streamlit_secrets_and_dotenv(tmp_path, monkeypatch, clean_ai_env):
    """Verify strict precedence Tier 1 (OS env) > Tier 2 (st.secrets) > Tier 3 (.env)."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=demo\nAI_API_KEY=sk-dotenv-lowest\nAI_MODEL=dotenv-model\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        st,
        "secrets",
        {
            "AI_PROVIDER": "openai",
            "AI_API_KEY": "sk-secrets-middle",
            "AI_MODEL": "secrets-model",
        },
    )
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_API_KEY", "sk-os-env-highest")
    monkeypatch.setenv("AI_MODEL", "os-env-model")

    provider = get_ai_provider(env_path=env_file)
    assert isinstance(provider, RealAIProvider)
    assert provider.api_key == "sk-os-env-highest"
    assert provider.model_name == "os-env-model"


def test_streamlit_secrets_take_precedence_over_dotenv(tmp_path, monkeypatch, clean_ai_env):
    """
    Verify Tier 2 (st.secrets) overrides Tier 3 (.env), including when
    load_ai_environment() was already called prior to get_ai_provider().
    """
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=openai\nAI_API_KEY=sk-dotenv-should-lose\nAI_MODEL=dotenv-model\n",
        encoding="utf-8",
    )
    assert load_ai_environment(env_path=env_file) is True

    monkeypatch.setattr(
        st,
        "secrets",
        {
            "AI_PROVIDER": "openai",
            "AI_API_KEY": "sk-secrets-should-win",
            "AI_MODEL": "secrets-model",
        },
    )

    provider = get_ai_provider(env_path=env_file)
    assert isinstance(provider, RealAIProvider)
    assert provider.api_key == "sk-secrets-should-win"
    assert provider.model_name == "secrets-model"


def test_missing_or_inaccessible_streamlit_secrets_handled_gracefully(tmp_path, monkeypatch, clean_ai_env):
    """Verify missing, None, or error-raising st.secrets falls back safely without crashing."""
    # Case 1: st.secrets is None
    monkeypatch.setattr(st, "secrets", None)
    assert read_streamlit_secrets() == {}
    provider_none = get_ai_provider(env_path=tmp_path / "missing.env")
    assert isinstance(provider_none, DemoProvider)

    # Case 2: Accessing st.secrets raises FileNotFoundError / RuntimeError (no secrets.toml)
    class _InaccessibleSecrets:
        def __contains__(self, key):
            raise FileNotFoundError("No secrets file found")

        def get(self, key, default=None):
            raise RuntimeError("Secrets not initialized")

    monkeypatch.setattr(st, "secrets", _InaccessibleSecrets())
    assert read_streamlit_secrets() == {}
    provider_err = get_ai_provider(env_path=tmp_path / "missing.env")
    assert isinstance(provider_err, DemoProvider)
    assert provider_err.get_status().is_demo is True


def test_streamlit_secrets_missing_api_key_raises_secret_free_error(tmp_path, monkeypatch, clean_ai_env):
    """Verify st.secrets with AI_PROVIDER=openai and no AI_API_KEY fails clearly."""
    monkeypatch.setattr(st, "secrets", {"AI_PROVIDER": "openai", "AI_MODEL": "gpt-4o-mini"})
    with pytest.raises(AIConfigurationError) as exc:
        get_ai_provider(env_path=tmp_path / "missing.env")

    msg = str(exc.value)
    assert "AI_API_KEY" in msg
    assert "Streamlit Secrets" in msg
    assert "AI_PROVIDER=demo" in msg


def test_streamlit_secrets_api_key_never_leaked_on_errors_or_status(tmp_path, monkeypatch, clean_ai_env, caplog):
    """Verify secrets loaded from st.secrets are never exposed in status, repr, logs, or errors."""
    secret = "sk-streamlit-secret-never-expose-777"
    monkeypatch.setattr(
        st,
        "secrets",
        {
            "AI_PROVIDER": "openai",
            "AI_API_KEY": secret,
            "AI_MODEL": "gpt-4o-mini",
        },
    )

    provider = get_ai_provider(env_path=tmp_path / "missing.env")
    assert isinstance(provider, RealAIProvider)
    assert secret not in repr(provider)
    assert secret not in provider.get_status().status_message
    assert secret[:4] not in provider.get_status().status_message

    with caplog.at_level(logging.ERROR):
        with patch("urllib.request.urlopen", side_effect=RuntimeError(f"Failure with {secret}")):
            reply = provider.generate_roleplay_response(
                system_prompt="sys",
                conversation_history=[],
                user_message="We rely on horizontal scaling and automated failover.",
                scenario_context={"persona_name": "CTO"},
            )

    assert secret not in reply
    assert secret not in caplog.text
    assert "[DEMO MODE]" in reply

    # Unsupported provider inside st.secrets also must not leak AI_API_KEY
    monkeypatch.setattr(
        st,
        "secrets",
        {"AI_PROVIDER": "anthropic", "AI_API_KEY": secret},
    )
    with pytest.raises(AIConfigurationError) as exc:
        get_ai_provider(env_path=tmp_path / "missing.env")
    assert secret not in str(exc.value)
