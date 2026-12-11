"""Provider-agnostic LLM wrapper with retry, JSON mode, and structured output."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import urlsplit

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, SecretStr, ValidationError

from devteam.config import LLMConfig, LLMProvider

if TYPE_CHECKING:
    from langchain_core.callbacks import CallbackManagerForLLMRun

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


# ---------------------------------------------------------------------------
# FakeLLM — deterministic chat model for testing
# ---------------------------------------------------------------------------


class FakeLLM(BaseChatModel):
    """A fake LLM that returns pre-canned responses for testing.

    Responses are returned in order. Once exhausted the last response is
    repeated for every subsequent call.
    Responses can be strings, dicts, or Pydantic models.
    """

    responses: list[Any]
    call_count: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(
        self,
        messages: list[BaseMessage],  # noqa: ARG002 - signature imposed by BaseChatModel
        stop: list[str] | None = None,  # noqa: ARG002
        run_manager: CallbackManagerForLLMRun | None = None,  # noqa: ARG002
        **kwargs: Any,  # noqa: ARG002
    ) -> ChatResult:
        if not self.responses:
            response_val: Any = "Fake response"
        elif self.call_count >= len(self.responses):
            response_val = self.responses[-1]
        else:
            response_val = self.responses[self.call_count]
        self.call_count += 1

        if isinstance(response_val, BaseModel):
            content = response_val.model_dump_json()
        elif isinstance(response_val, dict):
            content = json.dumps(response_val)
        else:
            content = str(response_val)

        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=content))],
        )

    def with_structured_output(
        self,
        schema: type[T] | dict[str, Any],
        *,
        _include_raw: bool = False,
        **_kwargs: Any,
    ) -> Any:
        """Provide a structured output runnable for testing."""

        def _invoke_structured(messages: Any) -> Any:
            result = self.invoke(messages)
            text = result.content if isinstance(result.content, str) else str(result.content)
            if isinstance(schema, type) and issubclass(schema, BaseModel):
                return schema.model_validate_json(text)
            if isinstance(text, str):
                return json.loads(text)
            return text

        return RunnableLambda(_invoke_structured)

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"responses": [str(r) for r in self.responses]}


# ---------------------------------------------------------------------------
# Factory — build a LangChain chat model from our config
# ---------------------------------------------------------------------------


def create_chat_model(config: LLMConfig) -> BaseChatModel:
    """Create a LangChain chat model based on the provider configuration."""
    if config.provider == LLMProvider.FAKE:
        return FakeLLM(responses=["Fake response"])
    if config.provider == LLMProvider.AZURE_OPENAI:
        from langchain_openai import ChatOpenAI  # noqa: PLC0415

        if not config.api_key.strip():
            msg = "AZURE_OPENAI_API_KEY is required for the Azure OpenAI provider"
            raise ValueError(msg)

        endpoint = urlsplit(config.azure_endpoint.strip().rstrip("/"))
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.path not in ("", "/openai/v1")
            or endpoint.query
            or endpoint.fragment
        ):
            msg = "AZURE_OPENAI_ENDPOINT must be an HTTPS resource URL or its /openai/v1/ endpoint"
            raise ValueError(msg)

        return ChatOpenAI(
            model=config.model,
            api_key=SecretStr(config.api_key),
            base_url=f"{endpoint.scheme}://{endpoint.netloc}/openai/v1/",
            use_responses_api=False,
            max_retries=config.max_retries,
            timeout=config.request_timeout,
        )

    if config.provider == LLMProvider.FREELLMAPI:
        from langchain_openai import ChatOpenAI  # noqa: PLC0415

        if not config.api_key.strip():
            msg = "FREELLMAPI_API_KEY is required for the FreeLLMAPI provider"
            raise ValueError(msg)

        endpoint = config.freellmapi_endpoint.strip() or "http://127.0.0.1:31415"
        base_url = f"{endpoint.rstrip('/').removesuffix('/v1')}/v1/"
        return ChatOpenAI(
            model=config.model,
            api_key=SecretStr(config.api_key),
            base_url=base_url,
            use_responses_api=False,
            temperature=config.temperature,
            max_retries=config.max_retries,
            timeout=config.request_timeout,
        )

    if config.provider == LLMProvider.OPENAI:
        from langchain_openai import ChatOpenAI  # noqa: PLC0415

        return ChatOpenAI(
            model=config.model,
            api_key=config.api_key,  # type: ignore[arg-type]
            temperature=config.temperature,
            max_retries=config.max_retries,
            timeout=config.request_timeout,
        )

    if config.provider == LLMProvider.ANTHROPIC:
        from langchain_anthropic import ChatAnthropic  # noqa: PLC0415

        return ChatAnthropic(
            model_name=config.model,
            api_key=SecretStr(config.api_key),
            temperature=config.temperature,
            max_retries=config.max_retries,
            timeout=config.request_timeout,
            stop=None,
        )

    if config.provider == LLMProvider.GOOGLE:
        from langchain_google_genai import ChatGoogleGenerativeAI  # noqa: PLC0415

        return ChatGoogleGenerativeAI(
            model=config.model,
            google_api_key=config.api_key,
            temperature=config.temperature,
            max_retries=config.max_retries,
            request_timeout=config.request_timeout,
        )

    msg = f"Unsupported LLM provider: {config.provider}"
    raise ValueError(msg)


# ---------------------------------------------------------------------------
# LLMClient — high-level wrapper
# ---------------------------------------------------------------------------


class LLMClient:
    """Provider-agnostic LLM client with retry logic and structured output.

    Wraps a LangChain ``BaseChatModel`` and adds:

    * Automatic retry with exponential back-off on transient errors.
    * ``json_mode`` convenience flag.
    * ``generate_structured`` for Pydantic-validated responses with
      validation-error feedback retries.
    """

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.model = create_chat_model(config)
        self._total_tokens_used: int = 0

    @property
    def total_tokens_used(self) -> int:
        """Cumulative tokens consumed across all calls."""
        return self._total_tokens_used

    # ---- text generation --------------------------------------------------

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
    ) -> str:
        """Generate a plain-text response from the LLM.

        Args:
            prompt: The user/human message.
            system: Optional system message prepended to the conversation.
            json_mode: When ``True``, requests JSON output from the provider
                       (not all providers support this).

        Returns:
            The assistant's response text.
        """
        messages = _build_messages(system, prompt)

        model: Runnable[Any, Any] = self.model
        if json_mode and hasattr(model, "bind"):
            model = model.bind(response_format={"type": "json_object"})

        for attempt in range(self.config.max_retries + 1):
            try:
                result = model.invoke(messages)
                content = result.content if isinstance(result.content, str) else str(result.content)
                self._track_usage(result)
                logger.debug(
                    "LLM response generated",
                    extra={"attempt": attempt, "length": len(content)},
                )
            except Exception:
                if attempt == self.config.max_retries:
                    logger.exception("LLM generation failed after all retries")
                    raise
                wait = 2**attempt
                logger.warning(
                    "LLM call failed, retrying in %ds (attempt %d/%d)",
                    wait,
                    attempt + 1,
                    self.config.max_retries,
                )
                time.sleep(wait)
            else:
                return content

        msg = "Unreachable"
        raise RuntimeError(msg)

    # ---- structured (Pydantic) generation ---------------------------------

    def generate_structured(
        self,
        prompt: str,
        output_schema: type[T],
        *,
        system: str | None = None,
    ) -> T:
        """Generate a structured response validated against a Pydantic model.

        Uses ``with_structured_output`` when available on the model,
        otherwise falls back to generating JSON with schema validation.
        On validation failure the error is fed back to the LLM for correction
        (up to ``config.max_retries`` times).

        Args:
            prompt: The user/human message.
            output_schema: A Pydantic ``BaseModel`` subclass to validate against.
            system: Optional system message.

        Returns:
            An instance of ``output_schema``.
        """
        prompted_json = self.config.provider in (LLMProvider.AZURE_OPENAI, LLMProvider.FREELLMAPI)
        structured_model = None
        if prompted_json:
            # Azure strict schemas cannot represent open maps. FreeLLMAPI can route to
            # models without native JSON mode, so prompt for JSON there.
            structured_model = (
                self.model.bind(response_format={"type": "json_object"})
                if self.config.provider == LLMProvider.AZURE_OPENAI
                else self.model
            )
            prompt += _json_instruction(output_schema)
        elif hasattr(self.model, "with_structured_output"):
            try:
                structured_model = self.model.with_structured_output(output_schema)
            except NotImplementedError:
                structured_model = None

        messages = _build_messages(system, prompt)
        if structured_model is not None:
            for attempt in range(self.config.max_retries + 1):
                try:
                    result = structured_model.invoke(messages)
                    if prompted_json:
                        self._track_usage(result)
                        content = re.sub(
                            r"\A\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*\Z",
                            r"\1",
                            result.content,
                            flags=re.DOTALL | re.IGNORECASE,
                        )
                        return output_schema.model_validate_json(content)
                    if isinstance(result, output_schema):
                        return result
                    return output_schema.model_validate(result)
                except (ValidationError, Exception) as exc:
                    if attempt == self.config.max_retries:
                        logger.exception("Structured generation failed after all retries")
                        raise
                    error_msg = str(exc)
                    logger.warning(
                        "Structured output validation failed (attempt %d/%d): %s",
                        attempt + 1,
                        self.config.max_retries,
                        error_msg,
                    )
                    messages.append(AIMessage(content="(previous attempt failed)"))
                    messages.append(
                        HumanMessage(
                            content=(
                                f"Your previous output was invalid: {error_msg}\n"
                                "Please try again, producing valid output matching the schema."
                            ),
                        ),
                    )
                    wait = 0.05 * (2**attempt)
                    time.sleep(wait)

        # Fallback: prompt with schema and parse JSON
        json_instruction = _json_instruction(output_schema)
        for attempt in range(self.config.max_retries + 1):
            try:
                raw_text = self.generate(
                    prompt + (json_instruction if attempt == 0 else ""),
                    system=system,
                    json_mode=True,
                )
                return output_schema.model_validate_json(raw_text)
            except (ValidationError, Exception) as exc:
                if attempt == self.config.max_retries:
                    logger.exception("Structured fallback failed after all retries")
                    raise
                error_msg = str(exc)
                logger.warning(
                    "Structured fallback validation failed (attempt %d/%d): %s",
                    attempt + 1,
                    self.config.max_retries,
                    error_msg,
                )
                wait = 0.05 * (2**attempt)
                time.sleep(wait)

        msg = "Failed to generate structured output"
        raise RuntimeError(msg)

    # ---- internals --------------------------------------------------------

    def _track_usage(self, result: Any) -> None:
        """Accumulate token usage when the provider reports it."""
        usage = getattr(result, "usage_metadata", None)
        if usage and isinstance(usage, dict):
            self._total_tokens_used += usage.get("total_tokens", 0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _json_instruction(output_schema: type[BaseModel]) -> str:
    return (
        f"\n\nRespond with a valid JSON object matching this schema:\n"
        f"{json.dumps(output_schema.model_json_schema())}"
    )


def _build_messages(system: str | None, prompt: str) -> list[BaseMessage]:
    """Assemble the message list for a single LLM call."""
    messages: list[BaseMessage] = []
    if system:
        messages.append(SystemMessage(content=system))
    messages.append(HumanMessage(content=prompt))
    return messages
