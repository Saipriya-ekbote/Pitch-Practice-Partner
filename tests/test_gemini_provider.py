"""
Phase 9D — Native Google Gemini API Provider & Configuration Tests.

All network requests are mocked with unittest.mock; zero external API calls are made.
"""

import io
import json
import logging
import socket
import urllib.error
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
import streamlit as st

import app
import src.ai as ai_pkg
from src.ai import (
    AIConfigurationError,
    AIProvider,
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL,
    DemoProvider,
    GeminiProvider,
    RealAIProvider,
    get_ai_provider,
)
from src.ai.config import _DOTENV_INJECTED_VALUES
from src.conversation.conversation_manager import ConversationManager
from src.evaluation.evaluation_engine import EvaluationEngine
from src.feedback.feedback_engine import FeedbackEngine
from src.history.history_repository import HistoryRepository
from src.history.history_service import HistoryService
from src.intelligence.conversation_analyzer import ConversationAnalyzer
from src.scenarios.scenario_manager import ScenarioManager


@pytest.fixture
def clean_gemini_env(monkeypatch):
    """Isolate AI_* environment variables and mocked st.secrets per test."""
    for var in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL", "AI_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    _DOTENV_INJECTED_VALUES.clear()
    monkeypatch.setattr(st, "secrets", {})


def _mock_urlopen_json(payload: dict):
    """Build a context-manager mock for urllib.request.urlopen returning JSON bytes."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


# ==============================================================================
# 1. Exports, Initialization & Precedence
# ==============================================================================

def test_gemini_provider_exported_and_subclass():
    """Verify GeminiProvider and defaults are exported from src.ai."""
    assert "GeminiProvider" in ai_pkg.__all__
    assert "DEFAULT_GEMINI_MODEL" in ai_pkg.__all__
    assert "DEFAULT_GEMINI_BASE_URL" in ai_pkg.__all__
    assert issubclass(GeminiProvider, AIProvider)


def test_gemini_factory_initialization_from_env_secrets_and_dotenv(tmp_path, monkeypatch, clean_gemini_env):
    """Verify get_ai_provider() selects GeminiProvider across .env, st.secrets, and OS env."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=gemini\nAI_API_KEY=gem-dotenv-key-111\n",
        encoding="utf-8",
    )

    p_dotenv = get_ai_provider(env_path=env_file)
    assert isinstance(p_dotenv, GeminiProvider)
    assert p_dotenv.model_name == DEFAULT_GEMINI_MODEL
    assert p_dotenv.base_url == DEFAULT_GEMINI_BASE_URL

    # st.secrets overrides .env
    monkeypatch.setattr(
        st,
        "secrets",
        {
            "ai": {
                "AI_PROVIDER": "gemini",
                "AI_API_KEY": "gem-secrets-key-222",
                "AI_MODEL": "gemini-3.5-flash-lite",
            }
        },
    )
    p_secrets = get_ai_provider(env_path=env_file)
    assert isinstance(p_secrets, GeminiProvider)
    assert p_secrets.api_key == "gem-secrets-key-222"
    assert p_secrets.model_name == "gemini-3.5-flash-lite"

    # OS env overrides st.secrets
    monkeypatch.setenv("AI_API_KEY", "gem-os-key-333")
    monkeypatch.setenv("AI_MODEL", "models/gemini-3.8-flash")
    p_os = get_ai_provider(env_path=env_file)
    assert isinstance(p_os, GeminiProvider)
    assert p_os.api_key == "gem-os-key-333"
    assert p_os.model_name == "gemini-3.8-flash"


# ==============================================================================
# 2. Native REST Request Format, Auth Header & Exact Payload Keys
# ==============================================================================

def test_gemini_native_request_endpoint_auth_and_camel_case_payload():
    """Verify exact REST endpoint, x-goog-api-key header, and camelCase JSON fields."""
    secret = "gem-api-key-secret-0001"
    provider = GeminiProvider(api_key=secret, model_name="gemini-3.8-flash")

    mock_resp = _mock_urlopen_json({
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [{"text": "What measurable latency improvement did you achieve?"}],
                },
                "finishReason": "STOP",
            }
        ]
    })

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        reply = provider.generate_roleplay_response(
            system_prompt="You are a skeptical CTO.",
            conversation_history=[],
            user_message="We built an async caching layer.",
            scenario_context={},
        )

    assert reply == "What measurable latency improvement did you achieve?"
    assert provider.last_response_was_fallback is False
    assert provider.last_fallback_reason is None

    req = mock_urlopen.call_args[0][0]
    assert req.full_url == f"{DEFAULT_GEMINI_BASE_URL}/models/gemini-3.8-flash:generateContent"
    assert req.get_method() == "POST"
    assert req.get_header("X-goog-api-key") == secret
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("Authorization") is None
    assert secret not in req.full_url
    assert "?key=" not in req.full_url

    body = json.loads(req.data.decode("utf-8"))
    # Exact official REST JSON field names (camelCase)
    assert set(body.keys()) == {"systemInstruction", "contents", "generationConfig"}
    assert "system_instruction" not in body
    assert "messages" not in body
    assert body["systemInstruction"] == {"parts": [{"text": "You are a skeptical CTO."}]}
    assert body["generationConfig"] == {"temperature": 0.7, "maxOutputTokens": 350}
    assert "max_tokens" not in body["generationConfig"]
    assert body["contents"] == [
        {"role": "user", "parts": [{"text": "We built an async caching layer."}]}
    ]


def test_gemini_multipart_response_parsing():
    """Verify multi-part text chunks in candidates[0].content.parts are joined cleanly."""
    provider = GeminiProvider(api_key="gem-secret-multipart")
    mock_resp = _mock_urlopen_json({
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {"text": "First paragraph. "},
                        {"text": "Follow-up question?"},
                    ],
                },
                "finishReason": "STOP",
            }
        ]
    })

    with patch("urllib.request.urlopen", return_value=mock_resp):
        reply = provider.generate_roleplay_response(
            system_prompt="Prompt",
            conversation_history=[],
            user_message="Here is my explanation.",
            scenario_context={},
        )

    assert reply == "First paragraph. Follow-up question?"


# ==============================================================================
# 3. Initial Assistant Greeting & Multi-Turn Context Compatibility
# ==============================================================================

def test_gemini_initial_assistant_greeting_and_multiturn_alternation():
    """
    ConversationManager.start_session() begins with an assistant greeting.
    Verify Turn 1 and Turn 2 produce valid Gemini `contents` starting with `'user'`
    and strictly alternating `'user'` / `'model'` without dropping the greeting.
    """
    scenario_mgr = ScenarioManager()
    scenario = scenario_mgr.get_scenario_by_id("tech_python_01")
    persona = scenario_mgr.get_persona_by_id(scenario.persona_id)

    provider = GeminiProvider(api_key="gem-secret-multiturn")
    conv_mgr = ConversationManager(ai_provider=provider)
    session = conv_mgr.start_session(scenario, persona)

    captured_bodies = []

    def _fake_urlopen(req, timeout=20):
        captured_bodies.append(json.loads(req.data.decode("utf-8")))
        turn_idx = len(captured_bodies)
        return _mock_urlopen_json({
            "candidates": [{
                "content": {"role": "model", "parts": [{"text": f"Gemini follow-up turn {turn_idx}?"}]},
                "finishReason": "STOP",
            }]
        })

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        session, reply1 = conv_mgr.send_user_message(
            session,
            "I would use a min-heap of size K for O(N log K) streaming top-K.",
            scenario,
            persona,
        )
        session, reply2 = conv_mgr.send_user_message(
            session,
            "Memory stays O(K) regardless of stream length.",
            scenario,
            persona,
        )

    assert reply1.content == "Gemini follow-up turn 1?"
    assert reply2.content == "Gemini follow-up turn 2?"

    # Turn 1 contents: synthetic user anchor -> opening model greeting -> user message 1
    turn1_contents = captured_bodies[0]["contents"]
    assert turn1_contents[0]["role"] == "user"
    assert turn1_contents[1]["role"] == "model"
    assert turn1_contents[1]["parts"][0]["text"] == scenario.opening_message
    assert turn1_contents[2]["role"] == "user"
    assert "min-heap" in turn1_contents[2]["parts"][0]["text"]

    # Turn 2 contents: strict user -> model -> user -> model -> user alternation
    turn2_contents = captured_bodies[1]["contents"]
    assert [c["role"] for c in turn2_contents] == ["user", "model", "user", "model", "user"]
    assert turn2_contents[1]["parts"][0]["text"] == scenario.opening_message
    assert turn2_contents[3]["parts"][0]["text"] == "Gemini follow-up turn 1?"
    assert "O(K)" in turn2_contents[4]["parts"][0]["text"]


# ==============================================================================
# 4. Configuration Validation & AI_BASE_URL Conflict Resolution
# ==============================================================================

def test_gemini_configuration_validation_errors(tmp_path, monkeypatch, clean_gemini_env):
    """Verify missing API key, blank model, and path-injection model names fail clearly."""
    # Missing API key
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    with pytest.raises(AIConfigurationError) as exc_key:
        get_ai_provider(env_path=tmp_path / "missing.env")
    assert "AI_API_KEY" in str(exc_key.value)

    # Blank AI_MODEL
    secret = "gem-secret-val-999"
    monkeypatch.setenv("AI_API_KEY", secret)
    monkeypatch.setenv("AI_MODEL", "   ")
    with pytest.raises(AIConfigurationError) as exc_blank_model:
        get_ai_provider(env_path=tmp_path / "missing.env")
    assert "AI_MODEL" in str(exc_blank_model.value)
    assert secret not in str(exc_blank_model.value)

    # Path / query injection attempt in AI_MODEL
    monkeypatch.setenv("AI_MODEL", "../../evil?key=leak")
    with pytest.raises(AIConfigurationError) as exc_bad_model:
        get_ai_provider(env_path=tmp_path / "missing.env")
    assert "Invalid AI_MODEL" in str(exc_bad_model.value)
    assert secret not in str(exc_bad_model.value)


def test_gemini_base_url_conflict_resolution(tmp_path, monkeypatch, clean_gemini_env):
    """
    Verify stale OpenAI default URL in .env does not hijack higher-priority Gemini config,
    while explicitly configured incompatible OpenAI URLs raise AIConfigurationError.
    """
    secret = "gem-secret-url-check"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=openai\nAI_BASE_URL=https://api.openai.com/v1\n",
        encoding="utf-8",
    )

    # Higher-priority secrets switch to Gemini -> stale .env OpenAI URL must NOT be used
    monkeypatch.setattr(
        st,
        "secrets",
        {"AI_PROVIDER": "gemini", "AI_API_KEY": secret},
    )
    provider = get_ai_provider(env_path=env_file)
    assert isinstance(provider, GeminiProvider)
    assert provider.base_url == DEFAULT_GEMINI_BASE_URL

    # Explicitly setting incompatible OpenAI URL for Gemini must fail clearly
    monkeypatch.setenv("AI_BASE_URL", "https://api.openai.com/v1")
    with pytest.raises(AIConfigurationError) as exc_conflict:
        get_ai_provider(env_path=env_file)
    assert "Incompatible AI_BASE_URL" in str(exc_conflict.value)
    assert secret not in str(exc_conflict.value)

    # Direct constructor with incompatible URL also fails
    with pytest.raises(AIConfigurationError):
        GeminiProvider(api_key=secret, base_url="https://proxy.example.com/v1/chat/completions")

    # Misusing RealAIProvider with gemini raises clear error
    with pytest.raises(AIConfigurationError):
        RealAIProvider(api_key=secret, provider_name="gemini")


# ==============================================================================
# 5. Error, Timeout, Malformed Responses & Transparent Clean Fallback
# ==============================================================================

@pytest.mark.parametrize(
    "side_effect_or_json, expected_reason_part",
    [
        (socket.timeout("timed out"), "timed out"),
        (
            urllib.error.HTTPError(
                url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
                code=429,
                msg="Too Many Requests",
                hdrs=None,
                fp=io.BytesIO(b'{"error": {"message": "raw secret body"}}'),
            ),
            "HTTP 429",
        ),
        (urllib.error.URLError("DNS lookup failed"), "Network connection error"),
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "SAFETY"),
        ({"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}, "SAFETY"),
        ("not-valid-json", "Malformed JSON"),
    ],
)
def test_gemini_errors_timeouts_and_malformed_responses_fallback_cleanly(
    caplog, side_effect_or_json, expected_reason_part
):
    """
    Verify Gemini errors/timeouts/blocks fall back to pure DemoProvider text (no diagnostic
    banner inside message text), while recording sanitized fallback metadata and status.
    """
    secret = "gem-secret-fallback-12345"
    provider = GeminiProvider(api_key=secret)

    if isinstance(side_effect_or_json, Exception):
        cm = patch("urllib.request.urlopen", side_effect=side_effect_or_json)
    elif isinstance(side_effect_or_json, str):
        bad_resp = MagicMock()
        bad_resp.read.return_value = side_effect_or_json.encode("utf-8")
        bad_resp.__enter__ = MagicMock(return_value=bad_resp)
        bad_resp.__exit__ = MagicMock(return_value=False)
        cm = patch("urllib.request.urlopen", return_value=bad_resp)
    else:
        cm = patch("urllib.request.urlopen", return_value=_mock_urlopen_json(side_effect_or_json))

    user_input = "We implemented horizontal sharding and Redis caching to reduce p99 latency."
    expected_demo = DemoProvider().generate_roleplay_response("", [], user_input, {})

    with caplog.at_level(logging.WARNING):
        with cm:
            reply = provider.generate_roleplay_response("", [], user_input, {})

    # 1. Response text must be pure DemoProvider text with zero diagnostic contamination
    assert reply == expected_demo
    assert "Fallback Notice" not in reply
    assert "HTTP 429" not in reply
    assert "raw secret body" not in reply
    assert secret not in reply

    # 2. Separate fallback metadata and ProviderStatus reflect fallback cleanly
    assert provider.last_response_was_fallback is True
    assert provider.last_fallback_reason is not None
    assert expected_reason_part in provider.last_fallback_reason
    assert secret not in provider.last_fallback_reason
    assert secret not in caplog.text

    status = provider.get_status()
    assert status.is_demo is True
    assert status.is_connected is False
    assert "Demo Fallback" in status.name
    assert secret not in status.status_message
    assert secret not in repr(provider)


def test_gemini_successful_response_resets_fallback_metadata():
    """Verify a subsequent successful Gemini response clears fallback flags and restores status."""
    provider = GeminiProvider(api_key="gem-secret-reset-test")

    with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
        provider.generate_roleplay_response("sys", [], "We use Redis caching and queues.", {})

    assert provider.last_response_was_fallback is True
    assert provider.last_fallback_reason == "Request timed out"
    assert provider.get_status().is_demo is True

    ok_resp = _mock_urlopen_json({
        "candidates": [{"content": {"role": "model", "parts": [{"text": "How do you handle cache stampedes?"}]}}]
    })
    with patch("urllib.request.urlopen", return_value=ok_resp):
        reply = provider.generate_roleplay_response("sys", [], "We use Redis caching and queues.", {})

    assert reply == "How do you handle cache stampedes?"
    assert provider.last_response_was_fallback is False
    assert provider.last_fallback_reason is None
    status = provider.get_status()
    assert status.is_connected is True
    assert status.is_demo is False
    assert status.name == "gemini"


def test_gemini_fallback_does_not_contaminate_pipeline_and_ui_emits_warning(tmp_path):
    """
    Verify fallback responses pass cleanly through ConversationManager, ConversationAnalyzer,
    EvaluationEngine, FeedbackEngine, and HistoryService without diagnostic contamination,
    while app.render_practice_page surfaces the fallback reason via a separate st.warning().
    """
    secret = "gem-secret-pipeline-777"
    scenario_mgr = ScenarioManager()
    scenario = scenario_mgr.get_scenario_by_id("tech_python_01")
    persona = scenario_mgr.get_persona_by_id(scenario.persona_id)

    provider = GeminiProvider(api_key=secret)
    conv_mgr = ConversationManager(ai_provider=provider)
    session = conv_mgr.start_session(scenario, persona)

    http_err = urllib.error.HTTPError(
        url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
        code=503,
        msg=f"Service Unavailable {secret}",
        hdrs=None,
        fp=io.BytesIO(b""),
    )
    with patch("urllib.request.urlopen", side_effect=http_err):
        session, assistant_msg = conv_mgr.send_user_message(
            session,
            "I would maintain a min-heap of size K to track rolling top-K elements in O(N log K) time.",
            scenario,
            persona,
        )

    assert "HTTP 503" not in assistant_msg.content
    assert "Fallback Notice" not in assistant_msg.content
    assert "[DEMO MODE]" in assistant_msg.content
    assert secret not in assistant_msg.content

    session = conv_mgr.end_session(session)
    analysis = ConversationAnalyzer().analyze(session, scenario, persona)
    evaluation = EvaluationEngine().evaluate(analysis, scenario, persona)
    feedback = FeedbackEngine().generate_feedback(analysis, evaluation, session, scenario, persona)

    repo = HistoryRepository(db_path=str(tmp_path / "gemini_fallback.db"))
    history_svc = HistoryService(repository=repo)
    saved = history_svc.save_completed_session(session, scenario, persona, evaluation, feedback)

    stored_transcript = " ".join(m.content for m in saved.user_facing_messages())
    assert "HTTP 503" not in stored_transcript
    assert "Fallback Notice" not in stored_transcript
    assert "HTTP 503" not in json.dumps(evaluation.to_dict())
    assert "HTTP 503" not in json.dumps(feedback.to_dict())

    # Verify app.render_practice_page displays a separate st.warning() with the reason
    warnings_captured = []

    class _DummyCtx:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _DummySS(dict):
        def __getattr__(self, name):
            return self.get(name)

        def __setattr__(self, name, value):
            self[name] = value

    @contextmanager
    def _ctx(*args, **kwargs):
        yield _DummyCtx()

    dummy_ss = _DummySS({
        "is_practicing": True,
        "active_session": session,
        "conversation_manager": conv_mgr,
        "conversation_analyzer": ConversationAnalyzer(),
        "evaluation_engine": EvaluationEngine(),
        "feedback_engine": FeedbackEngine(),
        "history_service": history_svc,
        "current_analysis": None,
        "current_evaluation": None,
        "current_feedback": None,
        "interaction_mode": "Text",
    })

    with (
        patch.object(app.st, "session_state", dummy_ss),
        patch.object(app.st, "columns", side_effect=lambda spec, **kw: [_DummyCtx() for _ in range(spec if isinstance(spec, int) else len(spec))]),
        patch.object(app.st, "chat_message", side_effect=_ctx),
        patch.object(app.st, "markdown", return_value=None),
        patch.object(app.st, "metric", return_value=None),
        patch.object(app.st, "button", return_value=False),
        patch.object(app.st, "radio", return_value="Text"),
        patch.object(app.st, "warning", side_effect=lambda msg: warnings_captured.append(str(msg))),
    ):
        app.render_practice_page(scenario_mgr)

    assert any("Demo Mode" in w and "HTTP 503" in w for w in warnings_captured)
    assert all(secret not in w for w in warnings_captured)


def test_gemini_secret_redaction_on_unexpected_exception(caplog):
    """Verify API keys inside unexpected exception strings are scrubbed from logs and metadata."""
    secret = "gem-super-secret-do-not-leak-888"
    provider = GeminiProvider(api_key=secret)

    with caplog.at_level(logging.ERROR):
        with patch("urllib.request.urlopen", side_effect=RuntimeError(f"Connection blew up with {secret}")):
            reply = provider.generate_roleplay_response(
                "sys",
                [],
                "Our microservices handle backpressure using bounded queues.",
                {},
            )

    assert secret not in reply
    assert secret not in caplog.text
    assert secret not in (provider.last_fallback_reason or "")
    assert secret not in provider.get_status().status_message


def test_home_navigation_clears_provider_fallback_state():
    """Verify navigating from Home via 'Practice <mode>' clears stale fallback status."""
    provider = GeminiProvider(api_key="gem-secret-home-nav")
    with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
        provider.generate_roleplay_response("sys", [], "We use Redis caching and queues.", {})

    assert provider.last_response_was_fallback is True
    assert provider.get_status().name == "gemini (Demo Fallback)"

    scenario_mgr = ScenarioManager()
    conv_mgr = ConversationManager(ai_provider=provider)

    class _DummyCtx:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _DummySS(dict):
        def __getattr__(self, name):
            return self.get(name)

        def __setattr__(self, name, value):
            self[name] = value

    dummy_ss = _DummySS({
        "nav_page": "Home",
        "selected_mode": "Client Pitch",
        "is_practicing": True,
        "active_session": object(),
        "current_analysis": object(),
        "current_evaluation": object(),
        "ai_provider": provider,
        "conversation_manager": conv_mgr,
    })
    markdown_captured = []
    rerun_calls = []

    with (
        patch.object(app.st, "session_state", dummy_ss),
        patch.object(app.st, "columns", side_effect=lambda spec, **kw: [_DummyCtx() for _ in range(spec if isinstance(spec, int) else len(spec))]),
        patch.object(app.st, "container", side_effect=lambda *a, **kw: _DummyCtx()),
        patch.object(app.st, "markdown", side_effect=lambda txt, **kw: markdown_captured.append(str(txt))),
        patch.object(app.st, "write", return_value=None),
        patch.object(app.st, "caption", return_value=None),
        patch.object(app.st, "button", side_effect=lambda label, **kw: label == "Practice HR Interview"),
        patch.object(app.st, "rerun", side_effect=lambda: rerun_calls.append(True)),
    ):
        app.render_home_page(scenario_mgr)

        assert rerun_calls == [True]
        assert dummy_ss.nav_page == "Practice"
        assert dummy_ss.selected_mode == "HR Interview"
        assert dummy_ss.is_practicing is False
        assert dummy_ss.active_session is None
        assert provider.last_response_was_fallback is False
        assert provider.last_fallback_reason is None
        assert provider.get_status().name == "gemini"

        markdown_captured.clear()
        with (
            patch.object(app.st, "sidebar", _DummyCtx()),
            patch.object(app.st, "radio", return_value="Practice"),
        ):
            app.render_sidebar()

    sidebar_html = "\n".join(markdown_captured)
    assert "DEMO FALLBACK" not in sidebar_html
    assert "GEMINI" in sidebar_html
