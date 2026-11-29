from fastapi.testclient import TestClient

from app.main import app


def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_openapi_response_schema() -> None:
    schema = app.openapi()
    response_schema = schema["paths"]["/health"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema == {"$ref": "#/components/schemas/HealthResponse"}
    assert (
        schema["components"]["schemas"]["HealthResponse"]["properties"]["status"][
            "const"
        ]
        == "ok"
    )


def test_liveness_when_database_connection_is_refused(monkeypatch) -> None:
    import socket

    # Hold the port without listening so the database connection is refused.
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        port = guard.getsockname()[1]
        monkeypatch.setenv(
            "DATABASE_URL", f"postgresql+asyncpg://user:secret@127.0.0.1:{port}/fake"
        )
        with TestClient(app) as client:
            assert client.get("/health").json() == {"status": "ok"}
            response = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "test@example.com",
                    "password": "a suitable test password",
                },
            )
            assert response.status_code == 503
            assert response.json() == {"detail": "Database unavailable"}
