"""Session, password and Fortify-compatible second-factor helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import time
from binascii import Error as Base64Error
from datetime import datetime, timezone
from typing import Any

import bcrypt
import pyotp
from cryptography.hazmat.primitives.padding import PKCS7
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from starlette.requests import Request

from ..db import lock_user
from ..models import PythonTotpState, User, utcnow


# Independent of the user database; used to keep absent users on the bcrypt path.
DUMMY_HASH = "$2y$12$N8ElOHlNwp9FCl4WztPVfuao93801VWPQ9nr.oXiK3BdBakXrw8H."


def _password_bytes(password: str) -> bytes:
    value = password.encode("utf-8")
    if not 1 <= len(value) <= 72 or b"\0" in value:
        raise ValueError("Le mot de passe doit contenir entre 1 et 72 octets, sans caractère nul.")
    return value


def hash_password(password: str) -> str:
    hashed = bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt(rounds=12))
    return "$2y$" + hashed[4:].decode("ascii")


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        value = _password_bytes(password)
        compatible_hash = "$2b$" + encoded_hash[4:] if encoded_hash.startswith("$2y$") else encoded_hash
        return bcrypt.checkpw(value, compatible_hash.encode("ascii"))
    except (TypeError, ValueError):
        return False


def authenticate(db: Session, email: str, password: str) -> User | None:
    normalized_email = email.strip().lower()
    user = None
    if len(normalized_email) <= 255:
        user = db.scalar(select(User).where(func.lower(User.email) == normalized_email, User.role.in_(User.ROLES)))
    valid = verify_password(password, user.password if user is not None else DUMMY_HASH)
    return user if valid else None


def _auth_stamp(user: User) -> str:
    state = [user.password, user.two_factor_secret if mfa_required(user) else None]
    return hashlib.sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()


def _session_user(data: Any, db: Session) -> User | None:
    if (
        not isinstance(data, dict) or type(data.get("user_id")) is not int
        or not isinstance(data.get("stamp"), str) or not data["stamp"].isascii()
    ):
        return None
    user = db.get(User, data["user_id"])
    if user is None or user.role not in User.ROLES:
        return None
    return user if hmac.compare_digest(_auth_stamp(user), data["stamp"]) else None


def current_user(request: Request, db: Session) -> User | None:
    return _session_user(request.session.get("auth"), db)


def login_required(request: Request, db: Session) -> User:
    user = current_user(request, db)
    if user is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def login_user(request: Request, user: User) -> None:
    request.session.clear()
    request.session["auth"] = {"user_id": user.id, "stamp": _auth_stamp(user)}


def logout_user(request: Request) -> None:
    request.session.clear()


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def verify_csrf(request: Request, token: str | None) -> bool:
    expected = request.session.get("csrf")
    if (
        not isinstance(expected, str) or not isinstance(token, str) or not token.isascii()
        or not hmac.compare_digest(expected, token)
    ):
        raise HTTPException(status_code=403, detail="Le formulaire a expiré. Rechargez la page.")
    return True


def mfa_required(user: User) -> bool:
    return user.two_factor_secret is not None and user.two_factor_confirmed_at is not None


def begin_mfa(request: Request, user: User) -> None:
    request.session.clear()
    request.session["pending_mfa"] = {"user_id": user.id, "stamp": _auth_stamp(user), "expires": int(time.time()) + 300}


def pending_mfa_user(request: Request, db: Session) -> User | None:
    data = request.session.get("pending_mfa")
    if not isinstance(data, dict) or type(data.get("expires")) is not int or data["expires"] <= int(time.time()):
        request.session.pop("pending_mfa", None)
        return None
    user = _session_user(data, db)
    if user is None or not mfa_required(user):
        request.session.pop("pending_mfa", None)
        return None
    return user


def _base64(value: str | bytes) -> bytes:
    return base64.b64decode(value, validate=True)


def _laravel_key(value: str) -> bytes:
    key = _base64(value[7:]) if value.startswith("base64:") else value.encode()
    if len(key) != 32:
        raise ValueError("La clé Laravel AES-256-CBC doit contenir 32 octets.")
    return key


def _current_key() -> bytes:
    return _laravel_key(os.getenv("APP_KEY") or os.getenv("CONTROLE_APP_KEY", ""))


def encrypt_laravel_string(value: str) -> str:
    """Create an Illuminate Encrypter AES-256-CBC payload for a PHP string."""
    key = _current_key()
    iv = secrets.token_bytes(16)
    raw = value.encode()
    serialized = b's:' + str(len(raw)).encode() + b':"' + raw + b'";'
    padder = PKCS7(128).padder()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padder.update(serialized) + padder.finalize()) + encryptor.finalize()
    iv_b64 = base64.b64encode(iv).decode("ascii")
    value_b64 = base64.b64encode(ciphertext).decode("ascii")
    digest = hmac.new(key, (iv_b64 + value_b64).encode("ascii"), hashlib.sha256).hexdigest()
    payload = json.dumps({"iv": iv_b64, "value": value_b64, "mac": digest, "tag": ""}, separators=(",", ":"))
    return base64.b64encode(payload.encode()).decode("ascii")


def decrypt_laravel_string(encoded: str) -> str:
    if len(encoded) > 16_384:
        raise ValueError("Format chiffré non reconnu.")
    payload = json.loads(_base64(encoded))
    if (
        not isinstance(payload, dict)
        or not all(isinstance(payload.get(key), str) and payload[key].isascii() for key in ("iv", "value", "mac"))
        or payload.get("tag", "") != ""
    ):
        raise ValueError("Format chiffré non reconnu.")

    iv = _base64(payload["iv"])
    ciphertext = _base64(payload["value"])
    signed_data = (payload["iv"] + payload["value"]).encode("ascii")
    keys = [_current_key()]
    keys.extend(_laravel_key(value) for value in os.getenv("APP_PREVIOUS_KEYS", "").split(",") if value)
    for key in keys:
        digest = hmac.new(key, signed_data, hashlib.sha256).hexdigest()
        if hmac.compare_digest(digest, payload["mac"]):
            decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            padded = decryptor.update(ciphertext) + decryptor.finalize()
            unpadder = PKCS7(128).unpadder()
            raw = unpadder.update(padded) + unpadder.finalize()
            match = re.fullmatch(rb's:([0-9]+):"(.*)";', raw, re.DOTALL)
            if match is not None and int(match[1]) == len(match[2]):
                return match[2].decode()
            break
    raise ValueError("Format chiffré non reconnu.")


def _consume_totp(db: Session, user: User, secret: str, code: str) -> bool:
    if not re.fullmatch(r"[0-9]{6}", code):
        return False
    totp = pyotp.TOTP(secret)
    step = int(time.time()) // totp.interval
    accepted_steps = [
        candidate for candidate in (step - 1, step, step + 1)
        if hmac.compare_digest(
            totp.at(datetime.fromtimestamp(candidate * totp.interval, timezone.utc)), code
        )
    ]
    if not accepted_steps:
        return False

    used_step = max(accepted_steps)
    digest = hashlib.sha256(secret.encode()).hexdigest()
    state = db.get(PythonTotpState, user.id)
    if state is None:
        db.add(PythonTotpState(user_id=user.id, secret_digest=digest, last_step=used_step))
    elif state.secret_digest != digest or used_step > state.last_step:
        state.secret_digest, state.last_step = digest, used_step
    else:
        return False
    return True


def verify_second_factor(db: Session, user: User, code: str) -> bool:
    code = code.strip()
    if not code or len(code) > 64 or not code.isascii():
        return False
    expected_stamp = _auth_stamp(user)
    locked = lock_user(db, user.id)
    if locked is None or not mfa_required(locked) or not hmac.compare_digest(expected_stamp, _auth_stamp(locked)):
        return False
    try:
        if re.fullmatch(r"[0-9]{6}", code):
            return _consume_totp(db, locked, decrypt_laravel_string(locked.two_factor_secret or ""), code)
        if not locked.two_factor_recovery_codes:
            return False
        codes = json.loads(decrypt_laravel_string(locked.two_factor_recovery_codes))
        if not isinstance(codes, list) or not all(isinstance(value, str) and value.isascii() for value in codes):
            return False
        remaining = [candidate for candidate in codes if not hmac.compare_digest(candidate, code)]
        if len(remaining) == len(codes):
            return False
        locked.two_factor_recovery_codes = encrypt_laravel_string(json.dumps(remaining, separators=(",", ":")))
        return True
    except (Base64Error, ValueError, UnicodeError):
        return False


def start_mfa(user: User) -> str:
    if mfa_required(user):
        raise ValueError("La double authentification est déjà active.")
    if user.two_factor_secret:
        return decrypt_laravel_string(user.two_factor_secret)
    secret = pyotp.random_base32()
    user.two_factor_secret = encrypt_laravel_string(secret)
    user.two_factor_recovery_codes = None
    return secret


def regenerate_recovery_codes(user: User) -> list[str]:
    if not mfa_required(user):
        raise ValueError("La double authentification doit d’abord être confirmée.")
    alphabet = string.ascii_letters + string.digits
    codes = ["-".join("".join(secrets.choice(alphabet) for _ in range(10)) for _ in range(2)) for _ in range(8)]
    user.two_factor_recovery_codes = encrypt_laravel_string(json.dumps(codes, separators=(",", ":")))
    return codes


def confirm_mfa(db: Session, user: User, code: str) -> list[str] | None:
    locked = lock_user(db, user.id)
    if locked is None or not locked.two_factor_secret or mfa_required(locked):
        return None
    try:
        if not _consume_totp(db, locked, decrypt_laravel_string(locked.two_factor_secret), code.strip()):
            return None
        locked.two_factor_confirmed_at = utcnow()
        return regenerate_recovery_codes(locked)
    except (Base64Error, ValueError, UnicodeError):
        return None


def disable_mfa(user: User) -> None:
    user.two_factor_secret = None
    user.two_factor_recovery_codes = None
    user.two_factor_confirmed_at = None
