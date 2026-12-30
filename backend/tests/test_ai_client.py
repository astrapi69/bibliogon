"""Tests for the multi-provider LLM client."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.ai.llm_client import LLMClient, LLMError, _looks_like_api_key_error

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    return LLMClient(base_url="http://localhost:1234/v1", model="test-model")


@pytest.fixture
def anthropic_client():
    return LLMClient(
        base_url="https://api.anthropic.com/v1",
        model="claude-sonnet-4-20250514",
        api_key="sk-ant-test",
        provider="anthropic",
    )


def _mock_http(post_return=None, get_return=None, post_side_effect=None, get_side_effect=None):
    """Helper to build an httpx.AsyncClient mock."""
    mock = AsyncMock()
    if post_side_effect:
        mock.post = AsyncMock(side_effect=post_side_effect)
    elif post_return:
        mock.post = AsyncMock(return_value=post_return)
    if get_side_effect:
        mock.get = AsyncMock(side_effect=get_side_effect)
    elif get_return:
        mock.get = AsyncMock(return_value=get_return)
    mock.__aenter__ = AsyncMock(return_value=mock)
    mock.__aexit__ = AsyncMock(return_value=False)
    return mock


def _sse_stream(lines: list[str], status_code: int = 200, is_success: bool = True,
                body: str = ""):
    """Build a mock for the httpx ``client.stream()`` context manager."""
    response = MagicMock()
    response.status_code = status_code
    response.is_success = is_success
    response.aread = AsyncMock(return_value=body.encode("utf-8"))

    async def aiter_lines():
        for line in lines:
            yield line

    response.aiter_lines = aiter_lines

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=response)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _mock_streaming_http(stream_cm=None, stream_side_effect=None):
    """Helper to build an httpx.AsyncClient mock for streamed requests.

    ``client.stream(...)`` returns an awaitable context manager, so the mock
    must support ``async with client.stream(...) as response``.
    """
    mock = AsyncMock()
    if stream_side_effect:
        mock.stream = MagicMock(side_effect=stream_side_effect)
    elif stream_cm is not None:
        mock.stream = MagicMock(return_value=stream_cm)
    mock.__aenter__ = AsyncMock(return_value=mock)
    mock.__aexit__ = AsyncMock(return_value=False)
    return mock


# ---------------------------------------------------------------------------
# OpenAI-compatible path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_success(client):
    lines = [
        "data: {\"model\": \"test-model\", \"choices\": [{\"delta\": {\"content\": \"Hello \"}}]}",
        "data: {\"model\": \"test-model\", \"choices\": [{\"delta\": {\"content\": \"world\"}}]}",
        "data: {\"model\": \"test-model\", \"usage\": {\"prompt_tokens\": 10, \"completion_tokens\": 5}}",
        "data: [DONE]",
        "",
    ]

    mock_http = _mock_streaming_http(stream_cm=_sse_stream(lines))
    with patch("httpx.AsyncClient", return_value=mock_http):
        result = await client.chat([{"role": "user", "content": "Hi"}])
        assert result["content"] == "Hello world"
        assert result["model"] == "test-model"
        assert result["usage"]["prompt_tokens"] == 10
        # The request must ask for a stream.
        call_kwargs = mock_http.stream.call_args.kwargs
        assert call_kwargs["json"]["stream"] is True


@pytest.mark.asyncio
async def test_chat_connection_error(client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(stream_side_effect=httpx.ConnectError("refused")),
    ):
        with pytest.raises(LLMError, match="nicht erreichbar"):
            await client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_chat_read_timeout_raises_llm_error(client):
    """A slow-but-alive upstream must surface as a clean LLMError, not a 500.

    Covers both the connection phase and a stall mid-stream: with streaming,
    the read timeout applies to each chunk, so a dead-quiet stream still
    raises a clean error."""
    request = httpx.Request("POST", "http://x")
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_side_effect=httpx.ReadTimeout("timed out", request=request)
        ),
    ):
        with pytest.raises(LLMError, match="zu lange geantwortet"):
            await client.chat([{"role": "user", "content": "Hi"}])


class _StallingStreamResponse:
    """Response that stalls while iterating (mid-stream timeout)."""

    status_code = 200
    is_success = True

    async def aiter_lines(self):
        raise httpx.ReadTimeout("timed out", request=httpx.Request("POST", "http://x"))
        yield  # pragma: no cover

    async def aread(self):
        return b""


@pytest.mark.asyncio
async def test_chat_mid_stream_timeout_raises_llm_error(client):
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=_StallingStreamResponse())
    cm.__aexit__ = AsyncMock(return_value=False)
    mock_http = _mock_streaming_http(stream_cm=cm)
    with patch("httpx.AsyncClient", return_value=mock_http):
        with pytest.raises(LLMError, match="zu lange geantwortet"):
            await client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_chat_anthropic_read_timeout_raises_llm_error(anthropic_client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_side_effect=httpx.ReadTimeout("timed out", request=httpx.Request("POST", "http://x"))
        ),
    ):
        with pytest.raises(LLMError, match="zu lange geantwortet"):
            await anthropic_client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_chat_auth_error(client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream([], status_code=401, is_success=False, body="Unauthorized")
        ),
    ):
        with pytest.raises(LLMError, match="ungültig"):
            await client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_chat_rate_limit(client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream([], status_code=429, is_success=False, body="Too Many Requests")
        ),
    ):
        with pytest.raises(LLMError, match="Rate Limit"):
            await client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_chat_empty_stream_raises(client):
    """A stream that yields no content at all is treated like 'no response'."""
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(stream_cm=_sse_stream(["data: [DONE]", ""])),
    ):
        with pytest.raises(LLMError, match="No response"):
            await client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_generate_with_system_prompt(client):
    lines = ["data: {\"choices\": [{\"delta\": {\"content\": \"Generated text\"}}]}"]

    mock_http = _mock_streaming_http(stream_cm=_sse_stream(lines))
    with patch("httpx.AsyncClient", return_value=mock_http):
        result = await client.generate("Write a poem", system="You are a poet")
        assert result == "Generated text"
        payload = mock_http.stream.call_args.kwargs["json"]
        assert payload["messages"][0]["role"] == "system"
        assert payload["messages"][1]["role"] == "user"


# ---------------------------------------------------------------------------
# Anthropic adapter
# ---------------------------------------------------------------------------


def _anthropic_lines(text_chunks):
    """Build an Anthropic SSE event list for the given text deltas."""
    lines = [
        'data: {"type": "message_start", "message": {"usage": {"input_tokens": 8}}}',
    ]
    for chunk in text_chunks:
        event = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": chunk}}
        lines.append("data: " + json.dumps(event))
    lines.append('data: {"type": "message_delta", "usage": {"output_tokens": 5}}')
    lines.append("data: [DONE]")
    lines.append("")
    return lines

@pytest.mark.asyncio
async def test_anthropic_chat_success(anthropic_client):
    mock_http = _mock_streaming_http(
        stream_cm=_sse_stream(_anthropic_lines(["Hello from ", "Claude"]))
    )
    with patch("httpx.AsyncClient", return_value=mock_http):
        result = await anthropic_client.chat([{"role": "user", "content": "Hi"}])
        assert result["content"] == "Hello from Claude"
        assert result["usage"]["prompt_tokens"] == 8
        assert result["usage"]["completion_tokens"] == 5
        assert result["usage"]["total_tokens"] == 13

        # Verify Anthropic-specific headers
        call_kwargs = mock_http.stream.call_args.kwargs
        headers = call_kwargs["headers"]
        assert headers["x-api-key"] == "sk-ant-test"
        assert "anthropic-version" in headers
        # The request must ask for a stream.
        assert call_kwargs["json"]["stream"] is True


@pytest.mark.asyncio
async def test_anthropic_system_message_extracted(anthropic_client):
    mock_http = _mock_streaming_http(stream_cm=_sse_stream(_anthropic_lines(["response"])))
    with patch("httpx.AsyncClient", return_value=mock_http):
        await anthropic_client.chat(
            [
                {"role": "system", "content": "You are helpful"},
                {"role": "user", "content": "Hi"},
            ]
        )

        payload = mock_http.stream.call_args.kwargs["json"]
        # System should be top-level, not in messages
        assert payload["system"] == "You are helpful"
        assert all(m["role"] != "system" for m in payload["messages"])


@pytest.mark.asyncio
async def test_anthropic_sends_to_messages_endpoint(anthropic_client):
    mock_http = _mock_streaming_http(stream_cm=_sse_stream(_anthropic_lines(["ok"])))
    with patch("httpx.AsyncClient", return_value=mock_http):
        await anthropic_client.chat([{"role": "user", "content": "test"}])

        call = mock_http.stream.call_args
        # ``method`` and ``url`` are passed positionally by the client
        url = (call.args[1] if len(call.args) > 1 else None) or call.kwargs.get("url")
        assert "/messages" in str(url)


@pytest.mark.asyncio
async def test_anthropic_auth_error(anthropic_client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream([], status_code=401, is_success=False, body="Invalid API key")
        ),
    ):
        with pytest.raises(LLMError, match="ungültig"):
            await anthropic_client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_anthropic_rate_limit(anthropic_client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream([], status_code=429, is_success=False, body="Rate limited")
        ),
    ):
        with pytest.raises(LLMError, match="Rate Limit"):
            await anthropic_client.chat([{"role": "user", "content": "Hi"}])


@pytest.mark.asyncio
async def test_anthropic_connection_error(anthropic_client):
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(stream_side_effect=httpx.ConnectError("refused")),
    ):
        with pytest.raises(LLMError, match="nicht erreichbar"):
            await anthropic_client.chat([{"role": "user", "content": "Hi"}])


# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------


def test_provider_auto_detected_from_base_url():
    client = LLMClient(base_url="https://api.anthropic.com/v1")
    assert client.provider == "anthropic"


def test_provider_explicit_overrides_detection():
    client = LLMClient(base_url="https://api.anthropic.com/v1", provider="custom")
    assert client.provider == "custom"


def test_provider_lmstudio_default():
    client = LLMClient()
    assert client.provider == "lmstudio"


# ---------------------------------------------------------------------------
# list_models
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_models_success(client):
    mock_response = MagicMock()
    mock_response.is_success = True
    mock_response.json.return_value = {"data": [{"id": "llama3"}, {"id": "mistral"}]}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        models = await client.list_models()
        assert len(models) == 2
        assert models[0]["id"] == "llama3"


@pytest.mark.asyncio
async def test_list_models_offline(client):
    with patch(
        "httpx.AsyncClient", return_value=_mock_http(get_side_effect=httpx.ConnectError("refused"))
    ):
        models = await client.list_models()
        assert models == []


@pytest.mark.asyncio
async def test_list_models_anthropic_returns_presets(anthropic_client):
    """Anthropic has no /models endpoint, returns preset suggestions instead."""
    models = await anthropic_client.list_models()
    assert len(models) > 0
    model_ids = [m["id"] for m in models]
    assert "claude-sonnet-4-6" in model_ids


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_ok(client):
    mock_response = MagicMock()
    mock_response.is_success = True
    mock_response.status_code = 200
    mock_response.json.return_value = {"data": [{"id": "llama3"}]}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        result = await client.health()
        assert result["status"] == "ok"
        assert "llama3" in result["models"]


@pytest.mark.asyncio
async def test_health_offline(client):
    with patch(
        "httpx.AsyncClient", return_value=_mock_http(get_side_effect=httpx.ConnectError("refused"))
    ):
        result = await client.health()
        assert result["status"] == "offline"


@pytest.mark.asyncio
async def test_health_auth_error(client):
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 401
    mock_response.json.return_value = {}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        result = await client.health()
        assert result["status"] == "auth_error"


@pytest.mark.asyncio
async def test_anthropic_health_success(anthropic_client):
    mock_response = MagicMock()
    mock_response.is_success = True
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "content": [{"type": "text", "text": "h"}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }

    with patch("httpx.AsyncClient", return_value=_mock_http(post_return=mock_response)):
        result = await anthropic_client.health()
        assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_anthropic_health_no_key():
    client = LLMClient(
        base_url="https://api.anthropic.com/v1",
        provider="anthropic",
        api_key="",
    )
    result = await client.health()
    assert result["status"] == "auth_error"


@pytest.mark.asyncio
async def test_anthropic_health_offline(anthropic_client):
    with patch(
        "httpx.AsyncClient", return_value=_mock_http(post_side_effect=httpx.ConnectError("refused"))
    ):
        result = await anthropic_client.health()
        assert result["status"] == "offline"


# ---------------------------------------------------------------------------
# test_connection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_test_connection_success(client):
    mock_response = MagicMock()
    mock_response.is_success = True
    mock_response.status_code = 200
    mock_response.json.return_value = {"data": [{"id": "test"}]}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await client.test_connection()
        assert success is True
        assert error_key == ""
        assert detail == ""


@pytest.mark.asyncio
async def test_test_connection_offline(client):
    with patch(
        "httpx.AsyncClient", return_value=_mock_http(get_side_effect=httpx.ConnectError("refused"))
    ):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "offline"


@pytest.mark.asyncio
async def test_test_connection_timeout(client):
    with patch(
        "httpx.AsyncClient", return_value=_mock_http(get_side_effect=httpx.ReadTimeout("timed out"))
    ):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "timeout"


@pytest.mark.asyncio
async def test_test_connection_auth_error(client):
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 401
    mock_response.json.return_value = {"error": {"message": "Invalid API key"}}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "auth_error"
        assert "Invalid API key" in detail


@pytest.mark.asyncio
async def test_test_connection_model_not_found(client):
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 404
    mock_response.json.return_value = {"error": {"message": "model 'foo' not found"}}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "model_not_found"


@pytest.mark.asyncio
async def test_test_connection_server_error(client):
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 502
    mock_response.json.return_value = {"message": "Bad Gateway"}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "server_error"


@pytest.mark.asyncio
async def test_test_connection_detail_passthrough(anthropic_client):
    """Error detail from the provider is passed through to the caller."""
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 400
    mock_response.json.return_value = {"error": {"message": "max_tokens: must be at least 1"}}

    with patch("httpx.AsyncClient", return_value=_mock_http(post_return=mock_response)):
        success, error_key, detail = await anthropic_client.test_connection()
        assert success is False
        assert error_key == "invalid_request"
        assert "max_tokens" in detail


# ---------------------------------------------------------------------------
# Gemini-style auth failures (HTTP 400 instead of 401/403) - issue #355
# ---------------------------------------------------------------------------


def test_looks_like_api_key_error_detects_gemini_message():
    assert _looks_like_api_key_error("API key not valid. Please pass a valid API key.")
    assert _looks_like_api_key_error("Please pass a valid API key")
    assert _looks_like_api_key_error("Reason: API_KEY_INVALID")
    assert _looks_like_api_key_error('{"error":{"message":"Please pass a valid API key"}}')


def test_looks_like_api_key_error_ignores_unrelated_message():
    assert not _looks_like_api_key_error("max_tokens: must be at least 1")
    assert not _looks_like_api_key_error("model 'foo' not found")
    assert not _looks_like_api_key_error("")


@pytest.mark.asyncio
async def test_test_connection_gemini_invalid_key_400_is_auth_error():
    """Gemini answers 400 INVALID_ARGUMENT for a bad key; classify as auth_error."""
    gemini_client = LLMClient(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-2.0-flash",
        api_key="AIzaWRONG",
        provider="google",
    )
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 400
    mock_response.json.return_value = {
        "error": {
            "code": 400,
            "message": "Please pass a valid API key",
            "status": "INVALID_ARGUMENT",
        }
    }

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await gemini_client.test_connection()
        assert success is False
        assert error_key == "auth_error"
        assert "API key" in detail


@pytest.mark.asyncio
async def test_test_connection_openai_compat_generic_400_stays_invalid_request(client):
    """A non-key 400 on the OpenAI-compatible path stays invalid_request."""
    mock_response = MagicMock()
    mock_response.is_success = False
    mock_response.status_code = 400
    mock_response.json.return_value = {"error": {"message": "temperature must be <= 2"}}

    with patch("httpx.AsyncClient", return_value=_mock_http(get_return=mock_response)):
        success, error_key, detail = await client.test_connection()
        assert success is False
        assert error_key == "invalid_request"


@pytest.mark.asyncio
async def test_chat_gemini_invalid_key_400_raises_key_error():
    """Generation via Gemini with a bad key raises a clear API-key error, not a generic 400."""
    gemini_client = LLMClient(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-2.0-flash",
        api_key="AIzaWRONG",
        provider="google",
    )
    body = '{"error":{"code":400,"message":"Please pass a valid API key","status":"INVALID_ARGUMENT"}}'
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream([], status_code=400, is_success=False, body=body)
        ),
    ):
        with pytest.raises(LLMError, match="API-Schlüssel"):
            await gemini_client.chat([{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_chat_openai_compat_generic_400_stays_generic(client):
    """A non-key 400 on the chat path keeps the generic LLM API error message."""
    with patch(
        "httpx.AsyncClient",
        return_value=_mock_streaming_http(
            stream_cm=_sse_stream(
                [], status_code=400, is_success=False, body='{"error":{"message":"temperature must be <= 2"}}'
            )
        ),
    ):
        with pytest.raises(LLMError, match="LLM API error: 400"):
            await client.chat([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------


def test_client_defaults():
    c = LLMClient()
    assert "1234" in c.base_url
    assert c.temperature == 0.7
    assert c.max_tokens == 2048


def test_client_custom_config():
    c = LLMClient(
        base_url="http://myserver:8080/v1",
        model="gpt-4",
        temperature=0.1,
        api_key="sk-123",
    )
    assert "myserver" in c.base_url
    assert c.model == "gpt-4"
    assert c.api_key == "sk-123"
