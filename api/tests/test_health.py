from sqlalchemy import text


def test_health_reports_database_ok(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok"}


def test_tests_run_as_app_role(db):
    assert db.execute(text("select current_user")).scalar_one() == "sm_app"


def test_health_is_degraded_503_when_the_database_is_down(settings):
    from fastapi.testclient import TestClient

    from supermarket.app import create_app

    dead = settings.model_copy(
        update={"database_url": "postgresql+psycopg://sm_app@127.0.0.1:1/none"}
    )
    r = TestClient(create_app(dead)).get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "database": "unavailable"}
