import uuid

from db import redis_client


def _user_headers(client):
    redis_client.delete("url:rate:login:testclient")
    username = f"pytest_link_{uuid.uuid4().hex[:6]}"
    creds = {"username": username, "password": "secret123"}
    assert client.post("/auth/register", json=creds).status_code == 201
    token = client.post("/auth/login", json=creds).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_create_redirect_cache_and_delete(client):
    headers = _user_headers(client)
    custom = f"go_{uuid.uuid4().hex[:6]}"

    created = client.post(
        "/links",
        json={"long_url": "https://example.com/docs", "custom_code": custom},
        headers=headers,
    )
    assert created.status_code == 201
    link_id = created.json()["id"]

    # Force a cache miss first, then verify cache hit
    redis_client.delete(f"url:code:{custom}")
    r1 = client.get(f"/r/{custom}", follow_redirects=False)
    assert r1.status_code == 307
    assert r1.headers["location"] == "https://example.com/docs"
    assert r1.headers["x-cache-source"] == "postgres"

    r2 = client.get(f"/r/{custom}", follow_redirects=False)
    assert r2.status_code == 307
    assert r2.headers["x-cache-source"] == "redis"

    stats = client.get(f"/links/{link_id}/stats", headers=headers)
    assert stats.status_code == 200
    assert stats.json()["total_clicks"] == 2
    assert len(stats.json()["recent_clicks"]) == 2

    # Deleting must invalidate Redis cache
    assert client.delete(f"/links/{link_id}", headers=headers).status_code == 200
    assert client.get(f"/r/{custom}", follow_redirects=False).status_code == 404


def test_rejects_javascript_url_422(client):
    headers = _user_headers(client)
    res = client.post("/links", json={"long_url": "javascript:alert(1)"}, headers=headers)
    assert res.status_code == 422


def test_duplicate_custom_code_returns_400(client):
    headers = _user_headers(client)
    code = f"dup_{uuid.uuid4().hex[:6]}"

    first = client.post(
        "/links",
        json={"long_url": "https://example.com/a", "custom_code": code},
        headers=headers,
    )
    assert first.status_code == 201
    link_id = first.json()["id"]

    second = client.post(
        "/links",
        json={"long_url": "https://example.com/b", "custom_code": code},
        headers=headers,
    )
    assert second.status_code == 400
    assert client.delete(f"/links/{link_id}", headers=headers).status_code == 200


def test_ownership_blocks_other_user(client):
    owner_headers = _user_headers(client)
    other_headers = _user_headers(client)

    created = client.post(
        "/links",
        json={"long_url": "https://example.com/private"},
        headers=owner_headers,
    )
    assert created.status_code == 201
    link_id = created.json()["id"]

    assert client.get(f"/links/{link_id}/stats", headers=other_headers).status_code == 403
    assert client.delete(f"/links/{link_id}", headers=other_headers).status_code == 403

    assert client.delete(f"/links/{link_id}", headers=owner_headers).status_code == 200
