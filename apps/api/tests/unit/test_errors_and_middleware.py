from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.errors import NotFoundError
from app.core.middleware import SECURITY_HEADERS


def test_unknown_route_returns_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["request_id"] == response.headers["x-request-id"]


def test_method_not_allowed_returns_error_envelope(client: TestClient) -> None:
    response = client.post("/api/v1/health", headers={"Origin": "http://127.0.0.1:5173"})

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_validation_error_does_not_echo_input(app: FastAPI) -> None:
    @app.get("/api/v1/_test/items/{item_id}")
    async def _item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    with TestClient(app) as client:
        response = client.get("/api/v1/_test/items/sensitive-value")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["loc"] == ["path", "item_id"]
    assert "sensitive-value" not in response.text


def test_app_error_is_rendered_with_its_status_and_code(app: FastAPI) -> None:
    @app.get("/api/v1/_test/missing")
    async def _missing() -> None:
        raise NotFoundError("Client not found.")

    with TestClient(app) as client:
        response = client.get("/api/v1/_test/missing")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.json()["error"]["message"] == "Client not found."


def test_unhandled_exception_returns_generic_500(app: FastAPI) -> None:
    @app.get("/api/v1/_test/boom")
    async def _boom() -> None:
        raise RuntimeError("password=hunter2 host=10.0.0.5")

    with TestClient(app) as client:
        response = client.get("/api/v1/_test/boom")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "An unexpected error occurred."
    assert "hunter2" not in response.text
    assert "10.0.0.5" not in response.text
    assert response.headers["x-request-id"] == error["request_id"]


def test_request_id_is_generated_and_returned(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert len(response.headers["x-request-id"]) == 32


def test_well_formed_request_id_is_propagated(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": "trace-abc.123"})

    assert response.headers["x-request-id"] == "trace-abc.123"


def test_malformed_request_id_is_replaced(client: TestClient) -> None:
    for malformed in ("contains spaces <script>", "x" * 129):
        response = client.get("/api/v1/health", headers={"X-Request-ID": malformed})

        assert response.headers["x-request-id"] != malformed
        assert len(response.headers["x-request-id"]) == 32


def test_security_headers_are_set(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
