"""m1: a NUL byte anywhere in user input is a 422, never a 500 (PostgreSQL text cannot hold it)."""

from factories import make_store, make_user


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def test_login_with_nul_is_422(client, db, clock):
    store = make_store(db, clock)
    make_user(db, clock, store, username="mia")
    body = {"username": "mi\x00a", "password": "correct horse battery"}
    err(client.post("/api/auth/login", json=body), 422, "invalid_request")
    # a NUL in the password never reaches the database: it is just a wrong password
    body = {"username": "mia", "password": "pass\x00word-long-enough"}
    err(client.post("/api/auth/login", json=body), 401, "invalid_credentials")


def test_role_path_with_nul_is_422(client_as):
    admin = client_as("admin")
    err(
        admin.put("/api/roles/a%00b/permissions", json={"permissions": []}),
        422,
        "invalid_request",
    )


def test_create_user_with_nul_is_422(client_as):
    admin = client_as("admin")
    body = {
        "username": "nul\x00user",
        "display_name": "Nul",
        "password": "correct horse battery staple",
        "role_code": "cashier",
    }
    err(admin.post("/api/users", json=body), 422, "invalid_request")


def test_display_name_with_nul_is_422(client_as):
    admin = client_as("admin")
    me = admin.get("/api/auth/me").json()["id"]
    err(admin.patch(f"/api/users/{me}", json={"display_name": "a\x00b"}), 422, "invalid_request")


def test_tax_class_code_with_nul_is_422(client_as):
    admin = client_as("admin")
    body = {"code": "T\x00X", "name": "Tax", "rate_percent": "5"}
    err(admin.post("/api/tax-classes", json=body), 422, "invalid_request")
