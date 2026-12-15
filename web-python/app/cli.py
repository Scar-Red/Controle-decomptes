"""Provision and manage the platform’s SQL database."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .services.auth import hash_password
from .db import Marche, MarcheLine, MarcheVersion, SessionLocal, User, create_schema, lock_market, lock_user, utcnow
from .utils.values import decimal_string, normalize_code


JSON_LIMIT = 5 * 1024 * 1024
DEMO_NAME = "Marché de démonstration"


def _text(value: Any, label: str, length: int) -> str:
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value.encode("utf-16-le")) // 2 > length:
        raise ValueError(f"Le champ {label} doit contenir de 1 à {length} caractères.")
    return value


def _reference(value: Any) -> str:
    normalized = normalize_code(_text(value, "référence", 64))
    return _text(normalized, "référence", 64)


def _init(_args: argparse.Namespace) -> None:
    create_schema()
    print("Schéma de la base prêt.")


def _provision(args: argparse.Namespace) -> None:
    email = _text(args.email, "adresse électronique", 255).lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("Saisissez une adresse électronique valide.")

    password = os.getenv("CONTROLE_USER_PASSWORD")
    if password is None and sys.stdin.isatty():
        password = getpass.getpass("Mot de passe (12 caractères minimum) : ")
    if password is None or len(password) < 12:
        raise ValueError("Saisissez un mot de passe via le terminal ou CONTROLE_USER_PASSWORD (12 caractères minimum).")
    hashed = hash_password(password)
    name = _text(args.name, "nom", 255) if args.name is not None else None
    references = {_reference(reference) for reference in args.marche}

    with SessionLocal() as db, db.begin():
        user = db.scalar(select(User).where(func.lower(User.email) == email))
        if user is not None:
            if not args.replace:
                raise ValueError("Ce compte existe déjà. Utilisez --replace pour le mettre à jour.")
            user = lock_user(db, user.id)
        if user is None:
            user = User(email=email, name=name or email, email_verified_at=utcnow())
            db.add(user)
        elif name is not None:
            user.name = name

        user.password = hashed
        user.role = args.role
        if references:
            markets = list(db.scalars(select(Marche).where(func.upper(Marche.reference).in_(references))))
            if len(markets) != len(references):
                raise ValueError("Au moins une référence de marché est inconnue ou ambiguë.")
            user.marches = markets

    print("Compte enregistré.")


def _parse_board(file: str) -> tuple[str, str, int, date, list[MarcheLine]]:
    if file == "-":
        content = sys.stdin.buffer.read(JSON_LIMIT + 1)
    else:
        with Path(file).open("rb") as handle:
            content = handle.read(JSON_LIMIT + 1)
    if len(content) > JSON_LIMIT:
        raise ValueError("Fournissez un fichier JSON de 5 Mio au maximum.")
    try:
        payload = json.loads(content)
    except (ValueError, RecursionError):
        raise ValueError("Le bordereau doit être un fichier JSON valide.") from None
    if not isinstance(payload, dict):
        raise ValueError("Le bordereau doit être un objet JSON.")

    reference = _reference(payload.get("reference"))
    name = _text(payload.get("name"), "nom", 255)
    number = payload.get("number")
    if type(number) is not int or not 1 <= number <= 2_147_483_647:
        raise ValueError("Le numéro de version doit être un entier positif.")
    try:
        effective_on = date.fromisoformat(payload["effective_on"])
        if effective_on.isoformat() != payload["effective_on"] or effective_on < date(1753, 1, 1):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("La date d’effet doit être une date ISO (AAAA-MM-JJ) à partir du 1ᵉʳ janvier 1753.") from None

    items = payload.get("lines")
    if not isinstance(items, list) or not 1 <= len(items) <= 10_000:
        raise ValueError("Le bordereau doit contenir de 1 à 10 000 lignes.")
    codes: set[str] = set()
    lines: list[MarcheLine] = []
    for row in items:
        if not isinstance(row, dict):
            raise ValueError("Chaque ligne doit comporter un code, une désignation, une unité et un prix HT.")
        code = _reference(row.get("code"))
        if code in codes:
            raise ValueError("Des codes de prestation se répètent après normalisation.")
        codes.add(code)
        price = decimal_string(row.get("unit_price"), unsigned=True)
        if price is None:
            raise ValueError("Chaque prix HT doit être fourni sous forme de chaîne décimale positive ou nulle.")
        quantity = decimal_string(row.get("quantity"), unsigned=True)
        if row.get("quantity") is not None and quantity is None:
            raise ValueError("Chaque quantité renseignée doit être une chaîne décimale positive ou nulle.")
        lines.append(MarcheLine(
            code=code,
            designation=_text(row.get("designation"), "désignation", 512),
            unit=_text(row.get("unit"), "unité", 64),
            quantity=Decimal(quantity) if quantity is not None else None,
            unit_price=Decimal(price),
        ))
    return reference, name, number, effective_on, lines


def _import_board(args: argparse.Namespace) -> None:
    reference, name, number, effective_on, lines = _parse_board(args.fichier)
    with SessionLocal() as db, db.begin():
        market = db.scalar(select(Marche).where(func.upper(Marche.reference) == reference))
        if market is None:
            market = Marche(reference=reference, name=name)
            db.add(market)
            db.flush()
        else:
            market = lock_market(db, market.id)
            if market is None:
                raise ValueError("Le marché a été supprimé pendant l’import.")
        version = db.scalar(
            select(MarcheVersion.id).where(
                MarcheVersion.marche_id == market.id, MarcheVersion.number == number
            )
        )
        if version is not None:
            raise ValueError("Cette version du bordereau existe déjà.")
        db.add(MarcheVersion(marche=market, number=number, effective_on=effective_on, lines=lines))

    print("Bordereau importé.")


def _demo(_args: argparse.Namespace) -> None:
    if os.getenv("APP_ENV", "local") not in {"local", "development", "testing"}:
        raise ValueError("Le bordereau de démonstration est réservé aux environnements locaux et de test.")

    with SessionLocal() as db, db.begin():
        market = db.scalar(select(Marche).where(Marche.reference == "M-001"))
        if market is None:
            market = Marche(reference="M-001", name=DEMO_NAME)
            db.add(market)
            db.flush()
        elif market.name != DEMO_NAME:
            raise ValueError("La référence M-001 est déjà utilisée.")
        else:
            market = lock_market(db, market.id)
            if market is None:
                raise ValueError("Le marché a été supprimé pendant la préparation.")

        version = db.scalar(select(MarcheVersion).where(MarcheVersion.marche_id == market.id, MarcheVersion.number == 1))
        if version is None:
            version = MarcheVersion(marche=market, number=1, effective_on=date(2026, 1, 1))
            db.add(version)
        demo_rows = [
            ("A102", "Terrassement courant", "45", "250.000000"),
            ("B204", "Fourniture de béton", "80", "725.000000"),
        ]
        existing = {line.code for line in version.lines}
        for code, designation, quantity, price in demo_rows:
            if code not in existing:
                version.lines.append(MarcheLine(
                    code=code, designation=designation, unit="m3", quantity=Decimal(quantity), unit_price=Decimal(price),
                ))
    print("Bordereau de démonstration prêt.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Commandes de maintenance de la plateforme de contrôle des décomptes.")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("init", help="Crée ou complète le schéma de la base.").set_defaults(action=_init)
    commands.add_parser("demo", help="Charge le bordereau fictif M-001.").set_defaults(action=_demo)

    provision = commands.add_parser("provision", aliases=["utilisateur"], help="Crée ou met à jour un compte nominatif.")
    provision.add_argument("email")
    provision.add_argument("role", choices=User.ROLES)
    provision.add_argument("--name", help="Nom affiché.")
    provision.add_argument("--marche", action="append", default=[], help="Référence de marché, répétable.")
    provision.add_argument("--replace", action="store_true", help="Autorise la mise à jour d’un compte existant.")
    provision.set_defaults(action=_provision)

    board = commands.add_parser("referentiel", help="Importe un bordereau contractuel JSON.")
    board.add_argument("fichier", help="Chemin du fichier ou - pour l’entrée standard.")
    board.set_defaults(action=_import_board)

    args = parser.parse_args(argv)
    try:
        args.action(args)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    except OSError:
        print("Le fichier n’a pas pu être ouvert.", file=sys.stderr)
        return 2
    except IntegrityError:
        print("Les données entrent en conflit avec une référence, une version ou un compte déjà enregistré.", file=sys.stderr)
        return 1
    except (KeyError, SQLAlchemyError):
        print("La base est inaccessible ou le schéma est incomplet. Vérifiez la configuration et la commande init.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
