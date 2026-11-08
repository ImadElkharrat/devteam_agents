"""Tests for devteam.llm.client."""

from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ValidationError

from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient, create_chat_model

# -- A small Pydantic model used in structured-output tests -----------------


class SimpleOutput(BaseModel):
    """A trivial model for testing generate_structured."""

    name: str
    value: int


# -- FakeLLM ---------------------------------------------------------------


class TestFakeLLM:
    def test_returns_responses_in_order(self) -> None:
        llm = FakeLLM(responses=["first", "second", "third"])
        msgs = [HumanMessage(content="hi")]

        assert llm.invoke(msgs).content == "first"
        assert llm.invoke(msgs).content == "second"
        assert llm.invoke(msgs).content == "third"

    def test_repeats_last_response_when_exhausted(self) -> None:
        llm = FakeLLM(responses=["only"])
        msgs = [HumanMessage(content="hi")]

        assert llm.invoke(msgs).content == "only"
        assert llm.invoke(msgs).content == "only"
        assert llm.invoke(msgs).content == "only"

    def test_llm_type(self) -> None:
        llm = FakeLLM(responses=["x"])
        assert llm._llm_type == "fake"

    def test_identifying_params(self) -> None:
        llm = FakeLLM(responses=["a", "b"])
        params = llm._identifying_params
        assert params["responses"] == ["a", "b"]

    def test_call_count_tracks(self) -> None:
        llm = FakeLLM(responses=["r1", "r2"])
        msgs = [HumanMessage(content="hi")]
        llm.invoke(msgs)
        llm.invoke(msgs)
        assert llm.call_count == 2

    def test_supports_pydantic_and_dict_responses(self) -> None:
        item = SimpleOutput(name="demo", value=100)
        d = {"name": "dict_demo", "value": 200}
        llm = FakeLLM(responses=[item, d])
        msgs = [HumanMessage(content="hi")]

        r1 = llm.invoke(msgs).content
        r2 = llm.invoke(msgs).content
        assert "demo" in r1
        assert "dict_demo" in r2


# -- create_chat_model ------------------------------------------------------


class TestCreateChatModel:
    def test_fake_provider(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE)
        model = create_chat_model(config)
        assert isinstance(model, FakeLLM)

    def test_unsupported_provider_raises(self) -> None:
        config = LLMConfig.__new__(LLMConfig)
        object.__setattr__(config, "provider", "nonexistent")
        object.__setattr__(config, "model", "x")
        object.__setattr__(config, "api_key", "")
        object.__setattr__(config, "temperature", 0.0)
        object.__setattr__(config, "max_retries", 3)
        object.__setattr__(config, "request_timeout", 120)
        with pytest.raises(ValueError, match="Unsupported"):
            create_chat_model(config)


# -- LLMClient.generate -----------------------------------------------------


class TestLLMClientGenerate:
    def _make_client(self, responses: list[str] | None = None) -> LLMClient:
        config = LLMConfig(provider=LLMProvider.FAKE)
        client = LLMClient(config)
        if responses:
            client.model = FakeLLM(responses=responses)
        return client

    def test_basic_generate(self) -> None:
        client = self._make_client(["Hello, world!"])
        result = client.generate("Say hello")
        assert result == "Hello, world!"

    def test_multiple_calls(self) -> None:
        client = self._make_client(["first", "second"])
        assert client.generate("one") == "first"
        assert client.generate("two") == "second"

    def test_generate_with_system_message(self) -> None:
        client = self._make_client(["response with system"])
        result = client.generate("prompt", system="You are a helpful assistant.")
        assert result == "response with system"

    def test_generate_json_mode(self) -> None:
        client = self._make_client(['{"key": "value"}'])
        result = client.generate("give json", json_mode=True)
        assert '"key"' in result


# -- LLMClient.generate_structured -------------------------------------------


class TestLLMClientGenerateStructured:
    def test_structured_output_with_fake_llm(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE)
        client = LLMClient(config)
        client.model = FakeLLM(responses=['{"name": "agent", "value": 42}'])

        result = client.generate_structured("give structured", SimpleOutput)
        assert isinstance(result, SimpleOutput)
        assert result.name == "agent"
        assert result.value == 42

    def test_structured_output_with_model_instance(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE)
        client = LLMClient(config)
        expected = SimpleOutput(name="direct_instance", value=99)
        client.model = FakeLLM(responses=[expected])

        result = client.generate_structured("give structured", SimpleOutput)
        assert result.name == "direct_instance"
        assert result.value == 99

    def test_structured_output_retry_on_invalid_then_succeed(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE, max_retries=2)
        client = LLMClient(config)
        # First response invalid, second response valid
        client.model = FakeLLM(responses=['{"invalid": true}', '{"name": "fixed", "value": 10}'])

        result = client.generate_structured("give structured", SimpleOutput)
        assert result.name == "fixed"
        assert result.value == 10

    def test_structured_output_exhaust_retries_raises(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE, max_retries=1)
        client = LLMClient(config)
        client.model = FakeLLM(responses=['{"invalid": true}'])

        with pytest.raises(ValidationError):
            client.generate_structured("give structured", SimpleOutput)


# -- Token tracking ---------------------------------------------------------


class TestTokenTracking:
    def test_initial_token_count_is_zero(self) -> None:
        config = LLMConfig(provider=LLMProvider.FAKE)
        client = LLMClient(config)
        assert client.total_tokens_used == 0
