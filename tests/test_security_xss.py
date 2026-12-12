"""
Phase 9A — XSS Security Regression Tests for Pitch Practice Partner.

Verifies that untrusted dynamic text (user transcripts, AI-generated responses,
feedback/evidence text, persona/scenario definitions, provider metadata, and
analytics labels) is HTML-escaped before insertion into unsafe_allow_html=True
blocks, while legitimate static HTML templates and CSS remain intact.
"""

from contextlib import contextmanager
from html.parser import HTMLParser
from typing import List, Tuple
from unittest.mock import patch

import pytest

import app
from src.ai.provider import ProviderStatus
from src.conversation.conversation_models import PracticeSession, SessionStatus
from src.evaluation.evaluation_engine import EvaluationEngine
from src.evaluation.evaluation_models import EvaluationResult, ScoreDimension
from src.feedback.feedback_engine import FeedbackEngine
from src.feedback.feedback_models import (
    EvidenceType,
    FeedbackItem,
    FeedbackPriority,
    FeedbackResult,
    ImprovementFeedbackItem,
    PracticeAction,
    StrengthFeedbackItem,
)
from src.history.analytics import AnalyticsService
from src.history.history_models import HistoricalSession
from src.history.history_repository import HistoryRepository
from src.history.history_service import HistoryService
from src.intelligence.conversation_analyzer import ConversationAnalyzer
from src.scenarios.scenario_models import Persona, Scenario


XSS_PAYLOADS = [
    "<script>alert('xss')</script>",
    '<img src=x onerror=alert("xss")>',
    '<svg onload="alert(1)">',
    '"><div onmouseover="alert(1)">hover</div>',
]


class _DummyCtx:
    """Minimal context-manager mock for Streamlit layout primitives."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def write(self, *args, **kwargs):
        pass

    def markdown(self, *args, **kwargs):
        pass


class _DummySessionState(dict):
    def __getattr__(self, name):
        return self.get(name)

    def __setattr__(self, name, value):
        self[name] = value


class _MockStreamlitHarness:
    """Captures all st.markdown calls and stubs Streamlit layout/widget APIs."""

    def __init__(self, session_state=None):
        self.markdown_calls: List[Tuple[str, bool]] = []
        self.session_state = _DummySessionState(session_state or {})

    def unsafe_html_outputs(self) -> List[str]:
        return [body for body, unsafe in self.markdown_calls if unsafe]

    def build_patches(self):
        harness = self

        def fake_markdown(body, unsafe_allow_html=False, **kwargs):
            harness.markdown_calls.append((str(body), bool(unsafe_allow_html)))

        def fake_columns(spec, **kwargs):
            count = spec if isinstance(spec, int) else len(spec)
            return [_DummyCtx() for _ in range(count)]

        def fake_tabs(labels):
            return [_DummyCtx() for _ in labels]

        @contextmanager
        def fake_ctx(*args, **kwargs):
            yield _DummyCtx()

        return [
            patch.object(app.st, "markdown", side_effect=fake_markdown),
            patch.object(app.st, "columns", side_effect=fake_columns),
            patch.object(app.st, "tabs", side_effect=fake_tabs),
            patch.object(app.st, "expander", side_effect=fake_ctx),
            patch.object(app.st, "container", side_effect=fake_ctx),
            patch.object(app.st, "sidebar", new=_DummyCtx()),
            patch.object(app.st, "caption", return_value=None),
            patch.object(app.st, "write", return_value=None),
            patch.object(app.st, "info", return_value=None),
            patch.object(app.st, "warning", return_value=None),
            patch.object(app.st, "error", return_value=None),
            patch.object(app.st, "metric", return_value=None),
            patch.object(app.st, "progress", return_value=None),
            patch.object(app.st, "button", return_value=False),
            patch.object(app.st, "selectbox", side_effect=lambda label, options, index=0, **kw: options[index]),
            patch.object(app.st, "slider", return_value=0),
            patch.object(app.st, "date_input", return_value=None),
            patch.object(app.st, "radio", side_effect=lambda label, options, index=0, **kw: options[index]),
            patch.object(app.st, "line_chart", return_value=None),
            patch.object(app.st, "session_state", harness.session_state),
        ]


def _run_with_harness(fn, *args, session_state=None, **kwargs) -> _MockStreamlitHarness:
    harness = _MockStreamlitHarness(session_state=session_state)
    patches = harness.build_patches()
    for p in patches:
        p.start()
    try:
        fn(*args, **kwargs)
    finally:
        for p in reversed(patches):
            p.stop()
    return harness


class _DOMInspector(HTMLParser):
    """Parses rendered HTML to verify no injected tags or event attributes exist."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.tags: List[str] = []
        self.attrs: List[Tuple[str, str]] = []
        self.text_chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        self.tags.append(tag.lower())
        for k, v in attrs:
            self.attrs.append((k.lower(), (v or "").lower()))

    def handle_data(self, data: str) -> None:
        self.text_chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        self.text_chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.text_chunks.append(f"&#{name};")


def _assert_no_raw_xss(html_outputs: List[str]) -> None:
    joined = "\n".join(html_outputs)
    lower = joined.lower()
    assert "<script" not in lower
    assert "<img " not in lower
    assert "<svg " not in lower

    parser = _DOMInspector()
    parser.feed(joined)
    parser.close()

    forbidden_tags = {"script", "img", "svg", "iframe", "object", "embed"}
    assert not forbidden_tags.intersection(parser.tags), f"Unexpected tags parsed: {parser.tags}"
    for attr_name, attr_val in parser.attrs:
        assert not attr_name.startswith("on"), f"Event handler attribute parsed: {attr_name}={attr_val}"
        assert "javascript:" not in attr_val, f"JS URI attribute parsed: {attr_name}={attr_val}"


# ==============================================================================
# 1. Core Escaping Helper & Static Template Preservation
# ==============================================================================

@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_esc_helper_neutralizes_payloads(payload):
    """Verify _esc neutralizes scripts, tags, event handlers, and quotes."""
    escaped = app._esc(payload)
    assert "<" not in escaped
    assert ">" not in escaped
    assert "&lt;" in escaped
    assert "&gt;" in escaped


def test_esc_handles_none_safely():
    """Verify _esc handles None without crashing."""
    assert app._esc(None) == ""


# ==============================================================================
# 2. User Transcript XSS Propagation (Live + Stored SQLite History)
# ==============================================================================

def test_malicious_transcript_escaped_in_evaluation_and_history(tmp_path):
    """
    Malicious script/img/tag payloads inside user transcripts must be escaped
    in both live Evaluation/Feedback cards and persisted SQLite History detail views.
    """
    payload_script = "<script>alert('transcript_xss')</script>"
    payload_img = '<img src=x onerror=alert("img_xss")>'

    scenario = Scenario(
        id="sec_scen_01",
        name="Security Test Scenario",
        mode="Technical Interview",
        description="Test scenario",
        difficulty="Intermediate",
        persona_id="sec_pers_01",
        expected_topics=["Scalability"],
    )
    persona = Persona(
        id="sec_pers_01",
        name="Evaluator",
        role="Senior Engineer",
        personality="Direct",
        background="Systems",
        objective="Test",
        knowledge_level="Expert",
        communication_style="Concise",
        difficulty="Intermediate",
    )

    session = PracticeSession(
        session_id="xss-transcript-session",
        scenario_id=scenario.id,
        persona_id=persona.id,
        mode=scenario.mode,
        difficulty=scenario.difficulty,
        turn_number=2,
        max_turns=5,
        status=SessionStatus.COMPLETED.value,
    )
    session.add_message("assistant", "How does your architecture handle scaling and latency?")
    session.add_message(
        "user",
        f"We use distributed caching and partitioning {payload_script} {payload_img} for scale and edge case handling.",
    )

    analyzer = ConversationAnalyzer()
    analysis = analyzer.analyze(session, scenario, persona)
    evaluation = EvaluationEngine().evaluate(analysis, scenario, persona)
    feedback = FeedbackEngine().generate_feedback(analysis, evaluation, session, scenario, persona)

    # Render live evaluation report
    live_harness = _run_with_harness(app.render_evaluation_report, evaluation, feedback)
    live_html = live_harness.unsafe_html_outputs()
    assert len(live_html) > 0
    _assert_no_raw_xss(live_html)

    # Legitimate static HTML structure and escaped payload text must both appear
    joined_live = "\n".join(live_html)
    assert '<div class="score-hero-card">' in joined_live
    assert '<div class="feedback-card"' in joined_live
    assert "&lt;script&gt;alert(&#x27;transcript_xss&#x27;)&lt;/script&gt;" in joined_live
    assert "&lt;img src=x onerror=alert(&quot;img_xss&quot;)&gt;" in joined_live

    # Persist to SQLite and render Historical Session Detail (Stored XSS check)
    repo = HistoryRepository(db_path=str(tmp_path / "xss_transcript.db"))
    history_svc = HistoryService(repository=repo)
    history_svc.save_completed_session(
        session=session,
        scenario=scenario,
        persona=persona,
        evaluation=evaluation,
        feedback=feedback,
    )

    hist_harness = _run_with_harness(
        app.render_historical_session_detail,
        session.session_id,
        session_state={"history_service": history_svc},
    )
    hist_html = hist_harness.unsafe_html_outputs()
    assert len(hist_html) > 0
    _assert_no_raw_xss(hist_html)
    joined_hist = "\n".join(hist_html)
    assert '<div class="score-hero-card">' in joined_hist
    assert "&lt;script&gt;alert(&#x27;transcript_xss&#x27;)&lt;/script&gt;" in joined_hist
    assert "&lt;img src=x onerror=alert(&quot;img_xss&quot;)&gt;" in joined_hist


# ==============================================================================
# 3. Malicious AI-Generated Response & Question Extraction Injection
# ==============================================================================

def test_malicious_ai_response_escaped_in_conversation_analysis():
    """
    Malicious HTML/JS inside an AI assistant message (e.g., extracted question)
    must be rendered as escaped text in render_conversation_analysis_report.
    """
    ai_payload = 'Why did you choose Redis <script>alert("ai_xss")</script> <img src=x onerror=alert(2)>?'
    scenario = Scenario(
        id="sec_ai_scen",
        name="AI Response XSS Test",
        mode="Technical Interview",
        description="Desc",
        difficulty="Intermediate",
        expected_topics=["<script>alert('topic')</script>"],
    )
    session = PracticeSession(
        session_id="xss-ai-msg-session",
        scenario_id=scenario.id,
        persona_id="p1",
        mode=scenario.mode,
        difficulty=scenario.difficulty,
        turn_number=1,
        status=SessionStatus.COMPLETED.value,
    )
    session.add_message("assistant", ai_payload)
    session.add_message("user", "Because Redis supports low-latency in-memory operations.")

    analysis = ConversationAnalyzer().analyze(session, scenario, None)
    harness = _run_with_harness(app.render_conversation_analysis_report, analysis)
    html_outputs = harness.unsafe_html_outputs()

    assert len(html_outputs) > 0
    _assert_no_raw_xss(html_outputs)
    joined = "\n".join(html_outputs)
    assert "&lt;script&gt;alert(&#x27;topic&#x27;)&lt;/script&gt;" in joined
    assert "&lt;img src=x onerror=alert(2)&gt;" in joined
    assert '<div class="evidence-card">' in joined


# ==============================================================================
# 4. Malicious AI-Generated Feedback & Evaluation Content
# ==============================================================================

def test_malicious_feedback_fields_escaped_everywhere():
    """
    Malicious payloads injected into feedback summary, priority actions,
    strengths, improvements, and dimension rationales must be neutralized.
    """
    p_script = "<script>alert('fb')</script>"
    p_img = "<img src=x onerror=alert('fb_img')>"
    p_svg = '<svg onload="alert(99)">'

    dim = ScoreDimension(
        name=f"Dim {p_script}",
        score=70.0,
        rationale=f"Rationale {p_img}",
        evidence=[f"Evidence {p_svg}"],
    )
    evaluation = EvaluationResult(
        session_id="xss-fb-session",
        mode=f"Technical Interview {p_script}",
        difficulty=f"Advanced {p_img}",
        overall_score=70.0,
        dimensions=[dim],
        strengths=[f"Strength {p_script}"],
        improvement_areas=[f"Improve {p_img}"],
    )
    feedback = FeedbackResult(
        session_id="xss-fb-session",
        mode=evaluation.mode,
        difficulty=evaluation.difficulty,
        overall_summary=f"Summary {p_script} {p_img}",
        items=[
            FeedbackItem(
                dimension=dim.name,
                status="evaluated",
                what=f"What {p_script}",
                why=f"Why {p_img}",
                evidence=f"Quote {p_svg}",
                impact=f"Impact {p_script}",
                action=f"Action {p_img}",
                score=70.0,
                evidence_type=EvidenceType.TRANSCRIPT_EXCERPT.value,
                source_reference="Turn 1",
                priority=FeedbackPriority.HIGH.value,
            )
        ],
        strengths=[
            StrengthFeedbackItem(
                title=f"Title {p_script}",
                what=f"What {p_img}",
                evidence=f"Raw quote {p_svg}",
                impact=f"Impact {p_script}",
                evidence_type=EvidenceType.TRANSCRIPT_EXCERPT.value,
                source_reference="Turn 1",
            )
        ],
        improvements=[
            ImprovementFeedbackItem(
                title=f"Imp {p_svg}",
                what=f"What {p_script}",
                why=f"Why {p_img}",
                evidence=f"Raw imp {p_script}",
                impact=f"Impact {p_svg}",
                action=f"Action {p_img}",
                priority=FeedbackPriority.HIGH.value,
                evidence_type=EvidenceType.TRANSCRIPT_EXCERPT.value,
                source_reference="Turn 1",
            )
        ],
        priority_actions=[
            PracticeAction(
                title=f"ActTitle {p_script}",
                action=f"ActBody {p_img}",
                scenario_context="Tech",
                priority=FeedbackPriority.HIGH.value,
            )
        ],
    )

    # 1. Live feedback view
    live_harness = _run_with_harness(app.render_evaluation_report, evaluation, feedback)
    live_html = live_harness.unsafe_html_outputs()
    _assert_no_raw_xss(live_html)
    joined = "\n".join(live_html)
    assert "&lt;script&gt;alert(&#x27;fb&#x27;)&lt;/script&gt;" in joined
    assert "&lt;img src=x onerror=alert(&#x27;fb_img&#x27;)&gt;" in joined

    # 2. Fallback view (without FeedbackResult -> uses evaluation.strengths & improvement_areas)
    fallback_harness = _run_with_harness(app.render_evaluation_report, evaluation, None)
    _assert_no_raw_xss(fallback_harness.unsafe_html_outputs())


# ==============================================================================
# 5. Persona & Scenario Field Injection
# ==============================================================================

def test_malicious_persona_and_scenario_escaped_in_practice_and_history(tmp_path):
    """
    Malicious HTML/JS in Scenario and Persona metadata must be escaped in
    Practice setup cards, History cards, and Analytics summaries.
    """
    xss = "<script>alert('meta')</script><img src=x onerror=alert(3)>"
    scenario = Scenario(
        id="xss_scen",
        name=f"Pitch {xss}",
        mode="Client Pitch",
        description=f"Description {xss}",
        difficulty="Intermediate",
        persona_id="xss_pers",
        conversation_goal=f"Goal {xss}",
        expected_topics=[f"Topic {xss}"],
    )
    persona = Persona(
        id="xss_pers",
        name=f"CTO {xss}",
        role=f"Chief Tech Officer {xss}",
        personality=f"Skeptical {xss}",
        background=f"Enterprise {xss}",
        objective=f"Verify ROI {xss}",
        knowledge_level=f"Expert {xss}",
        communication_style=f"Direct {xss}",
        difficulty="Intermediate",
        supported_modes=["Client Pitch"],
    )

    class _FakeScenarioManager:
        def get_scenarios_by_mode(self, mode):
            return [scenario]

        def get_scenario_by_id(self, sid):
            return scenario

        def get_persona_for_scenario(self, sid):
            return persona

    # Practice setup view
    prac_harness = _run_with_harness(
        app.render_practice_page,
        _FakeScenarioManager(),
        session_state={
            "is_practicing": False,
            "selected_mode": "Client Pitch",
            "selected_difficulty": "Intermediate",
            "selected_scenario_id": scenario.id,
            "conversation_manager": None,
            "conversation_analyzer": None,
            "evaluation_engine": None,
        },
    )
    prac_html = prac_harness.unsafe_html_outputs()
    assert len(prac_html) >= 2
    _assert_no_raw_xss(prac_html)
    assert "&lt;script&gt;alert(&#x27;meta&#x27;)&lt;/script&gt;" in "\n".join(prac_html)

    # Persist session with malicious metadata & test History + Analytics rendering
    repo = HistoryRepository(db_path=str(tmp_path / "xss_meta.db"))
    history_svc = HistoryService(repository=repo)
    analytics_svc = AnalyticsService(history_service=history_svc)

    sess = PracticeSession(
        session_id="xss-meta-hist",
        scenario_id=scenario.id,
        persona_id=persona.id,
        mode="Client Pitch",
        difficulty="Intermediate",
        turn_number=1,
        status=SessionStatus.COMPLETED.value,
    )
    sess.add_message("assistant", "Tell me about your ROI?")
    sess.add_message("user", "Our solution reduces cost by 20% with fast onboarding.")

    eval_res = EvaluationResult(
        session_id=sess.session_id,
        mode="Client Pitch",
        difficulty="Intermediate",
        overall_score=80.0,
        dimensions=[ScoreDimension(name=f"Dim {xss}", score=80.0, rationale=f"Rat {xss}")],
        strengths=[f"Strength {xss}"],
        improvement_areas=[f"Improve {xss}"],
    )
    fb_res = FeedbackResult(
        session_id=sess.session_id,
        mode="Client Pitch",
        difficulty="Intermediate",
        overall_summary=f"Summary {xss}",
        strengths=[
            StrengthFeedbackItem(
                title=f"Strong {xss}",
                what=f"What {xss}",
                evidence="Analysis observation: good",
                impact=f"Impact {xss}",
            )
        ],
        improvements=[
            ImprovementFeedbackItem(
                title=f"Improve {xss}",
                what=f"What {xss}",
                why=f"Why {xss}",
                evidence="Analysis observation: improve",
                impact=f"Impact {xss}",
                action=f"Action {xss}",
            )
        ],
    )

    history_svc.save_completed_session(
        session=sess,
        scenario=scenario,
        persona=persona,
        evaluation=eval_res,
        feedback=fb_res,
        interaction_mode=f"voice{xss}",
    )

    # History list page
    hist_list_harness = _run_with_harness(
        app.render_history_page,
        session_state={"history_service": history_svc, "selected_history_session_id": None},
    )
    _assert_no_raw_xss(hist_list_harness.unsafe_html_outputs())

    # Analytics page
    ana_harness = _run_with_harness(
        app.render_analytics_page,
        session_state={"analytics_service": analytics_svc, "history_service": history_svc},
    )
    _assert_no_raw_xss(ana_harness.unsafe_html_outputs())


# ==============================================================================
# 6. Provider Metadata Escaping (Sidebar & Home)
# ==============================================================================

def test_malicious_provider_status_escaped_in_sidebar_and_home():
    """Malicious AI_PROVIDER / AI_MODEL strings must be escaped in sidebar & home banners."""
    xss = '<script>alert("env")</script><img src=x onerror=alert(4)>'

    class _MaliciousProvider:
        def get_status(self):
            return ProviderStatus(
                name=f"Custom {xss}",
                is_connected=True,
                is_demo=False,
                status_message="Connected",
                model_name=f"gpt-{xss}",
            )

    class _EmptyScenarioManager:
        def get_scenarios_by_mode(self, mode):
            return []

        def get_personas_by_mode(self, mode):
            return []

    provider = _MaliciousProvider()
    sb_harness = _run_with_harness(
        app.render_sidebar,
        session_state={"ai_provider": provider, "nav_page": "Home"},
    )
    _assert_no_raw_xss(sb_harness.unsafe_html_outputs())

    home_harness = _run_with_harness(
        app.render_home_page,
        _EmptyScenarioManager(),
        session_state={"ai_provider": provider},
    )
    _assert_no_raw_xss(home_harness.unsafe_html_outputs())


# ==============================================================================
# 7. Historical Fallback & Analytics Comparison Coverage
# ==============================================================================

def test_historical_session_detail_fallback_blocks_escape_xss():
    """
    Verify fallback branches in render_historical_session_detail escape XSS
    when session.dimensions is empty and session.feedback is None.
    """
    p_script = "<script>alert('hist_fb')</script>"
    p_img = '<img src=x onerror=alert("hist_fb_img")>'

    fallback_eval = EvaluationResult(
        session_id="xss-hist-fallback",
        mode=f"HR Interview {p_script}",
        difficulty=f"Intermediate {p_img}",
        overall_score=72.5,
        dimensions=[
            ScoreDimension(
                name=f"FallbackDim {p_script}",
                score=72.5,
                rationale=f"Fallback rationale {p_img}",
            )
        ],
        strengths=[f"Fallback strength {p_script}"],
        improvement_areas=[f"Fallback improvement {p_img}"],
    )
    hist_session = HistoricalSession(
        session_id="xss-hist-fallback",
        created_at="2026-09-01T10:00:00",
        completed_at="2026-09-01T10:05:00",
        mode=f"HR Interview {p_script}",
        scenario_id="s_fb",
        scenario_name=f"Fallback Scenario {p_script}",
        persona_id="p_fb",
        persona_name=f"Fallback Persona {p_img}",
        difficulty=f"Intermediate {p_img}",
        turn_count=2,
        overall_score=72.5,
        dimensions=[],
        evaluation=fallback_eval,
        feedback=None,
    )

    class _FallbackHistoryService:
        def get_session(self, session_id):
            return hist_session

    harness = _run_with_harness(
        app.render_historical_session_detail,
        hist_session.session_id,
        session_state={"history_service": _FallbackHistoryService()},
    )
    html_outputs = harness.unsafe_html_outputs()
    assert len(html_outputs) > 0
    _assert_no_raw_xss(html_outputs)

    joined = "\n".join(html_outputs)
    assert "&lt;script&gt;alert(&#x27;hist_fb&#x27;)&lt;/script&gt;" in joined
    assert "&lt;img src=x onerror=alert(&quot;hist_fb_img&quot;)&gt;" in joined
    assert '<div class="dimension-card">' in joined
    assert '<div class="strength-item">' in joined
    assert '<div class="improve-item">' in joined


def test_analytics_side_by_side_comparison_escapes_xss(tmp_path):
    """
    Verify render_analytics_page escapes session-controlled payloads in the
    side-by-side comparison hero and dimensional comparison cards (>= 2 sessions).
    """
    p_script = "<script>alert('cmp')</script>"
    p_img = '<img src=x onerror=alert("cmp_img")>'

    repo = HistoryRepository(db_path=str(tmp_path / "xss_compare.db"))
    history_svc = HistoryService(repository=repo)
    analytics_svc = AnalyticsService(history_service=history_svc)

    for idx, (sid, score, payload, ts) in enumerate([
        ("cmp-sess-a", 68.0, p_script, f"2026-09-01 {p_script}"),
        ("cmp-sess-b", 84.0, p_img, f"2026-09-02 {p_img}"),
    ]):
        scen = Scenario(
            id=f"scen_{idx}",
            name=f"Compare Scenario {payload}",
            mode="Technical Interview",
            description="Desc",
            difficulty="Intermediate",
            persona_id=f"pers_{idx}",
        )
        pers = Persona(
            id=f"pers_{idx}",
            name=f"Persona {payload}",
            role="Engineer",
            personality="Direct",
            background="Systems",
            objective="Test",
            knowledge_level="Expert",
            communication_style="Concise",
            difficulty="Intermediate",
        )
        sess = PracticeSession(
            session_id=sid,
            scenario_id=scen.id,
            persona_id=pers.id,
            mode="Technical Interview",
            difficulty="Intermediate",
            turn_number=2,
            started_at="2026-09-01T09:55:00",
            ended_at=ts,
            status=SessionStatus.COMPLETED.value,
        )
        sess.add_message("assistant", "Explain caching?")
        sess.add_message("user", "We use Redis with TTL eviction policies.")

        ev = EvaluationResult(
            session_id=sid,
            mode="Technical Interview",
            difficulty="Intermediate",
            overall_score=score,
            dimensions=[
                ScoreDimension(
                    name=f"Architecture {p_script}",
                    score=score,
                    rationale=f"Rationale {payload}",
                )
            ],
            strengths=[f"Strength {payload}"],
            improvement_areas=[f"Improve {payload}"],
        )
        fb = FeedbackResult(
            session_id=sid,
            mode="Technical Interview",
            difficulty="Intermediate",
            overall_summary=f"Summary {payload}",
        )
        history_svc.save_completed_session(
            session=sess,
            scenario=scen,
            persona=pers,
            evaluation=ev,
            feedback=fb,
        )

    harness = _run_with_harness(
        app.render_analytics_page,
        session_state={"analytics_service": analytics_svc, "history_service": history_svc},
    )
    html_outputs = harness.unsafe_html_outputs()
    assert len(html_outputs) > 0
    _assert_no_raw_xss(html_outputs)

    joined = "\n".join(html_outputs)
    assert "&lt;script&gt;alert(&#x27;cmp&#x27;)&lt;/script&gt;" in joined
    assert "&lt;img src=x onerror=alert(&quot;cmp_img&quot;)&gt;" in joined
    assert "Session A (" in joined and "Session B (" in joined
