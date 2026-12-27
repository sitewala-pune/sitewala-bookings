"""Admin tokens, cookies and a small in-process rate limiter."""
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from .config import settings

_buckets: dict[str, deque] = defaultdict(deque)


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").strip().encode("utf-8")).hexdigest()


def new_token(prefix: str = "sw") -> str:
    return f"{prefix}-{secrets.token_urlsafe(18)}"


def token_ok(token: str, stored_hash: str) -> bool:
    if not token or not stored_hash:
        return False
    return hmac.compare_digest(hash_token(token), stored_hash)


def cookie_name(slug: str) -> str:
    return f"adm_{slug}"


def admin_token_from_request(request: Request, slug: str) -> str:
    header = request.headers.get("x-admin-token", "")
    if header:
        return header.strip()
    return (request.cookies.get(cookie_name(slug)) or "").strip()


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(request: Request, bucket: str, limit: int, window_seconds: int) -> None:
    """Fixed-window-ish sliding limiter. One process, good enough for v1."""
    key = f"{bucket}:{client_ip(request)}"
    now = time.monotonic()
    q = _buckets[key]
    while q and now - q[0] > window_seconds:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(status_code=429, detail="Bahut zyada requests. Thodi der baad try kijiye.")
    q.append(now)


def set_admin_cookie(response, slug: str, token: str) -> None:
    response.set_cookie(
        cookie_name(slug),
        token,
        max_age=60 * 60 * 12,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
