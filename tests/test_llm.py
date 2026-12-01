import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import llm


def payload(audience="partner"):
    parts = {
        kind: {
            "subject_fragment": f"{kind}の件名",
            "opening": "丁寧な導入文です。",
            "closing": "よろしくお願いいたします。",
        }
        for kind in llm.MESSAGE_KINDS
    }
    return {"audience": audience, "messages": parts}


def response(audience="partner", *, content=None, finish_reason="stop"):
    if content is None:
        content = json.dumps(payload(audience), ensure_ascii=False)
    return SimpleNamespace(
        _request_id="req-test-123",
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=80, total_tokens=200),
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ]
    )


class Client:
    def __init__(self, side_effect):
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=llm_async_mock(side_effect))
        )

    @property
    def create(self):
        return self.chat.completions.create


def llm_async_mock(side_effect):
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        if isinstance(side_effect, list):
            value = side_effect[min(len(calls) - 1, len(side_effect) - 1)]
        else:
            value = side_effect
        if isinstance(value, BaseException):
            raise value
        if callable(value):
            value = value(**kwargs)
            if hasattr(value, "__await__"):
                value = await value
        return value

    create.calls = calls
    return create


def successful_client():
    return Client(lambda **kwargs: response(kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]))


def run(client, **kwargs):
    kwargs.setdefault("cache", {})
    return asyncio.run(llm.agenerate_message_parts(client=client, **kwargs))


def test_response_models_require_every_key_and_forbid_extra_and_bad_text():
    valid = payload()
    assert llm.AudienceGeneration.model_validate(valid).audience == "partner"

    for mutate in (
        lambda value: value.update(extra=True),
        lambda value: value["messages"].pop("thanks"),
        lambda value: value["messages"]["invitation"].update(opening="  "),
        lambda value: value["messages"]["invitation"].update(closing="x" * 161),
        lambda value: value["messages"]["invitation"].update(subject_fragment="```json"),
    ):
        invalid = copy.deepcopy(valid)
        mutate(invalid)
        with pytest.raises(ValidationError):
            llm.AudienceGeneration.model_validate(invalid)


def test_generation_context_cannot_receive_person_company_or_date_fields():
    for field in ("name", "company", "date", "recipient"):
        with pytest.raises(ValidationError):
            llm.GenerationContext(**{field: "差し込み禁止"})


def test_generates_four_audiences_and_four_kinds_with_concurrency_two():
    client = successful_client()
    result = run(client, reasoning_effort="low")

    assert result.complete
    assert set(result.successes) == set(llm.AUDIENCES)
    assert result.failures == {}
    assert result.api_calls == 4
    for generated in result.successes.values():
        assert set(type(generated.messages).model_fields) == set(llm.MESSAGE_KINDS)
    for kwargs in client.create.calls:
        assert kwargs["model"] == "moonshotai/kimi-k3.1-pro"
        assert kwargs["max_completion_tokens"] == 4096
        assert "max_tokens" not in kwargs
        assert kwargs["reasoning_effort"] == "low"
        assert kwargs["response_format"]["json_schema"]["strict"] is True
        prompt = kwargs["messages"][1]["content"]
        assert all(word not in prompt for word in ("山田", "株式会社", "2026年"))


def test_concurrency_never_exceeds_two():
    active = 0
    maximum_active = 0

    async def create(**kwargs):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        audience = kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        return response(audience)

    result = run(Client(create))
    assert result.complete
    assert maximum_active == 2


def test_success_metadata_contains_only_request_id_and_token_usage():
    result = run(successful_client(), audiences=["partner"])
    metadata = result.response_metadata["partner"]
    assert metadata.request_id == "req-test-123"
    assert metadata.usage.model_dump() == {
        "prompt_tokens": 120,
        "completion_tokens": 80,
        "total_tokens": 200,
    }
    assert "content" not in metadata.model_dump_json()


def test_unknown_reasoning_effort_is_omitted(monkeypatch):
    monkeypatch.delenv("AIAND_REASONING_EFFORT", raising=False)
    client = successful_client()
    run(client, audiences=["partner"])
    assert "reasoning_effort" not in client.create.calls[0]


def test_cache_is_stable_across_event_changes_but_purpose_or_tone_misses():
    shared_cache = {}
    client = successful_client()
    first = run(
        client,
        audiences=["partner"],
        cache=shared_cache,
        context=llm.GenerationContext(event_description="旧説明"),
    )
    second = run(
        client,
        audiences=["partner"],
        cache=shared_cache,
        context=llm.GenerationContext(event_description="新説明"),
    )
    assert first.cache_hits == 0
    assert second.cache_hits == 1
    assert len(client.create.calls) == 1

    changed = run(client, audiences=["partner"], cache=shared_cache, tone="friendly")
    assert changed.cache_hits == 0
    assert len(client.create.calls) == 2


def test_all_cached_returns_without_client_or_aiand_settings(monkeypatch):
    monkeypatch.delenv("AIAND_BASE_URL", raising=False)
    monkeypatch.delenv("AIAND_API_KEY", raising=False)
    cache = {}
    first = run(successful_client(), cache=cache)
    second = asyncio.run(llm.agenerate_message_parts(cache=cache))
    assert first.api_calls == 4
    assert second.complete
    assert second.cache_hits == 4
    assert second.api_calls == 0


def test_missing_aiand_settings_do_not_fall_back_to_openai(monkeypatch):
    monkeypatch.delenv("AIAND_BASE_URL", raising=False)
    monkeypatch.delenv("AIAND_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-used")
    result = asyncio.run(llm.agenerate_message_parts(audiences=["partner"], cache={}))
    assert result.failures["partner"].kind == "configuration_error"
    assert result.api_calls == 0


def test_cache_key_has_exact_generation_dimensions():
    key = llm.cache_key("model", "v1", "partner", "mail", "polite")
    assert json.loads(key) == ["model", "v1", "partner", "mail", "polite"]


class BadRequest(Exception):
    status_code = 400


class TemporaryFailure(Exception):
    status_code = 503


def test_response_format_and_max_tokens_fallback_only_when_unsupported():
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise BadRequest("json_schema response_format is unsupported")
        if len(calls) == 2:
            raise BadRequest("json_object response_format is unsupported")
        if len(calls) == 3:
            raise BadRequest("unknown parameter max_completion_tokens")
        return response()

    client = Client(create)
    result = run(client, audiences=["partner"])

    assert result.complete
    assert "response_format" not in calls[-1]
    assert "max_completion_tokens" not in calls[-1]
    assert calls[-1]["max_tokens"] == 4096


def test_one_invalid_json_retry_is_shared_across_whole_batch():
    attempts = {}

    def create(**kwargs):
        audience = kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        attempts[audience] = attempts.get(audience, 0) + 1
        if attempts[audience] == 1:
            return SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="not-json"))]
            )
        return response(audience)

    client = Client(create)
    result = run(client)

    assert result.api_calls == 5
    assert result.additional_attempts == 1
    assert len(result.successes) == 1
    assert len(result.failures) == 3
    assert all(failure.kind == "invalid_json" for failure in result.failures.values())


def test_transient_api_failure_uses_the_only_additional_attempt():
    client = Client([TemporaryFailure("temporary"), response()])
    result = run(client, audiences=["partner"])
    assert result.complete
    assert result.api_calls == 2
    assert result.additional_attempts == 1


def test_length_and_empty_content_are_not_successes():
    for kwargs, kind in (
        ({"finish_reason": "length"}, "length"),
        ({"content": ""}, "empty_response"),
    ):
        client = Client(response(**kwargs))
        result = run(client, audiences=["partner"])
        assert result.successes == {}
        assert result.failures["partner"].kind == kind
        assert result.additional_attempts == 0


def test_request_timeout_is_cancellable_and_bounded(monkeypatch):
    monkeypatch.setattr(llm, "REQUEST_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(llm, "BATCH_TIMEOUT_SECONDS", 0.10)

    async def slow(**kwargs):
        await asyncio.sleep(10)

    result = run(Client(slow), audiences=["partner"])
    assert result.failures["partner"].kind == "timeout"
    assert result.elapsed_seconds < 0.10


def test_batch_wall_clock_cancels_other_audiences(monkeypatch):
    monkeypatch.setattr(llm, "REQUEST_TIMEOUT_SECONDS", 10.0)
    monkeypatch.setattr(llm, "BATCH_TIMEOUT_SECONDS", 0.03)

    async def slow(**kwargs):
        await asyncio.sleep(10)

    result = run(Client(slow))
    assert result.successes == {}
    assert set(result.failures) == set(llm.AUDIENCES)
    assert {failure.kind for failure in result.failures.values()} == {"timeout"}
    assert result.elapsed_seconds < 0.15


def test_sync_public_wrapper():
    result = llm.generate_message_parts(
        audiences=["partner"], client=successful_client(), cache={}
    )
    assert result.complete
