"""
AI Provider abstraction, Demo Mode implementation, and Real Provider foundation for Pitch Practice Partner.
"""

import json
import logging
import socket
import urllib.request
import urllib.error
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple, Union

from src.ai.config import (
    AIConfigurationError,
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL,
    SUPPORTED_REAL_PROVIDERS,
    _read_dotenv_ai_values,
    read_streamlit_secrets,
    resolve_ai_setting,
    validate_ai_config,
)

logger = logging.getLogger(__name__)


@dataclass
class ProviderStatus:
    """Status metadata for an AI provider connection."""
    name: str
    is_connected: bool
    is_demo: bool
    status_message: str
    model_name: str = "demo-deterministic"


class AIProvider(ABC):
    """
    Abstract Base Class for AI conversational role-play providers.
    """

    @abstractmethod
    def get_status(self) -> ProviderStatus:
        """Return the current connection and operational status of the provider."""
        pass

    @abstractmethod
    def generate_roleplay_response(
        self,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
        scenario_context: Dict[str, Any],
    ) -> str:
        """
        Generate a persona-driven role-play response to the candidate's input.
        
        Args:
            system_prompt: Persona background, role, behavioral rules, and constraints.
            conversation_history: List of preceding turn dictionaries [{"role": ..., "content": ...}].
            user_message: The candidate's latest response.
            scenario_context: Metadata including persona details, scenario goals, difficulty, and turn count.
            
        Returns:
            The AI persona's conversational follow-up or reaction.
        """
        pass

    def generate_response(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> str:
        """Backwards-compatible wrapper for single-prompt calls."""
        ctx = context or {}
        return self.generate_roleplay_response(
            system_prompt=ctx.get("system_prompt", ""),
            conversation_history=ctx.get("conversation_history", []),
            user_message=prompt,
            scenario_context=ctx,
        )


class DemoProvider(AIProvider):
    """
    Deterministic, context-aware Demo Mode provider for testing and development.
    
    Generates dynamic persona-specific responses by inspecting the user's actual input,
    the persona's concerns and objection tendencies, and the scenario objectives.
    Does NOT make external API calls or require credentials.
    """

    def __init__(self) -> None:
        self.provider_name = "Demo Mode Provider"

    def get_status(self) -> ProviderStatus:
        """Return the status of the demo provider."""
        return ProviderStatus(
            name="Demo Mode",
            is_connected=False,
            is_demo=True,
            status_message="Demo Mode — AI provider running deterministically without API key.",
            model_name="demo-rule-engine",
        )

    def generate_roleplay_response(
        self,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
        scenario_context: Dict[str, Any],
    ) -> str:
        """
        Generate a dynamic, context-aware demo response reflecting the selected persona,
        the candidate's answer, and the current conversation turn.
        """
        if not user_message or not user_message.strip():
            return "[DEMO MODE] I didn't catch that. Could you please share your response?"

        user_text = user_message.strip()
        user_lower = user_text.lower()

        persona_name = scenario_context.get("persona_name", "Interviewer")
        persona_role = scenario_context.get("persona_role", "Evaluator")
        difficulty = scenario_context.get("difficulty", "Intermediate")
        concerns = scenario_context.get("concerns", [])
        objections = scenario_context.get("objection_types", [])
        turn = scenario_context.get("turn_number", len(conversation_history) // 2 + 1)
        mode = scenario_context.get("mode", "")

        # 1. Check for very brief / vague answers
        if len(user_text.split()) < 6:
            return (
                f"[DEMO MODE] As the {persona_role}, that feels rather brief. "
                f"Could you elaborate with concrete details and explain your underlying rationale?"
            )

        # 2. Contextual keyword & theme detection matching persona concerns
        if any(w in user_lower for w in ["cost", "price", "budget", "roi", "expensive", "investment", "financial"]):
            if "persona_pitch" in str(scenario_context.get("persona_id", "")):
                return (
                    f"[DEMO MODE] You mentioned budget and financial impact. As {persona_name}, "
                    f"what is the expected payback timeline, and how do you calculate the return on investment?"
                )
            return (
                f"[DEMO MODE] You brought up cost considerations. How do you balance financial constraints "
                f"with long-term operational quality?"
            )

        if any(w in user_lower for w in ["security", "privacy", "leakage", "compliance", "gdpr", "vulnerability"]):
            return (
                f"[DEMO MODE] Regarding data security and compliance, what specific safeguards or validation "
                f"protocols do you implement to prevent unauthorized access?"
            )

        if any(w in user_lower for w in ["machine learning", "ml", "ai", "model", "llm", "neural", "deep learning"]):
            return (
                f"[DEMO MODE] You highlighted machine learning capabilities. How do you validate model accuracy, "
                f"and how does your solution handle hallucinations or non-deterministic edge cases?"
            )

        if any(w in user_lower for w in ["architecture", "scale", "latency", "distributed", "cache", "redis", "database"]):
            return (
                f"[DEMO MODE] Looking at the architectural trade-offs you described, how would this design "
                f"scale under a 10x sudden traffic spike, and what is your failover strategy?"
            )

        if any(w in user_lower for w in ["conflict", "disagreement", "team", "engineer", "deadline", "delay", "manage"]):
            return (
                f"[DEMO MODE] That addresses team dynamics. How did you ensure all stakeholders remained aligned, "
                f"and what specific measurable outcome resulted from your intervention?"
            )

        # 3. Dynamic reaction based on difficulty level & persona concerns
        primary_concern = concerns[0] if concerns else "clarity and execution rigor"
        primary_objection = objections[0] if objections else "insufficient evidence"

        if difficulty == "Advanced":
            return (
                f"[DEMO MODE] You stated: \"{user_text[:60]}...\". As {persona_name} ({persona_role}), "
                f"I must push back on that assumption regarding {primary_concern.lower()}. "
                f"What concrete evidence or benchmarks support your position against {primary_objection.lower()}?"
            )
        elif difficulty == "Beginner":
            return (
                f"[DEMO MODE] Thank you for explaining that. Building on what you just shared about \"{user_text[:40]}...\", "
                f"how would you summarize the primary takeaway in one key point?"
            )
        else:  # Intermediate
            return (
                f"[DEMO MODE] I see your point regarding your approach. However, focusing on {primary_concern.lower()}, "
                f"how would you handle unforeseen complications or alternative constraints?"
            )


class RealAIProvider(AIProvider):
    """
    Real AI Provider communicating with OpenAI and OpenAI-compatible `/chat/completions` HTTP APIs.

    Reads credentials from OS environment variables, Streamlit `st.secrets`, and `.env` securely
    and provides robust error handling.
    Native Gemini and Anthropic API formats are not supported directly; use an OpenAI-compatible
    endpoint (`AI_PROVIDER=openai-compatible` with `AI_BASE_URL` and `AI_MODEL`) when needed.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        provider_name: Optional[str] = None,
        model_name: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        if provider_name is not None:
            effective_provider = provider_name
        else:
            raw_provider = resolve_ai_setting(
                "AI_PROVIDER",
                None,
                secrets_map=read_streamlit_secrets(),
                dotenv_map=_read_dotenv_ai_values(),
            )
            cleaned_provider = raw_provider.strip().lower() if isinstance(raw_provider, str) else ""
            effective_provider = cleaned_provider if cleaned_provider and cleaned_provider != "demo" else "openai"

        config = validate_ai_config(
            provider_name=effective_provider,
            api_key=api_key,
            model_name=model_name,
            base_url=base_url,
            require_api_key=False,
        )
        if config.provider_name not in {"openai", "openai-compatible"}:
            raise AIConfigurationError(
                "RealAIProvider supports 'openai' and 'openai-compatible' endpoints only; "
                "use GeminiProvider() for 'gemini' or DemoProvider() for 'demo' mode."
            )

        self.provider_name = config.provider_name
        self.api_key = config.api_key
        self.model_name = config.model_name
        self.base_url = config.base_url
        self._demo_fallback = DemoProvider()

    def __repr__(self) -> str:
        key_state = "***" if self.api_key else "<unset>"
        return (
            f"RealAIProvider(provider_name={self.provider_name!r}, "
            f"model_name={self.model_name!r}, base_url={self.base_url!r}, api_key={key_state!r})"
        )

    def _redact_secret(self, text: str) -> str:
        """Strip any accidental occurrence of the configured API key from diagnostic text."""
        if not text or not self.api_key:
            return text
        return text.replace(self.api_key, "[REDACTED]")

    def get_status(self) -> ProviderStatus:
        """Return operational status of the real provider without exposing credentials."""
        if not self.api_key or not self.api_key.strip():
            return ProviderStatus(
                name=f"{self.provider_name} (Unconfigured)",
                is_connected=False,
                is_demo=True,
                status_message="No API key found in environment (AI_API_KEY). Running with Demo Provider fallback.",
                model_name=self.model_name,
            )

        return ProviderStatus(
            name=self.provider_name,
            is_connected=True,
            is_demo=False,
            status_message=f"Connected to {self.provider_name} API (API key configured, redacted)",
            model_name=self.model_name,
        )

    def generate_roleplay_response(
        self,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
        scenario_context: Dict[str, Any],
    ) -> str:
        """
        Execute API request to an OpenAI-compatible `/chat/completions` endpoint.
        Falls back gracefully to DemoProvider upon failure without exposing secrets.
        """
        if not self.api_key or not self.api_key.strip():
            logger.info("No API key configured for RealAIProvider; using DemoProvider fallback.")
            return self._demo_fallback.generate_roleplay_response(
                system_prompt, conversation_history, user_message, scenario_context
            )

        messages = [{"role": "system", "content": system_prompt}]
        for msg in conversation_history:
            messages.append({"role": msg.get("role", "user"), "content": msg.get("content", "")})
        messages.append({"role": "user", "content": user_message})

        try:
            # Standard OpenAI-compatible chat completions endpoint
            url = f"{self.base_url.rstrip('/')}/chat/completions"
            payload = json.dumps({
                "model": self.model_name,
                "messages": messages,
                "temperature": 0.7,
                "max_tokens": 350,
            }).encode("utf-8")

            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )

            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                choice = result.get("choices", [{}])[0]
                content = choice.get("message", {}).get("content", "").strip()

                if not content:
                    logger.warning("Received empty content from AI provider.")
                    return "[AI Service Error: Empty response received. Falling back to Demo Mode.]\n\n" + self._demo_fallback.generate_roleplay_response(
                        system_prompt, conversation_history, user_message, scenario_context
                    )
                return content

        except urllib.error.HTTPError as e:
            logger.error("HTTP error calling AI provider %s: status %s", self.provider_name, e.code)
            return f"[AI Provider Connection Error ({e.code})]\n\n" + self._demo_fallback.generate_roleplay_response(
                system_prompt, conversation_history, user_message, scenario_context
            )
        except Exception as e:
            safe_err = self._redact_secret(str(e))
            logger.error(
                "Unexpected error communicating with AI provider %s (%s): %s",
                self.provider_name,
                type(e).__name__,
                safe_err,
            )
            return f"[AI Provider Error: {type(e).__name__}]\n\n" + self._demo_fallback.generate_roleplay_response(
                system_prompt, conversation_history, user_message, scenario_context
            )


class GeminiProvider(AIProvider):
    """
    Native Google Gemini API provider using the REST `generateContent` endpoint.

    Uses `x-goog-api-key` header authentication, camelCase REST payload fields
    (`systemInstruction`, `contents`, `generationConfig`, `maxOutputTokens`), and
    normalizes leading assistant greetings for strict `user`/`model` turn alternation.
    Falls back cleanly to DemoProvider without contaminating conversation text.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        config = validate_ai_config(
            provider_name="gemini",
            api_key=api_key,
            model_name=model_name,
            base_url=base_url,
            require_api_key=False,
        )
        self.provider_name = config.provider_name
        self.api_key = config.api_key
        self.model_name = config.model_name or DEFAULT_GEMINI_MODEL
        self.base_url = config.base_url or DEFAULT_GEMINI_BASE_URL
        self._demo_fallback = DemoProvider()
        self.last_response_was_fallback: bool = False
        self.last_fallback_reason: Optional[str] = None

    def __repr__(self) -> str:
        key_state = "***" if self.api_key else "<unset>"
        return (
            f"GeminiProvider(provider_name={self.provider_name!r}, "
            f"model_name={self.model_name!r}, base_url={self.base_url!r}, api_key={key_state!r})"
        )

    def _redact_secret(self, text: str) -> str:
        """Strip any accidental occurrence of the configured API key from diagnostic text."""
        if not text or not self.api_key:
            return text
        return text.replace(self.api_key, "[REDACTED]")

    def get_status(self) -> ProviderStatus:
        """Return operational status of the Gemini provider without exposing credentials."""
        if not self.api_key or not self.api_key.strip():
            return ProviderStatus(
                name="gemini (Unconfigured)",
                is_connected=False,
                is_demo=True,
                status_message="No API key found in environment (AI_API_KEY). Running with Demo Provider fallback.",
                model_name=self.model_name,
            )

        if self.last_response_was_fallback:
            reason = self.last_fallback_reason or "Live AI request unavailable"
            return ProviderStatus(
                name="gemini (Demo Fallback)",
                is_connected=False,
                is_demo=True,
                status_message=f"Gemini fell back to Demo Mode ({reason}).",
                model_name=self.model_name,
            )

        return ProviderStatus(
            name="gemini",
            is_connected=True,
            is_demo=False,
            status_message="Connected to gemini API (API key configured, redacted)",
            model_name=self.model_name,
        )

    def _build_contents(
        self,
        conversation_history: List[Dict[str, str]],
        user_message: str,
    ) -> List[Dict[str, Any]]:
        """
        Convert ConversationManager turn history into Gemini `contents` blocks.

        Ensures:
        - Roles map strictly to `'user'` or `'model'`.
        - Consecutive identical roles are merged into multi-part blocks.
        - A leading `'model'` opening greeting is preceded by a minimal `'user'` anchor
          so `contents` always begins with `'user'` while preserving opening context.
        """
        raw_turns: List[Tuple[str, str]] = []
        for msg in conversation_history:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role", "")).strip().lower()
            content = str(msg.get("content", "")).strip()
            if not content:
                continue
            if role == "assistant":
                raw_turns.append(("model", content))
            elif role == "user":
                raw_turns.append(("user", content))

        clean_user_msg = user_message.strip() if user_message else ""
        if clean_user_msg:
            raw_turns.append(("user", clean_user_msg))

        contents: List[Dict[str, Any]] = []
        for gemini_role, text in raw_turns:
            if contents and contents[-1]["role"] == gemini_role:
                contents[-1]["parts"].append({"text": text})
            else:
                contents.append({"role": gemini_role, "parts": [{"text": text}]})

        if contents and contents[0]["role"] == "model":
            contents.insert(
                0,
                {
                    "role": "user",
                    "parts": [{"text": "Let's begin the practice session."}],
                },
            )

        return contents

    def _build_payload(
        self,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
    ) -> Dict[str, Any]:
        """Build the official camelCase Gemini `generateContent` REST payload."""
        payload: Dict[str, Any] = {
            "contents": self._build_contents(conversation_history, user_message),
            "generationConfig": {
                "temperature": 0.7,
                "maxOutputTokens": 350,
            },
        }
        if system_prompt and system_prompt.strip():
            payload["systemInstruction"] = {
                "parts": [{"text": system_prompt.strip()}]
            }
        return payload

    def _extract_response_text(self, result: Any) -> Tuple[str, Optional[str]]:
        """Extract generated text from a Gemini `generateContent` JSON response."""
        if not isinstance(result, dict):
            return "", "Malformed API response structure"

        candidates = result.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            prompt_feedback = result.get("promptFeedback")
            if isinstance(prompt_feedback, dict) and prompt_feedback.get("blockReason"):
                return "", f"Response blocked ({prompt_feedback['blockReason']})"
            return "", "No candidates returned by Gemini"

        first_candidate = candidates[0]
        if not isinstance(first_candidate, dict):
            return "", "Malformed candidate object in Gemini response"

        content_obj = first_candidate.get("content")
        parts = content_obj.get("parts") if isinstance(content_obj, dict) else None

        text_chunks: List[str] = []
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    text_chunks.append(part["text"])

        combined = "".join(text_chunks).strip()
        if combined:
            return combined, None

        finish_reason = first_candidate.get("finishReason")
        if finish_reason:
            return "", f"Empty response ({finish_reason})"
        return "", "Empty response received from Gemini"

    def _fallback_to_demo(
        self,
        reason: str,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
        scenario_context: Dict[str, Any],
    ) -> str:
        """Record sanitized fallback metadata and return only the clean DemoProvider text."""
        self.last_response_was_fallback = True
        self.last_fallback_reason = self._redact_secret(reason)
        return self._demo_fallback.generate_roleplay_response(
            system_prompt,
            conversation_history,
            user_message,
            scenario_context,
        )

    def generate_roleplay_response(
        self,
        system_prompt: str,
        conversation_history: List[Dict[str, str]],
        user_message: str,
        scenario_context: Dict[str, Any],
    ) -> str:
        """
        Execute a native Gemini `generateContent` request.
        On error, updates fallback metadata and returns clean DemoProvider output.
        """
        if not self.api_key or not self.api_key.strip():
            logger.info("No API key configured for GeminiProvider; using DemoProvider fallback.")
            return self._fallback_to_demo(
                "No API key configured",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )

        if not user_message or not user_message.strip():
            return self._fallback_to_demo(
                "Empty user input",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )

        url = f"{self.base_url.rstrip('/')}/models/{self.model_name}:generateContent"
        payload_bytes = json.dumps(
            self._build_payload(system_prompt, conversation_history, user_message)
        ).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload_bytes,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read().decode("utf-8"))

            text, err_reason = self._extract_response_text(result)
            if not text:
                logger.warning("Gemini API returned unusable content: %s", err_reason)
                return self._fallback_to_demo(
                    err_reason or "Empty response received",
                    system_prompt,
                    conversation_history,
                    user_message,
                    scenario_context,
                )

            self.last_response_was_fallback = False
            self.last_fallback_reason = None
            return text

        except urllib.error.HTTPError as e:
            logger.error("HTTP error calling Gemini API: status %s", e.code)
            return self._fallback_to_demo(
                f"HTTP {e.code} error",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )
        except (TimeoutError, socket.timeout):
            logger.error("Gemini API request timed out.")
            return self._fallback_to_demo(
                "Request timed out",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )
        except urllib.error.URLError as e:
            safe_reason = self._redact_secret(str(getattr(e, "reason", "Network error")))
            logger.error("Network error calling Gemini API (%s): %s", type(e).__name__, safe_reason)
            return self._fallback_to_demo(
                "Network connection error",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )
        except json.JSONDecodeError:
            logger.error("Gemini API returned malformed JSON response.")
            return self._fallback_to_demo(
                "Malformed JSON response",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )
        except Exception as e:
            safe_err = self._redact_secret(str(e))
            logger.error(
                "Unexpected error communicating with Gemini API (%s): %s",
                type(e).__name__,
                safe_err,
            )
            return self._fallback_to_demo(
                f"{type(e).__name__} error",
                system_prompt,
                conversation_history,
                user_message,
                scenario_context,
            )


def get_ai_provider(
    env_path: Optional[Union[str, Path]] = None,
    secrets_mapping: Optional[Mapping[str, Any]] = None,
) -> AIProvider:
    """
    Factory function returning the active AI provider using strict precedence:
    OS environment variables -> Streamlit Secrets -> `<project_root>/.env` -> defaults.
    Resolves configuration via `validate_ai_config` without mutating `os.environ`.
    """
    config = validate_ai_config(
        require_api_key=True,
        env_path=env_path,
        secrets_mapping=secrets_mapping,
    )

    if config.provider_name == "demo":
        return DemoProvider()

    if config.provider_name == "gemini":
        return GeminiProvider(
            api_key=config.api_key,
            model_name=config.model_name,
            base_url=config.base_url,
        )

    return RealAIProvider(
        api_key=config.api_key,
        provider_name=config.provider_name,
        model_name=config.model_name,
        base_url=config.base_url,
    )
