import hashlib
import logging
import os
import re
import smtplib
import ssl
from collections import defaultdict, deque
from datetime import datetime, timezone
from email.message import EmailMessage
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..services.auth import (
    authenticate, begin_mfa, confirm_mfa, current_user, disable_mfa, hash_password,
    login_user, logout_user, mfa_required, pending_mfa_user, regenerate_recovery_codes,
    start_mfa, verify_password, verify_second_factor,
)
from ..models import User
from ..schemas.forms import form_contract
from ..views.rendering import render
from ..utils.http import ActiveUser, Database, Form, field, redirect


router = APIRouter(tags=["Comptes"], default_response_class=HTMLResponse)
logger = logging.getLogger(__name__)
EMAIL = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+\Z")


class RateLimit:
    def __init__(self):
        self.attempts = defaultdict(deque)
        self.lock = Lock()

    def allow(self, request: Request, action: str, count: int = 8, seconds: int = 60) -> bool:
        peer = request.client.host if request.client else "local"
        now = monotonic()
        with self.lock:
            if len(self.attempts) >= 2048:
                for key, attempts in list(self.attempts.items()):
                    if attempts[-1] < now - 600:
                        del self.attempts[key]
                if len(self.attempts) >= 2048 and (action, peer) not in self.attempts:
                    return False
            history = self.attempts[action, peer]
            while history and history[0] <= now - seconds:
                history.popleft()
            if len(history) >= count:
                return False
            history.append(now)
            return True


limiter = RateLimit()


def normalized_email(value: str) -> str:
    return value.strip().lower()


def valid_email(value: str) -> bool:
    return len(value.encode("utf-16-le")) // 2 <= 255 and bool(EMAIL.fullmatch(value))


def password_error(password: str, confirmation: str) -> str | None:
    if len(password) < 8 or len(password.encode()) > 72 or "\0" in password:
        return "Le mot de passe doit contenir 8 caractères au minimum et 72 octets au maximum."
    if password != confirmation:
        return "La confirmation du mot de passe est différente."
    return None


@router.get("/login")
def login_page(request: Request, db: Database):
    if current_user(request, db):
        return redirect("/dashboard")
    return render(request, "login")


@router.post("/login", openapi_extra=form_contract("email", "password"))
def login(request: Request, db: Database, form: Form):
    email = normalized_email(field(form, "email"))
    values = {"email": email[:255]}
    if not limiter.allow(request, "login"):
        return render(request, "login", status_code=429, errors={"email": "Réessayez dans une minute."}, values=values)
    user = authenticate(db, email, field(form, "password"))
    if user is None:
        return render(request, "login", status_code=401, errors={"email": "Identifiants incorrects."}, values=values)
    if mfa_required(user):
        begin_mfa(request, user)
        return redirect("/two-factor-challenge")
    login_user(request, user)
    return redirect("/dashboard")


@router.get("/two-factor-challenge")
def second_factor_page(request: Request, db: Database):
    if not pending_mfa_user(request, db):
        return redirect("/login")
    return render(request, "two_factor")


@router.post("/two-factor-challenge", openapi_extra=form_contract(optional=("code", "recovery_code")))
def second_factor(request: Request, db: Database, form: Form):
    user = pending_mfa_user(request, db)
    if user is None:
        return redirect("/login")
    if not limiter.allow(request, "mfa"):
        return render(request, "two_factor", status_code=429, errors={"code": "Réessayez dans une minute."})
    code = field(form, "code").strip() or field(form, "recovery_code").strip()
    if not verify_second_factor(db, user, code):
        return render(request, "two_factor", status_code=401, errors={"code": "Le code est invalide ou déjà utilisé."})
    db.commit()
    login_user(request, user)
    return redirect("/dashboard")


@router.post("/logout", openapi_extra=form_contract())
def logout(request: Request, form: Form):
    logout_user(request)
    return redirect("/")


def account_page(request: Request, user: User, **context):
    return render(request, "account", user, mfa_enabled=mfa_required(user), **context)


@router.get("/settings")
@router.get("/settings/profile")
@router.get("/settings/security")
@router.get("/settings/appearance")
def account(request: Request, user: ActiveUser):
    return account_page(request, user)


@router.post("/settings/profile", openapi_extra=form_contract("name", "email"))
def profile(request: Request, db: Database, user: ActiveUser, form: Form):
    name = field(form, "name").strip()
    email = normalized_email(field(form, "email"))
    values = {"name": name, "email": email}
    errors = {}
    if not name or len(name.encode("utf-16-le")) // 2 > 255:
        errors["name"] = "Le nom est obligatoire et limité à 255 caractères."
    if not valid_email(email):
        errors["email"] = "Saisissez une adresse e-mail valide."
    if errors:
        return account_page(request, user, errors=errors, values=values, status_code=422)
    user.name = name
    if user.email != email:
        user.email = email
        user.email_verified_at = None
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return account_page(request, user, errors={"email": "Cette adresse est déjà utilisée."}, values=values, status_code=422)
    return redirect("/settings/profile", request, "Le profil a été mis à jour.")


@router.post("/settings/password", openapi_extra=form_contract("current_password", "password", "password_confirmation"))
def password_update(request: Request, db: Database, user: ActiveUser, form: Form):
    password = field(form, "password")
    if not limiter.allow(request, "account"):
        return account_page(request, user, errors={"current_password": "Réessayez dans une minute."}, status_code=429)
    if not verify_password(field(form, "current_password"), user.password):
        return account_page(request, user, errors={"current_password": "Le mot de passe actuel est incorrect."}, status_code=422)
    error = password_error(password, field(form, "password_confirmation"))
    if error:
        return account_page(request, user, errors={"password": error}, status_code=422)
    user.password = hash_password(password)
    db.commit()
    login_user(request, user)
    return redirect("/settings/profile", request, "Le mot de passe a été modifié.")


@router.post("/settings/profile/supprimer", openapi_extra=form_contract("current_password"))
def profile_delete(request: Request, db: Database, user: ActiveUser, form: Form):
    if not limiter.allow(request, "account"):
        return account_page(request, user, errors={"current_password": "Réessayez dans une minute."}, status_code=429)
    if not verify_password(field(form, "current_password"), user.password):
        return account_page(request, user, errors={"current_password": "Le mot de passe actuel est incorrect."}, status_code=422)
    db.delete(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return account_page(request, user, errors={"account": "Le compte est lié à des enregistrements d’audit."}, status_code=409)
    logout_user(request)
    return redirect("/")


@router.post("/settings/appearance", openapi_extra=form_contract("theme"))
def appearance(request: Request, user: ActiveUser, form: Form):
    theme = field(form, "theme")
    if theme not in {"light", "dark", "system"}:
        return account_page(request, user, errors={"theme": "Choisissez un thème proposé."}, status_code=422)
    response = redirect("/settings/profile", request, "L’apparence a été mise à jour.")
    response.set_cookie(
        "controle_theme", theme, max_age=365 * 86_400, samesite="lax",
        httponly=True, secure=os.getenv("CONTROLE_COOKIE_SECURE") == "1",
    )
    return response


@router.post("/settings/mfa/configurer", openapi_extra=form_contract())
def mfa_start(request: Request, db: Database, user: ActiveUser, form: Form):
    if mfa_required(user):
        return redirect("/settings/profile")
    secret = start_mfa(user)
    db.commit()
    return account_page(request, user, mfa_setup=secret)


@router.post("/settings/mfa/confirmer", openapi_extra=form_contract("code"))
def mfa_confirm(request: Request, db: Database, user: ActiveUser, form: Form):
    if not limiter.allow(request, "mfa"):
        return account_page(request, user, errors={"code": "Réessayez dans une minute."}, status_code=429)
    codes = confirm_mfa(db, user, field(form, "code").strip())
    if codes is None:
        return account_page(request, user, errors={"code": "Le code d’activation est invalide."}, status_code=422)
    db.commit()
    login_user(request, user)
    return account_page(request, user, recovery_codes=codes, notice="La double authentification est active.")


@router.post("/settings/mfa/desactiver", openapi_extra=form_contract("current_password"))
@router.post("/settings/mfa/secours", openapi_extra=form_contract("current_password"))
def mfa_manage(request: Request, db: Database, user: ActiveUser, form: Form):
    if not limiter.allow(request, "account"):
        return account_page(request, user, errors={"current_password": "Réessayez dans une minute."}, status_code=429)
    if not verify_password(field(form, "current_password"), user.password):
        return account_page(request, user, errors={"current_password": "Le mot de passe actuel est incorrect."}, status_code=422)
    if request.url.path.endswith("/desactiver"):
        disable_mfa(user)
        db.commit()
        login_user(request, user)
        return redirect("/settings/profile", request, "La double authentification a été désactivée.")
    if not mfa_required(user):
        return redirect("/settings/profile")
    codes = regenerate_recovery_codes(user)
    db.commit()
    return account_page(request, user, recovery_codes=codes, notice="Les codes de secours ont été renouvelés.")


def password_fingerprint(user: User) -> str:
    return hashlib.sha256(user.password.encode()).hexdigest()


def reset_tokens(request: Request) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(request.app.state.secret, salt="controle-password-reset")


def send_reset(request: Request, user: User) -> None:
    host = os.getenv("SMTP_HOST")
    origin = os.getenv("CONTROLE_PUBLIC_URL")
    sender = os.getenv("SMTP_FROM")
    if not (host and origin and sender):
        return
    token = reset_tokens(request).dumps([user.id, user.email, password_fingerprint(user)])
    query = urlencode({"token": token, "email": user.email})
    link = f"{origin.rstrip('/')}/reset-password?{query}"
    message = EmailMessage()
    message["Subject"] = "Réinitialisation du mot de passe"
    message["From"] = sender
    message["To"] = user.email
    message.set_content(f"Ce lien est valable pendant une heure.\n\n{link}")
    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if username := os.getenv("SMTP_USERNAME"):
                smtp.login(username, os.environ["SMTP_PASSWORD"])
            smtp.send_message(message)
    except (OSError, KeyError, ValueError):
        logger.warning("Échec de livraison d’un e-mail de réinitialisation.")


@router.get("/forgot-password")
def forgot_page(request: Request):
    return render(request, "forgot_password")


@router.post("/forgot-password", openapi_extra=form_contract("email"))
def forgot(request: Request, db: Database, form: Form):
    email = normalized_email(field(form, "email"))
    if limiter.allow(request, "reset-message", count=4, seconds=300) and valid_email(email):
        user = db.scalar(select(User).where(func.lower(User.email) == email, User.role.in_(User.ROLES)))
        if user is not None:
            send_reset(request, user)
    return render(request, "forgot_password", notice="Si le compte est reconnu, un lien de réinitialisation sera envoyé.")


@router.get("/reset-password")
def reset_page(request: Request, email: str = "", token: str = ""):
    return render(request, "reset_password", values={"email": email[:255], "token": token[:1024]})


@router.post("/reset-password", openapi_extra=form_contract("email", "token", "password", "password_confirmation"))
def reset(request: Request, db: Database, form: Form):
    email = normalized_email(field(form, "email"))
    token = field(form, "token")[:1024]
    values = {"email": email[:255], "token": token}
    if not limiter.allow(request, "reset-password"):
        return render(request, "reset_password", status_code=429, errors={"password": "Réessayez dans une minute."}, values=values)
    password = field(form, "password")
    error = password_error(password, field(form, "password_confirmation"))
    if error:
        return render(request, "reset_password", status_code=422, errors={"password": error}, values=values)
    user = None
    try:
        user_id, token_email, fingerprint = reset_tokens(request).loads(token, max_age=3600)
        if token_email == email:
            user = db.scalar(select(User).where(User.id == user_id).with_hint(User, "WITH (UPDLOCK, HOLDLOCK)", "mssql"))
            if user is not None and (
                user.role not in User.ROLES or user.email != email or password_fingerprint(user) != fingerprint
            ):
                user = None
    except (BadData, TypeError, ValueError):
        pass
    if user is None:
        return render(request, "reset_password", status_code=422, errors={"token": "Le lien est expiré ou invalide."}, values=values)
    user.password = hash_password(password)
    user.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    logout_user(request)
    return redirect("/login", request, "Le mot de passe a été réinitialisé.")
