"""帳號註冊、密碼驗證與 Session 流程；SQL 全部委派給 database.py。"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from .database import (
    DEFAULT_DB_PATH, init_db, db_insert_user, db_find_user_by_email,
    db_insert_session, db_get_user_for_token, db_delete_session,
)

DB_PATH = DEFAULT_DB_PATH
SESSION_DAYS = 14
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def init_auth_db():
    init_db(DB_PATH)


def _now():
    return datetime.now(timezone.utc)


def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str):
        return False
    try:
        algorithm, salt_hex, digest_hex = encoded.split("$", 2)
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=2**14, r=8, p=1
        )
        return hmac.compare_digest(actual, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False


def register_user(email: str, display_name: str, password: str, *, db_path: str = DB_PATH) -> dict:
    email = email.strip().lower() if isinstance(email, str) else ""
    display_name = display_name.strip() if isinstance(display_name, str) else ""
    if not _EMAIL_RE.fullmatch(email) or len(email) > 254:
        raise ValueError("請輸入有效的電子郵件地址。")
    if not display_name or len(display_name) > 60:
        raise ValueError("顯示名稱需為 1 至 60 個字元。")
    if not isinstance(password, str) or len(password) < 10 or len(password) > 256:
        raise ValueError("密碼長度需為 10 至 256 個字元。")

    user = {
        "id": str(uuid.uuid4()),
        "email": email,
        "display_name": display_name,
        "created_at": _now().isoformat(),
    }
    try:
        db_insert_user(db_path, user, _hash_password(password))
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise ValueError("這個電子郵件已經註冊。") from None
        raise
    return user


def create_session(email: str, password: str, *, db_path: str = DB_PATH) -> tuple[dict, str, str]:
    email = email.strip().lower() if isinstance(email, str) else ""
    row = db_find_user_by_email(db_path, email)
    if not row or not row["is_active"] or not _verify_password(password or "", row["password_hash"]):
        raise ValueError("電子郵件或密碼不正確。")

    token = secrets.token_urlsafe(32)
    now = _now()
    expires = now + timedelta(days=SESSION_DAYS)
    db_insert_session(
        db_path, str(uuid.uuid4()), row["id"],
        hashlib.sha256(token.encode()).hexdigest(),
        now.isoformat(), expires.isoformat()
    )
    user = {"id": row["id"], "email": row["email"], "display_name": row["display_name"]}
    return user, token, expires.isoformat()


def get_user_for_token(token: str | None, *, db_path: str = DB_PATH) -> dict | None:
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    return db_get_user_for_token(db_path, token_hash, _now().isoformat())


def delete_session(token: str | None, *, db_path: str = DB_PATH):
    if token:
        db_delete_session(db_path, hashlib.sha256(token.encode()).hexdigest())
