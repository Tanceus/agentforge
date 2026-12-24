import httpx

from app.config import get_settings
from app.integrations.tools import safe_fetch


def test_chunked_request_body_is_limited(client):
    def chunks():
        for _ in range(5):
            yield b" " * 500_000

    response = client.post("/api/v1/auth/login", content=chunks(), headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["x-request-id"]


def test_declared_request_body_is_limited(client):
    response = client.post(
        "/api/v1/auth/login", content=b" " * 1_000_001, headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


def test_small_chunked_request_body_still_works(client):
    def chunks():
        yield b'{"email": "nobody@example.com",'
        yield b' "password": "wrong-password"}'

    response = client.post("/api/v1/auth/login", content=chunks(), headers={"content-type": "application/json"})
    assert response.status_code == 401


def test_http_tool_stops_reading_at_the_limit():
    chunks_read = []

    class LargeBody(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(100):
                chunks_read.append(1)
                yield b"x" * 100_000

    transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=LargeBody()))
    with httpx.Client(transport=transport) as http:
        output = safe_fetch("GET", "http://8.8.8.8/large", client=http)
    assert get_settings().http_tool_max_bytes == 200_000
    assert len(chunks_read) <= 3
    assert output["truncated"] is True
    assert output["body"] == "x" * 4000
