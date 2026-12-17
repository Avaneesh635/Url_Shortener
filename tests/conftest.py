import uuid

import pytest
from fastapi.testclient import TestClient

from db import pool, redis_client
from main import app


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        redis_client.delete("url:rate:login:testclient")
        yield c
        # Run cleanup BEFORE TestClient exits and lifespan closes pool/redis_client
        with pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM url_users WHERE username LIKE 'pytest_%';")
            conn.commit()
        redis_client.delete("url:rate:login:testclient")


@pytest.fixture(scope="session")
def admin_headers(client):
    username = f"pytest_admin_{uuid.uuid4().hex[:6]}"
    creds = {"username": username, "password": "secret123"}
    reg = client.post("/auth/register", json=creds)
    assert reg.status_code == 201
    user_id = reg.json()["id"]

    with pool.connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE url_users SET role = 'admin' WHERE id = %s;", (user_id,)
            )
        conn.commit()

    redis_client.delete("url:rate:login:testclient")
    login = client.post("/auth/login", json=creds)
    assert login.status_code == 200
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}
