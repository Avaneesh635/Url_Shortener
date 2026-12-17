import json
import secrets
from typing import Optional

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, HttpUrl

from auth import get_current_user, require_admin
from db import get_db, redis_client

router = APIRouter(prefix="/links", tags=["Links"])
redirect_router = APIRouter(tags=["Redirect"])

GLOBAL_STATS_KEY = "url:links:stats"


class LinkCreate(BaseModel):
    # HttpUrl blocks dangerous schemes like javascript: or data:
    long_url: HttpUrl
    custom_code: Optional[str] = Field(
        default=None, min_length=3, max_length=20, pattern=r"^[a-zA-Z0-9_-]+$"
    )


def rate_limit_link_creation(current_user: dict = Depends(get_current_user)):
    """Prevent spam: max 10 shortened links per user every 60 seconds."""
    key = f"url:rate:link:{current_user['id']}"
    count = redis_client.incr(key)
    if count == 1:
        redis_client.expire(key, 60)
    if count > 10:
        raise HTTPException(
            status_code=429,
            detail="Link creation limit reached. Please wait 60 seconds.",
        )


def _assert_link_access(link: dict, current_user: dict):
    if link["user_id"] != current_user["id"] and current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Not allowed to access this link.")


def _invalidate_global_stats():
    redis_client.delete(GLOBAL_STATS_KEY)


@router.post("", status_code=201, dependencies=[Depends(rate_limit_link_creation)])
def create_short_link(
    payload: LinkCreate,
    conn: psycopg.Connection = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    code = payload.custom_code or secrets.token_urlsafe(5)[:6]
    long_url_str = str(payload.long_url)

    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO url_links (user_id, short_code, long_url)
                VALUES (%s, %s, %s)
                RETURNING id, user_id, short_code, long_url, created_at;
                """,
                (current_user["id"], code, long_url_str),
            )
            created = cursor.fetchone()
        conn.commit()
    except psycopg.errors.UniqueViolation:
        conn.rollback()
        raise HTTPException(status_code=400, detail="Short code already taken.")

    # Warm the Redis redirect cache immediately
    redis_client.set(
        f"url:code:{created['short_code']}",
        json.dumps({"id": created["id"], "long_url": created["long_url"]}),
        ex=300,
    )
    _invalidate_global_stats()
    created["owner"] = current_user["username"]
    return created


# Defined BEFORE /{link_id} routes so FastAPI doesn't parse "stats" as an integer ID
@router.get("/stats")
def global_stats(
    conn: psycopg.Connection = Depends(get_db),
    admin: dict = Depends(require_admin),
):
    cached = redis_client.get(GLOBAL_STATS_KEY)
    if cached is not None:
        data = json.loads(cached)
        data["source"] = "redis"
        return data

    with conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS total_links FROM url_links;")
        links_row = cursor.fetchone()
        cursor.execute("SELECT COUNT(*) AS total_clicks FROM url_clicks;")
        clicks_row = cursor.fetchone()

    stats = {
        "total_links": links_row["total_links"],
        "total_clicks": clicks_row["total_clicks"],
    }
    redis_client.set(GLOBAL_STATS_KEY, json.dumps(stats), ex=60)
    stats["source"] = "postgres"
    return stats


@router.get("")
def list_links(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=10, ge=1, le=50),
    conn: psycopg.Connection = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    offset = (page - 1) * limit
    where_sql = ""
    params = []

    if current_user["role"] != "admin":
        where_sql = "WHERE l.user_id = %s"
        params.append(current_user["id"])

    query = f"""
        SELECT
            l.id, l.user_id, u.username AS owner,
            l.short_code, l.long_url, l.created_at,
            COUNT(c.id) AS click_count
        FROM url_links l
        INNER JOIN url_users u ON l.user_id = u.id
        LEFT JOIN url_clicks c ON l.id = c.link_id
        {where_sql}
        GROUP BY l.id, u.username
        ORDER BY l.created_at DESC, l.id DESC
        LIMIT %s OFFSET %s;
    """
    params.extend([limit, offset])

    with conn.cursor() as cursor:
        cursor.execute(query, tuple(params))
        return cursor.fetchall()


@router.get("/{link_id}/stats")
def link_analytics(
    link_id: int,
    conn: psycopg.Connection = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT l.id, l.user_id, u.username AS owner, l.short_code, l.long_url, l.created_at
            FROM url_links l
            INNER JOIN url_users u ON l.user_id = u.id
            WHERE l.id = %s;
            """,
            (link_id,),
        )
        link = cursor.fetchone()

        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")

        _assert_link_access(link, current_user)

        cursor.execute(
            "SELECT COUNT(*) AS total_clicks FROM url_clicks WHERE link_id = %s;",
            (link_id,),
        )
        total = cursor.fetchone()["total_clicks"]

        cursor.execute(
            """
            SELECT id, user_agent, clicked_at
            FROM url_clicks
            WHERE link_id = %s
            ORDER BY clicked_at DESC, id DESC
            LIMIT 10;
            """,
            (link_id,),
        )
        recent = cursor.fetchall()

    link["total_clicks"] = total
    link["recent_clicks"] = recent
    return link


@router.delete("/{link_id}")
def delete_link(
    link_id: int,
    conn: psycopg.Connection = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT id, user_id, short_code FROM url_links WHERE id = %s;",
            (link_id,),
        )
        link = cursor.fetchone()

        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")

        _assert_link_access(link, current_user)

        cursor.execute("DELETE FROM url_links WHERE id = %s;", (link_id,))
    conn.commit()

    # Invalidate both the redirect cache and global stats cache
    redis_client.delete(f"url:code:{link['short_code']}")
    _invalidate_global_stats()
    return {"message": f"Link {link['short_code']} deleted."}


@redirect_router.get("/r/{short_code}")
def redirect_to_long_url(
    short_code: str,
    request: Request,
    conn: psycopg.Connection = Depends(get_db),
):
    cache_key = f"url:code:{short_code}"
    cached = redis_client.get(cache_key)

    if cached is not None:
        target = json.loads(cached)
        source = "redis"
    else:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, long_url FROM url_links WHERE short_code = %s;",
                (short_code,),
            )
            row = cursor.fetchone()

        if row is None:
            raise HTTPException(status_code=404, detail="Short link not found.")

        target = {"id": row["id"], "long_url": row["long_url"]}
        redis_client.set(cache_key, json.dumps(target), ex=300)
        source = "postgres"

    user_agent = request.headers.get("user-agent", "unknown")[:200]
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO url_clicks (link_id, user_agent) VALUES (%s, %s);",
            (target["id"], user_agent),
        )
    conn.commit()
    _invalidate_global_stats()

    return RedirectResponse(
        url=target["long_url"],
        status_code=307,
        headers={"X-Cache-Source": source},
    )
