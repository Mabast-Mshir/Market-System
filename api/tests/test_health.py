from sqlalchemy import text


def test_health_reports_database_ok(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok"}


def test_tests_run_as_app_role(db):
    assert db.execute(text("select current_user")).scalar_one() == "sm_app"
