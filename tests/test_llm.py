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


def test_subject_fragment_rejects_line_breaks():
    for line_break in ("\n", "\r", "\u2028", "\u2029"):
        invalid = payload()
        invalid["messages"]["invitation"]["subject_fragment"] = f"案内{line_break}続き"
        with pytest.raises(ValidationError):
            llm.AudienceGeneration.model_validate(invalid)


def test_non_stop_refusal_and_tool_calls_are_never_cached():
    variants = [
        response(finish_reason="content_filter"),
        response(finish_reason="tool_calls"),
        SimpleNamespace(
            _request_id="req-refusal",
            choices=[SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(
                    content=json.dumps(payload()), refusal="cannot", tool_calls=None
                ),
            )],
        ),
        SimpleNamespace(
            _request_id="req-tool",
            choices=[SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(
                    content=json.dumps(payload()),
                    refusal=None,
                    tool_calls=[SimpleNamespace(id="tool-id")],
                ),
            )],
        ),
    ]
    for variant in variants:
        cache = {}
        result = run(Client(variant), audiences=["partner"], cache=cache)
        assert result.successes == {}
        assert result.failures["partner"].kind == "incomplete_response"
        assert result.additional_attempts == 0
        assert cache == {}


def test_invalid_metadata_is_omitted_without_losing_valid_text():
    malformed = response()
    malformed._request_id = "bad\nrequest"
    malformed.usage = SimpleNamespace(
        prompt_tokens=True, completion_tokens=-1, total_tokens="200"
    )
    result = run(Client(malformed), audiences=["partner"])
    assert result.complete
    metadata = result.response_metadata["partner"]
    assert metadata.request_id is None
    assert metadata.usage is None


def test_raw_header_metadata_is_bounded_and_cost_currency_stays_paired():
    parsed = response()
    parsed._request_id = "bad\nrequest"
    generated, metadata = llm._parse_response(
        parsed,
        "partner",
        headers={
            "X-Request-ID": " req-from-header ",
            "X-Model": "moonshotai/kimi-k3.1-pro",
            "X-Inference-Ms": "123",
            "X-Cost": "0.0123",
            "X-Cost-Currency": "USD",
        },
        response_format="json_object",
    )
    assert generated.audience == "partner"
    assert metadata.model_dump(mode="json") == {
        "request_id": "req-from-header",
        "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
        "response_format": "json_object",
        "model": "moonshotai/kimi-k3.1-pro",
        "inference_ms": 123,
        "cost": "0.0123",
        "cost_currency": "usd",
    }
    for bad_cost in ("NaN", "-1", "9" * 100, "not-a-number"):
        metadata = llm._parse_response(
            response(), "partner",
            headers={"X-Cost": bad_cost, "X-Cost-Currency": "usd"},
        )[1]
        assert metadata.cost is None
        assert metadata.cost_currency is None
    generated, metadata = llm._parse_response(
        response(), "partner",
        headers={"X-Cost": "0.1", "X-Cost-Currency": ["usd"]},
    )
    assert generated.audience == "partner"
    assert metadata.cost is None
    assert metadata.cost_currency is None


def test_compatibility_fallback_is_shared_without_using_retry_budget(monkeypatch):
    monkeypatch.setattr(llm, "MAX_CONCURRENCY", 1)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise BadRequest("response_format json_schema is unsupported")
        if len(calls) == 2:
            raise BadRequest("unknown parameter max_completion_tokens")
        audience = kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        return response(audience)

    result = run(Client(create))
    assert result.complete
    assert result.api_calls == 6
    assert result.additional_attempts == 0
    assert result.response_metadata["partner"].response_format == "json_object"
    assert result.response_metadata["speaker"].response_format == "json_object"
    for kwargs in calls[2:]:
        assert kwargs["response_format"] == {"type": "json_object"}
        assert kwargs["max_tokens"] == 4096
        assert "max_completion_tokens" not in kwargs


def test_late_old_token_parameter_success_does_not_rewind_compatibility(monkeypatch):
    monkeypatch.setattr(llm, "MAX_CONCURRENCY", 2)
    first_started = asyncio.Event()
    allow_first_return = asyncio.Event()
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        audience = kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        if audience == "partner":
            first_started.set()
            await allow_first_return.wait()
            return response(audience)
        if audience == "employee" and "max_completion_tokens" in kwargs:
            await first_started.wait()
            raise BadRequest("unknown parameter max_completion_tokens")
        if audience == "employee":
            allow_first_return.set()
        return response(audience)

    result = run(Client(create))
    assert result.complete
    later = [kwargs for kwargs in calls if "manager" in kwargs["messages"][0]["content"]]
    assert all(kwargs["max_tokens"] == 4096 for kwargs in later)
    assert all("max_completion_tokens" not in kwargs for kwargs in later)


def test_sdk_timeout_is_classified_as_timeout():
    import openai
    import httpx2

    error = openai.APITimeoutError(request=httpx2.Request("POST", "https://example.test/v1/chat/completions"))
    assert llm._classify(error) == "timeout"
    assert llm._is_transient(error) is False


def test_openai_361_nonstream_mock_transport_exposes_raw_metadata_and_metrics():
    import httpx2
    import openai

    requests = []

    def handler(request):
        requests.append(request)
        body = json.loads(request.content)
        audience = body["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        body_payload = payload(audience)
        return httpx2.Response(
            200,
            request=request,
            headers={
                "X-Request-ID": f"req-{audience}",
                "X-Model": "moonshotai/kimi-k3.1-pro",
                "X-Inference-Ms": "42",
                "X-Cost": "0.0042",
                "X-Cost-Currency": "jpy",
            },
            json={
                "id": f"chat-{audience}",
                "object": "chat.completion",
                "created": 1,
                "model": "moonshotai/kimi-k3.1-pro",
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(body_payload, ensure_ascii=False),
                    },
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
        )

    async def exercise():
        transport = httpx2.MockTransport(handler)
        async with httpx2.AsyncClient(transport=transport) as http_client:
            client = openai.AsyncOpenAI(
                api_key="dummy-mock-only",
                base_url="https://api.aiand.com/v1",
                http_client=http_client,
                max_retries=0,
            )
            result = await llm.agenerate_message_parts(client=client, cache={})
            # モックでSDK現物の raw/parse 形も直接固定する。
            raw = await client.chat.completions.with_raw_response.create(
                model=llm.MODEL_ID,
                messages=llm._messages(llm.GenerationContext(), "partner"),
            )
            parsed = raw.parse()
            assert parsed._request_id == "req-partner"
            assert raw.headers["X-Inference-Ms"] == "42"
            raw_result, raw_metadata = llm._parse_response(
                parsed, "partner", headers=raw.headers, response_format="json_object"
            )
            assert raw_result.audience == "partner"
            assert raw_metadata.inference_ms == 42
            assert raw_metadata.cost == llm.Decimal("0.0042")
            assert raw_metadata.cost_currency == "jpy"
            return result

    result = asyncio.run(exercise())
    assert result.complete
    assert len(requests) == 5
    metadata = result.response_metadata["partner"]
    assert metadata.request_id == "req-partner"
    assert metadata.response_format == "json_schema"
    # 呼出し側が作ったSDKへはヘッダーを追加しない。
    assert all("X-Aiand-Metrics" not in request.headers for request in requests)
    assert all(request.headers.get("stream") != "true" for request in requests)


def test_owned_public_client_opts_into_metrics_without_network(monkeypatch):
    import httpx2
    import openai

    requests = []
    def handler(request):
        requests.append(request)
        body = json.loads(request.content)
        audience = body["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        return httpx2.Response(
            200,
            request=request,
            headers={
                "X-Request-ID": "req-owned-public",
                "X-Model": llm.MODEL_ID,
                "X-Inference-Ms": "55",
                "X-Cost": "0.0055",
                "X-Cost-Currency": "usd",
            },
            json={
                "id": "chat", "object": "chat.completion", "created": 1, "model": llm.MODEL_ID,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(payload(audience)),
                }}],
            },
        )

    transport = httpx2.MockTransport(handler)
    http_client = httpx2.AsyncClient(transport=transport)
    real_constructor = openai.AsyncOpenAI
    def factory(**kwargs):
        assert kwargs["default_headers"] == {"X-Aiand-Metrics": "true"}
        return real_constructor(**kwargs, http_client=http_client)

    monkeypatch.setattr(openai, "AsyncOpenAI", factory)
    monkeypatch.setenv("AIAND_BASE_URL", "https://api.aiand.com/v1")
    monkeypatch.setenv("AIAND_API_KEY", "dummy-mock-only")
    result = asyncio.run(llm.agenerate_message_parts(audiences=["partner"], cache={}))
    asyncio.run(http_client.aclose())
    assert result.complete
    assert requests[0].headers["X-Aiand-Metrics"] == "true"
    assert json.loads(requests[0].content).get("stream") is not True
    assert result.elapsed_seconds >= 0
    metadata = result.response_metadata["partner"]
    assert metadata.request_id == "req-owned-public"
    assert metadata.inference_ms == 55
    assert metadata.cost == llm.Decimal("0.0055")
    assert metadata.cost_currency == "usd"


def test_invalid_schema_400_does_not_trigger_compatibility_fallback():
    client = Client(BadRequest(
        "Invalid schema for response_format: keyword patternProperties is unsupported"
    ))
    result = run(client, audiences=["partner"])
    assert len(client.create.calls) == 1
    assert result.failures["partner"].kind == "api_error"
    assert result.additional_attempts == 0


def test_explicit_unsupported_response_format_uses_second_format():
    client = Client([BadRequest("Unsupported parameter: response_format"), response()])
    result = run(client, audiences=["partner"])
    assert result.complete
    assert len(client.create.calls) == 2
    assert client.create.calls[-1]["response_format"] == {"type": "json_object"}
    assert result.response_metadata["partner"].response_format == "json_object"


def test_structured_sdk_schema_errors_never_fall_back():
    for code, message in (
        (["unsupported_parameter"], "Unsupported parameter: response_format"),
        ("unsupported_value", "Invalid schema for response_format: validation failed"),
    ):
        error = BadRequest(message)
        error.body = {"param": "response_format", "code": code}
        client = Client([error, response()])
        result = run(client, audiences=["partner"])
        assert len(client.create.calls) == 1
        assert result.failures["partner"].kind == "api_error"


def test_structured_sdk_unsupported_parameter_falls_back():
    error = BadRequest("Unsupported parameter: response_format")
    error.body = {"param": "response_format", "code": "unsupported_parameter"}
    client = Client([error, response()])
    result = run(client, audiences=["partner"])
    assert result.complete
    assert len(client.create.calls) == 2


def test_schema_validation_failure_does_not_consume_retry_budget():
    invalid = payload()
    invalid["messages"]["invitation"].pop("opening")
    client = Client(response(content=json.dumps(invalid)))
    result = run(client, audiences=["partner"])
    assert len(client.create.calls) == 1
    assert result.failures["partner"].kind == "validation_error"
    assert result.additional_attempts == 0


def test_generic_injected_mock_only_uses_create():
    from unittest.mock import AsyncMock, MagicMock

    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=response())
    result = run(client, audiences=["partner"])
    assert result.complete
    client.chat.completions.create.assert_awaited_once()
    client.chat.completions.with_raw_response.create.assert_not_called()
