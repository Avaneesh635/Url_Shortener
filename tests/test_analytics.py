import uuid

from db import redis_client
from links import GLOBAL_STATS_KEY


def _regular_user(client):
    redis_client.delete("url:rate:login:testclient")
    username = f"pytest_reg_{uuid.uuid4().hex[:6]}"
    creds = {"username": username, "password": "secret123"}
    assert client.post("/auth/register", json=creds).status_code == 201
    token = client.post("/auth/login", json=creds).json()["access_token"]
    return username, {"Authorization": f"Bearer {token}"}


def test_regular_user_blocked_from_admin_routes(client):
    username, headers = _regular_user(client)
    assert client.get("/links/stats", headers=headers).status_code == 403
    assert (
        client.post(
            "/auth/promote",
            json={"username": username},
            headers=headers,
        ).status_code
        == 403
    )


def test_admin_global_stats_cache_and_promote(client, admin_headers):
    redis_client.delete(GLOBAL_STATS_KEY)
    miss = client.get("/links/stats", headers=admin_headers)
    assert miss.status_code == 200
    assert miss.json()["source"] == "postgres"

    hit = client.get("/links/stats", headers=admin_headers)
    assert hit.status_code == 200
    assert hit.json()["source"] == "redis"

    # Creating a link must invalidate global stats cache
    created = client.post(
        "/links",
        json={"long_url": "https://example.com/cached"},
        headers=admin_headers,
    )
    assert created.status_code == 201
    link_id = created.json()["id"]

    after_create = client.get("/links/stats", headers=admin_headers)
    assert after_create.status_code == 200
    assert after_create.json()["source"] == "postgres"

    assert client.delete(f"/links/{link_id}", headers=admin_headers).status_code == 200

    # Promote a regular user to admin
    username, _ = _regular_user(client)
    promo = client.post("/auth/promote", json={"username": username}, headers=admin_headers)
    assert promo.status_code == 200
    assert promo.json()["role"] == "admin"
