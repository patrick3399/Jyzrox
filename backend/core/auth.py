"""Session-based authentication (Redis)."""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging

import bcrypt
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import text

from core.database import async_session
from core.errors import api_error, parse_accept_language
from core.keys import session_hmac_key
from core.rate_limit import failed_attempts_lockout, get_client_ip, record_failed_attempt
from core.redis_client import get_redis

logger = logging.getLogger(__name__)

# Role hierarchy: higher number = more permissions
ROLE_HIERARCHY = {"admin": 3, "member": 2, "viewer": 1}

# Pre-computed dummy hash to prevent timing attacks on username enumeration.
# bcrypt.checkpw() is always called regardless of whether the user exists.
_DUMMY_HASH = bcrypt.hashpw(b"dummy-constant-timing", bcrypt.gensalt(rounds=12)).decode()


async def _checkpw_async(password: bytes, hashed: bytes) -> bool:
    return await asyncio.to_thread(bcrypt.checkpw, password, hashed)


async def _hashpw_async(password: bytes, salt: bytes) -> bytes:
    return await asyncio.to_thread(bcrypt.hashpw, password, salt)


def sign_session(data: str) -> str:
    """Append HMAC-SHA256 signature to session metadata string."""
    sig = hmac.new(session_hmac_key(), data.encode(), hashlib.sha256).hexdigest()
    return f"{data}:{sig}"


# Private alias kept for backward compatibility with existing callers.
_sign_session = sign_session


def verify_session(raw: str) -> str | None:
    """Verify HMAC signature and return the original data, or None on failure.

    Returns the data portion without the signature.
    Unsigned/legacy sessions are rejected — all valid sessions must have HMAC.
    """
    idx = raw.rfind(":")
    if idx == -1:
        logger.warning("Session data has no HMAC signature — rejected")
        return None
    data, sig = raw[:idx], raw[idx + 1 :]
    if len(sig) != 64:
        logger.warning("Session data has invalid signature format — rejected")
        return None
    expected = hmac.new(session_hmac_key(), data.encode(), hashlib.sha256).hexdigest()
    if hmac.compare_digest(sig, expected):
        return data
    logger.warning("Session HMAC signature mismatch — possible tampering")
    return None


# Private alias kept for backward compatibility with existing callers.
_verify_session = verify_session


async def require_auth(
    request: Request,
    vault_session: str | None = Cookie(default=None),
) -> dict:
    """FastAPI dependency: require valid session cookie."""
    locale = parse_accept_language(request.headers.get("accept-language"))

    if not vault_session:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "not_authenticated", locale)

    try:
        user_id_str, token = vault_session.split(":", 1)
    except ValueError:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "session_invalid", locale)

    session_data = await get_redis().get(f"session:{user_id_str}:{token}")
    if not session_data:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "session_expired", locale)

    redis_key = f"session:{user_id_str}:{token}"

    # Verify HMAC signature and parse role from session metadata
    role = "viewer"  # safe default
    try:
        raw_bytes = session_data if isinstance(session_data, str) else session_data.decode()
        verified = _verify_session(raw_bytes)
        if verified is None:
            logger.warning("Session signature verification failed for key %s", redis_key)
            raise api_error(status.HTTP_401_UNAUTHORIZED, "session_invalid", locale)
        meta = json.loads(verified)
        if isinstance(meta, dict):
            role = meta.get("role", "viewer")
            # #17: Warn (but do not reject) on IP/UA mismatch to detect session hijacking
            stored_ip = meta.get("ip")
            stored_ua = meta.get("user_agent", "")
            current_ip = get_client_ip(request)
            current_ua = request.headers.get("user-agent", "")
            _session_changed = False
            if stored_ip and current_ip and stored_ip != current_ip:
                logger.warning(
                    "Session IP changed for user %s: %s -> %s",
                    user_id_str,
                    stored_ip,
                    current_ip,
                )
                meta["ip"] = current_ip
                _session_changed = True
            if stored_ua and current_ua and stored_ua != current_ua[:256]:
                logger.warning(
                    "Session UA changed for user %s",
                    user_id_str,
                )
                meta["user_agent"] = current_ua[:256]
                _session_changed = True
            if _session_changed:
                redis = get_redis()
                await redis.set(redis_key, _sign_session(json.dumps(meta)), keepttl=True)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as e:
        logger.warning("Corrupted session data for %s: %s", redis_key, e)
        raise api_error(status.HTTP_401_UNAUTHORIZED, "session_invalid", locale)

    request.state.auth_user_id = int(user_id_str)
    return {"user_id": int(user_id_str), "role": role}


def require_role(*allowed_roles: str):
    """Factory: returns a FastAPI dependency that checks role >= min required level."""
    min_level = min(ROLE_HIERARCHY.get(r, 0) for r in allowed_roles)

    async def _check(request: Request, auth: dict = Depends(require_auth)) -> dict:
        user_level = ROLE_HIERARCHY.get(auth.get("role", ""), 0)
        if user_level < min_level:
            locale = parse_accept_language(request.headers.get("accept-language"))
            raise api_error(status.HTTP_403_FORBIDDEN, "forbidden", locale)
        return auth

    return _check


class BasicAuthLockedOut(Exception):
    """The client spent its failed-attempt budget; the credentials were not checked."""

    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.retry_after = retry_after


async def verify_basic_credentials(username: str, password: str, client_ip: str) -> dict | None:
    """Return ``{"user_id", "role"}`` for valid HTTP Basic credentials, else None.

    Basic auth has no login form in front of it, so failures are budgeted per
    client IP with the login limits. bcrypt runs whether or not the username
    exists, so response time doesn't reveal which usernames exist.
    Raises BasicAuthLockedOut, without running bcrypt, once the budget is spent.
    """
    budget_key = f"basic_auth_failed:{client_ip}"
    retry_after = await failed_attempts_lockout(budget_key)
    if retry_after:
        raise BasicAuthLockedOut(retry_after)

    async with async_session() as session:
        result = await session.execute(
            text("SELECT id, password_hash, role FROM users WHERE username = :uname"),
            {"uname": username},
        )
        user = result.fetchone()

    hash_to_check = user.password_hash if user else _DUMMY_HASH
    valid = await _checkpw_async(password.encode("utf-8"), hash_to_check.encode("utf-8"))
    if not user or not valid:
        await record_failed_attempt(budget_key)
        return None
    return {"user_id": user.id, "role": user.role or "viewer"}


async def require_opds_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict:
    """FastAPI dependency: require HTTP Basic Auth for OPDS endpoints."""
    if not authorization or not authorization.lower().startswith("basic "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": 'Basic realm="Jyzrox OPDS"'},
        )

    try:
        raw = base64.b64decode(authorization[6:])
    except binascii.Error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header: base64 decode failed",
            headers={"WWW-Authenticate": 'Basic realm="Jyzrox OPDS"'},
        )

    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header: credentials must be UTF-8",
            headers={"WWW-Authenticate": 'Basic realm="Jyzrox OPDS"'},
        )

    if ":" not in decoded:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header: missing username:password separator",
            headers={"WWW-Authenticate": 'Basic realm="Jyzrox OPDS"'},
        )

    username, password = decoded.split(":", 1)

    try:
        user = await verify_basic_credentials(username, password, get_client_ip(request))
    except BasicAuthLockedOut as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed attempts. Try again in {exc.retry_after}s.",
            headers={"Retry-After": str(exc.retry_after)},
        )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": 'Basic realm="Jyzrox OPDS"'},
        )

    return user


def gallery_access_filter(auth: dict):
    """Return SQLAlchemy WHERE clause for gallery visibility based on user role.

    Admin sees everything except soft-deleted. Non-admin sees own + system + public galleries,
    also excluding soft-deleted galleries.
    Import: from core.auth import gallery_access_filter
    Usage: stmt = stmt.where(gallery_access_filter(auth))
    """
    from sqlalchemy import and_, or_, select

    from db.models import Gallery, GalleryPermission

    not_deleted = Gallery.deleted_at.is_(None)

    if auth.get("role") == "admin":
        return not_deleted  # admin sees everything except soft-deleted
    user_id = auth["user_id"]
    return and_(
        not_deleted,
        or_(
            Gallery.created_by_user_id == user_id,
            Gallery.created_by_user_id.is_(None),
            Gallery.visibility == "public",
            Gallery.id.in_(select(GalleryPermission.gallery_id).where(GalleryPermission.user_id == user_id)),
        ),
    )


def gallery_write_filter(auth: dict):
    """SQL form of ``has_gallery_write_access`` for list queries; also excludes trashed galleries."""
    from sqlalchemy import and_, or_, select

    from db.models import Gallery, GalleryPermission

    not_deleted = Gallery.deleted_at.is_(None)
    if auth.get("role") == "admin":
        return not_deleted
    user_id = auth["user_id"]
    return and_(
        not_deleted,
        or_(
            Gallery.created_by_user_id == user_id,
            Gallery.created_by_user_id.is_(None),
            Gallery.id.in_(
                select(GalleryPermission.gallery_id).where(
                    GalleryPermission.user_id == user_id, GalleryPermission.can_edit.is_(True)
                )
            ),
        ),
    )


async def has_gallery_write_access(session, gallery_id: int, created_by_user_id: int | None, auth: dict) -> bool:
    """Whether the caller may mutate a gallery's content.

    Read access (gallery_access_filter) intentionally includes read-only
    collaborators (any GalleryPermission row); write access is stricter and
    only admins, the owner, unowned/system galleries, or collaborators with
    ``can_edit = true`` qualify. Callers that mutate a gallery or its images
    must gate on this rather than on visibility alone.
    """
    if auth.get("role") == "admin" or created_by_user_id in (None, auth["user_id"]):
        return True

    from sqlalchemy import select

    from db.models import GalleryPermission

    can_edit = (
        await session.execute(
            select(GalleryPermission.can_edit).where(
                GalleryPermission.gallery_id == gallery_id,
                GalleryPermission.user_id == auth["user_id"],
            )
        )
    ).scalar_one_or_none()
    return bool(can_edit)
