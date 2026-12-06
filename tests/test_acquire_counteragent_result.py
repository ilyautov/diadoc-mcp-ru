"""Офлайн-проверка перехода результата приглашения на API V3 через MCP."""
from __future__ import annotations

import json

import httpx
import pytest

from diadoc_mcp.server import ACQUIRE_RESULT, client, mcp

MY_BOX = "f9adff61-5378-49a2-af51-0f0dc4c91481"
TASK = "997818e1-9420-4f8f-857f-c86fb070d0a7"
COUNTERAGENT_BOX = "7f61a0c7-ead2-4858-9547-dc244986215b"
PATH = "/V3/AcquireCounteragentResult"


async def _call(tool: str, **kwargs) -> dict:
    result = await mcp.call_tool(tool, kwargs)
    # FastMCP может вернуть одновременно текст и структурированное значение.
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text)


def _mock_http(monkeypatch, handler) -> None:
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda *args, **kwargs: real_client(
            *args, transport=httpx.MockTransport(handler), **kwargs,
        ),
    )
    monkeypatch.setattr(
        client, "_creds_or_error",
        lambda: ({"client_id": "test-app", "token": "test-token"}, None),
    )


@pytest.mark.asyncio
async def test_describe_result_exposes_v3_query_and_preserves_read():
    result = await _call("diadoc_describe_method", operation_id=ACQUIRE_RESULT)
    assert (result["method"], result["path"], result["safety"]) == ("GET", PATH, "read")
    assert set(result["params"]) == {"myBoxId", "taskId"}
    assert result["doc"].endswith("AcquireCounteragentResult_v3.html")
    start = await _call("diadoc_describe_method", operation_id="diadoc_acquire_counteragent")
    assert (start["method"], start["path"], start["safety"]) == (
        "POST", "/V3/AcquireCounteragent", "write",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "missing"), [
    (None, ["myBoxId", "taskId"]),
    ({"taskId": TASK}, ["myBoxId"]),  # старый вызов V2
    ({"myBoxId": MY_BOX}, ["taskId"]),
    ({"myBoxId": " ", "taskId": TASK}, ["myBoxId"]),
    ({"myBoxId": MY_BOX, "taskId": None}, ["taskId"]),
    ({"myBoxId": 123, "taskId": TASK}, ["myBoxId"]),
])
async def test_missing_or_non_string_query_rejected_before_transport(monkeypatch, query, missing):
    async def unreachable(*args, **kwargs):
        pytest.fail("Некорректный запрос попал в HTTP-клиент")

    monkeypatch.setattr(client, "request", unreachable)
    result = await _call("diadoc_call_method", operation_id=ACQUIRE_RESULT, query=query)
    assert result["ok"] is False
    assert result["error"] == "invalid_params"
    assert result["details"] == {"invalid_query": missing, "http_call_skipped": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 204, 403, 404])
async def test_v3_result_wire_and_response_contract(monkeypatch, status):
    requests = []
    data = {
        "BoxId": COUNTERAGENT_BOX,
        "InvitationDocumentId": {"MessageId": "message", "EntityId": "entity"},
    }

    def handle(request):
        requests.append(request)
        if status == 200:
            return httpx.Response(200, json=data)
        if status == 204:
            return httpx.Response(204, headers={"Retry-After": "3"})
        return httpx.Response(status, text="Доступ к результату не получен")

    _mock_http(monkeypatch, handle)
    result = await _call(
        "diadoc_call_method", operation_id=ACQUIRE_RESULT,
        query={"myBoxId": MY_BOX, "taskId": TASK},
    )

    assert len(requests) == 1  # Не повторять приглашение, не откатываться на V2.
    assert requests[0].method == "GET"
    assert requests[0].url.host == "diadoc-api.kontur.ru"
    assert requests[0].url.path == PATH
    assert dict(requests[0].url.params) == {"myBoxId": MY_BOX, "taskId": TASK}
    assert requests[0].content == b""
    if status == 200:
        assert result == {"ok": True, "status": 200, "data": data}
    elif status == 204:
        assert result == {"ok": True, "status": 204, "data": ""}
    else:
        assert result["ok"] is False
        assert result["error"] == {403: "forbidden", 404: "not_found"}[status]
        assert result["code"] == status
        assert result["retryable"] is False
