"""Integration tests for the Anthropic-proxy messages route."""

import json

import httpx
import pytest
import respx
from litestar import Litestar
from litestar.testing import TestClient

from piighost.components.detector import ExactMatchDetector
from piighost.pipeline import ThreadAnonymizationPipeline

from piighost_api.routes._anthropic_shape import DEFAULT_PLACEHOLDER_NOTE
from piighost_api.routes.anthropic import build_anthropic_router

_DEFAULT = "https://api.anthropic.com/v1"
"""Default upstream URL used when no X-PIIGhost-Upstream header is supplied."""

_HEADERS = {
    "x-api-key": "sk-ant",
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}
"""Minimal Anthropic auth headers sent with every test request."""


@pytest.fixture
def client() -> TestClient:
    """TestClient over a Litestar app with the Anthropic router and a known detector."""
    detector = ExactMatchDetector({"Patrick": "PERSON"})
    pipeline = ThreadAnonymizationPipeline(detector)
    # No placeholder note here: it embeds an example <<PERSON:1>>, which would make
    # the token-presence assertions trivially pass. The note has its own tests.
    router = build_anthropic_router(
        pipeline, default_upstream=_DEFAULT, placeholder_note=None
    )
    app = Litestar(route_handlers=[router])
    return TestClient(app=app)


@respx.mock
def test_upstream_sees_tokens_reply_is_restored(client: TestClient) -> None:
    """The model sees <<PERSON:1>>, never Patrick; the reply is restored."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "Hi <<PERSON:1>>"}],
            },
        )
    )
    response = client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "I am Patrick"}],
        },
    )
    assert response.status_code == 200
    forwarded = route.calls.last.request.content.decode()
    assert "Patrick" not in forwarded
    assert "<<PERSON:1>>" in forwarded
    assert response.json()["content"][0]["text"] == "Hi Patrick"


_SYSTEM = "You are the support assistant of an online shop. You help Patrick."
"""A system prompt the developer wrote, holding a value the detector knows."""


def _opted_in_client(placeholder_note: str | None = None) -> TestClient:
    """A client over a router that de-identifies the system prompt too."""
    pipeline = ThreadAnonymizationPipeline(ExactMatchDetector({"Patrick": "PERSON"}))
    router = build_anthropic_router(
        pipeline,
        default_upstream=_DEFAULT,
        anonymize_system=True,
        placeholder_note=placeholder_note,
    )
    return TestClient(app=Litestar(route_handlers=[router]))


@respx.mock
def test_system_prompt_stays_in_clear_by_default(client: TestClient) -> None:
    """The developer's system prompt reaches the upstream as written."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={"type": "message", "role": "assistant", "content": []},
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "system": _SYSTEM,
            "messages": [{"role": "user", "content": "I am Patrick"}],
        },
    )
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["system"] == _SYSTEM
    assert forwarded["messages"][0]["content"] == "I am <<PERSON:1>>"


@respx.mock
def test_streamed_system_prompt_stays_in_clear_by_default(client: TestClient) -> None:
    """A streamed request also relays the system prompt as written."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            content="event: message_stop\ndata: {}\n\n",
            headers={"content-type": "text/event-stream"},
        )
    )
    with client.stream(
        "POST",
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "stream": True,
            "system": [{"type": "text", "text": _SYSTEM}],
            "messages": [{"role": "user", "content": "I am Patrick"}],
        },
    ) as response:
        b"".join(response.iter_bytes())
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["system"] == [{"type": "text", "text": _SYSTEM}]
    assert forwarded["messages"][0]["content"] == "I am <<PERSON:1>>"


@respx.mock
def test_system_prompt_is_anonymized_when_opted_in() -> None:
    """With anonymize_system, the system prompt is de-identified too."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={"type": "message", "role": "assistant", "content": []},
        )
    )
    with _opted_in_client() as tc:
        tc.post(
            "/anthropic/v1/messages",
            headers=_HEADERS,
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 64,
                "system": "You help Patrick.",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["system"] == "You help <<PERSON:1>>."


@respx.mock
def test_placeholder_note_is_not_anonymized_when_system_is() -> None:
    """The note is injected after de-identification, so it arrives verbatim."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={"type": "message", "role": "assistant", "content": []},
        )
    )
    with _opted_in_client(placeholder_note="Note for Patrick.") as tc:
        tc.post(
            "/anthropic/v1/messages",
            headers=_HEADERS,
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 64,
                "system": "You help Patrick.",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["system"] == "Note for Patrick.\n\nYou help <<PERSON:1>>."


@respx.mock
def test_tool_result_anonymized_and_tool_use_restored(client: TestClient) -> None:
    """A tool_result is anonymized on the way in; a tool_use input is restored back."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={
                "type": "message",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tu_2",
                        "name": "run",
                        "input": {"cmd": "echo <<PERSON:1>>"},
                    }
                ],
            },
        )
    )
    response = client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_1",
                            "content": "Patrick was here",
                        }
                    ],
                }
            ],
        },
    )
    forwarded = route.calls.last.request.content.decode()
    assert "Patrick" not in forwarded
    assert response.json()["content"][0]["input"]["cmd"] == "echo Patrick"


@respx.mock
def test_image_block_passthrough(client: TestClient) -> None:
    """Image content blocks pass through to the upstream without modification."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    image = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
    }
    client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": [image]}],
        },
    )
    forwarded = route.calls.last.request.content.decode()
    assert '"data": "AAAA"' in forwarded or '"data":"AAAA"' in forwarded


@respx.mock
def test_default_upstream_used_without_header(client: TestClient) -> None:
    """No X-PIIGhost-Upstream header falls back to the configured default."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert route.called


@respx.mock
def test_upstream_header_overrides_default(client: TestClient) -> None:
    """X-PIIGhost-Upstream header overrides the router's configured default upstream."""
    route = respx.post("https://custom.example/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers={**_HEADERS, "x-piighost-upstream": "https://custom.example/v1"},
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert route.called


@respx.mock
def test_headers_forwarded_and_piighost_dropped(client: TestClient) -> None:
    """Anthropic auth headers are forwarded; PIIGhost-specific headers are stripped."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers={**_HEADERS, "x-piighost-thread-id": "t9"},
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    sent = route.calls.last.request.headers
    assert sent["x-api-key"] == "sk-ant"
    assert sent["anthropic-version"] == "2023-06-01"
    assert "x-piighost-thread-id" not in sent
    assert "x-piighost-upstream" not in sent


@respx.mock
def test_count_tokens_request_is_anonymized(client: TestClient) -> None:
    """count_tokens requests are anonymized before forwarding and the token count is returned."""
    route = respx.post("https://api.anthropic.com/v1/messages/count_tokens").mock(
        return_value=httpx.Response(200, json={"input_tokens": 7})
    )
    response = client.post(
        "/anthropic/v1/messages/count_tokens",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "messages": [{"role": "user", "content": "I am Patrick"}],
        },
    )
    assert response.status_code == 200
    assert response.json()["input_tokens"] == 7
    forwarded = route.calls.last.request.content.decode()
    assert "Patrick" not in forwarded
    assert "<<PERSON:1>>" in forwarded


@respx.mock
def test_stream_restores_token_split_across_deltas(client: TestClient) -> None:
    """A <<PERSON:1>> split over two content_block_delta events is restored."""
    sse = (
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"Hi <<PER"}}\n\n'
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"SON:1>>"}}\n\n'
        "event: message_stop\n"
        'data: {"type":"message_stop"}\n\n'
    )
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, content=sse, headers={"content-type": "text/event-stream"}
        )
    )
    headers = {**_HEADERS, "x-piighost-thread-id": "t1"}
    # Prime the fixed thread so <<PERSON:1>> maps to Patrick.
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, content=sse, headers={"content-type": "text/event-stream"}
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers=headers,
        json={
            "model": "m",
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Patrick"}],
        },
    )
    with client.stream(
        "POST",
        "/anthropic/v1/messages",
        headers=headers,
        json={
            "model": "m",
            "max_tokens": 8,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    ) as response:
        assert response.status_code == 200  # a stream is 200, not the @post default 201
        received = b"".join(response.iter_bytes()).decode()
    assert "Patrick" in received
    assert "<<PERSON" not in received


@respx.mock
def test_system_preserved_when_disabled_and_headers_relayed() -> None:
    """With anonymize_system=False the system stays intact, messages anonymize, OAuth headers relay."""
    detector = ExactMatchDetector({"Patrick": "PERSON"})
    pipeline = ThreadAnonymizationPipeline(detector)
    router = build_anthropic_router(
        pipeline,
        default_upstream=_DEFAULT,
        anonymize_system=False,
        placeholder_note=None,
    )
    app = Litestar(route_handlers=[router])
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    with TestClient(app=app) as tc:
        tc.post(
            "/anthropic/v1/messages",
            headers={
                "authorization": "Bearer oauth",
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "oauth-2025-04-20",
                "user-agent": "claude-cli/1.2.3",
                "content-type": "application/json",
            },
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 64,
                "system": "You help Patrick.",
                "messages": [{"role": "user", "content": "I am Patrick"}],
            },
        )
    forwarded_body = route.calls.last.request.content.decode()
    forwarded_headers = route.calls.last.request.headers
    assert "You help Patrick." in forwarded_body
    assert "I am Patrick" not in forwarded_body
    assert "<<PERSON:1>>" in forwarded_body
    assert forwarded_headers["user-agent"] == "claude-cli/1.2.3"
    assert forwarded_headers["authorization"] == "Bearer oauth"


@respx.mock
def test_placeholder_note_prepended_to_system() -> None:
    """The guidance note, opt-in, is prepended to the system prompt when configured."""
    detector = ExactMatchDetector({"Patrick": "PERSON"})
    pipeline = ThreadAnonymizationPipeline(detector)
    router = build_anthropic_router(
        pipeline, default_upstream=_DEFAULT, placeholder_note=DEFAULT_PLACEHOLDER_NOTE
    )
    app = Litestar(route_handlers=[router])
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    with TestClient(app=app) as tc:
        tc.post(
            "/anthropic/v1/messages",
            headers=_HEADERS,
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 16,
                "system": "You are a helpful assistant.",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
    forwarded = route.calls.last.request.content.decode()
    assert DEFAULT_PLACEHOLDER_NOTE in forwarded
    assert "You are a helpful assistant." in forwarded


@respx.mock
def test_placeholder_note_in_user_message_leaves_system() -> None:
    """With note_placement='user', the note rides in the first user message, system pristine."""
    detector = ExactMatchDetector({"Patrick": "PERSON"})
    pipeline = ThreadAnonymizationPipeline(detector)
    router = build_anthropic_router(
        pipeline,
        default_upstream=_DEFAULT,
        placeholder_note=DEFAULT_PLACEHOLDER_NOTE,
        note_placement="user",
    )
    app = Litestar(route_handlers=[router])
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    with TestClient(app=app) as tc:
        tc.post(
            "/anthropic/v1/messages",
            headers=_HEADERS,
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 16,
                "system": "You are a helpful assistant.",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["system"] == "You are a helpful assistant."
    assert DEFAULT_PLACEHOLDER_NOTE in forwarded["messages"][0]["content"]


@respx.mock
def test_placeholder_note_absent_when_disabled(client: TestClient) -> None:
    """With placeholder_note=None (the fixture), no note reaches the upstream."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    forwarded = route.calls.last.request.content.decode()
    assert "Privacy note" not in forwarded


@respx.mock
def test_query_params_forwarded_to_upstream(client: TestClient) -> None:
    """A query string such as ?beta=true is relayed to the upstream verbatim."""
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200, json={"type": "message", "role": "assistant", "content": []}
        )
    )
    client.post(
        "/anthropic/v1/messages?beta=true",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert "beta=true" in str(route.calls.last.request.url)


@respx.mock
def test_non_stream_relays_retry_after(client: TestClient) -> None:
    """A non-streaming 429 relays retry-after so the client can back off."""
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            429,
            json={"type": "error", "error": {"type": "rate_limit_error"}},
            headers={"retry-after": "12"},
        )
    )
    response = client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 429
    assert response.headers.get("retry-after") == "12"


@respx.mock
def test_streaming_upstream_error_relayed_as_status(client: TestClient) -> None:
    """A streaming request whose upstream errors is relayed as that status, not a 200 stream."""
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            429,
            json={"type": "error", "error": {"type": "rate_limit_error"}},
            headers={"retry-after": "30"},
        )
    )
    response = client.post(
        "/anthropic/v1/messages",
        headers=_HEADERS,
        json={
            "model": "claude-3-5-sonnet",
            "max_tokens": 8,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 429
    assert response.headers.get("retry-after") == "30"


def test_oversized_body_is_refused_with_413() -> None:
    """A body over request_max_body_size is a 413, not a misleading 'must be JSON' 400.

    A coding-agent session grows past the limit; a 400 hides the cause and the
    harness retries the same oversized request forever.
    """
    pipeline = ThreadAnonymizationPipeline(ExactMatchDetector({"Patrick": "PERSON"}))
    router = build_anthropic_router(pipeline, default_upstream=_DEFAULT)
    app = Litestar(route_handlers=[router], request_max_body_size=1_000)
    with TestClient(app=app) as tc:
        response = tc.post(
            "/anthropic/v1/messages",
            headers=_HEADERS,
            json={
                "model": "claude-3-5-sonnet",
                "max_tokens": 8,
                "messages": [{"role": "user", "content": "x" * 2_000}],
            },
        )
    assert response.status_code == 413
