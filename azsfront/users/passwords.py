"""Пароли пользователей: только цифры, хранятся солью и хешем PBKDF2-SHA256."""

from __future__ import annotations

import hashlib
import hmac
import os

ITERATIONS = 200_000
SALT_BYTES = 16


def valid(password: str) -> bool:
    """Пароль — только ASCII-цифры, длина не меньше 1."""
    return len(password) >= 1 and all(c in "0123456789" for c in password)


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)


def make(password: str) -> tuple[str, str]:
    """Новая пара (соль, хеш) в hex."""
    salt = os.urandom(SALT_BYTES)
    return salt.hex(), _hash(password, salt).hex()


def check(password: str, salt: str, digest: str) -> bool:
    """Совпадает ли пароль с сохранённой парой (сравнение за постоянное время)."""
    try:
        expected = bytes.fromhex(digest)
        raw_salt = bytes.fromhex(salt)
    except ValueError:
        return False
    return hmac.compare_digest(_hash(password, raw_salt), expected)
