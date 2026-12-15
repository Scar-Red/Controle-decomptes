import unicodedata
from datetime import date
from decimal import Decimal

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import Marche, MarcheLine, MarcheVersion, User, lock_market, marche_user, utcnow
from ..utils.files import FileStore, StoredFile
from ..utils.values import clean_input_decimal, decimal_string, normalize_code
from .workflow import DocumentControl, DocumentControlError, transaction


class MarketError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def bureau_account(db: Session, value: str) -> User:
    if value.isascii() and value.isdecimal() and len(value) <= 19 and 1 <= int(value) <= 2**63 - 1:
        account = db.get(User, int(value))
        if account is not None and account.role == User.BUREAU_ORDRE:
            return account
    raise MarketError("bureau_id", "Choisissez un compte du Bureau d’ordre.")


def assign_bureau(db: Session, market_id: int, bureau: User) -> None:
    with transaction(db):
        market = lock_market(db, market_id)
        if market is None:
            raise MarketError("bureau_id", "Ce marché est introuvable.")
        if bureau not in market.users:
            market.users.append(bureau)


def market_details(values: dict[str, str], *, allow_missing_start: bool = False) -> dict:
    details = {}
    for field, limit in (("reference", 64), ("name", 255), ("client", 255), ("prestataire", 255)):
        value = values.get(field, "").strip()
        if field == "reference":
            value = normalize_code(value)
        if not value or len(value.encode("utf-16-le")) // 2 > limit:
            raise MarketError(field, f"Ce champ est obligatoire et limité à {limit} caractères.")
        if any(unicodedata.category(character).startswith("C") for character in value):
            raise MarketError(field, "Ce champ contient un caractère non valide.")
        details[field] = value

    amount = clean_input_decimal(values.get("amount_ht"), unsigned=True)
    if amount is None:
        raise MarketError("amount_ht", "Saisissez un montant positif ou nul avec au plus six décimales.")
    details["amount_ht"] = Decimal(amount)

    for field in ("starts_on", "due_on"):
        value = values.get(field, "")
        if field == "starts_on" and allow_missing_start and not value:
            details[field] = None
            continue
        try:
            details[field] = date.fromisoformat(value)
            if details[field].isoformat() != value:
                raise ValueError
        except ValueError as error:
            raise MarketError(field, "Saisissez une date valide.") from error
    if details["starts_on"] is not None and details["starts_on"] < date(1753, 1, 1):
        raise MarketError("starts_on", "La date de début doit être le 1er janvier 1753 ou après.")
    if details["starts_on"] is not None and details["due_on"] < details["starts_on"]:
        raise MarketError("due_on", "L’échéance doit être à la date de début ou après.")
    return details


def extract_board(store: FileStore, original: StoredFile) -> tuple[list[dict], Decimal | None]:
    try:
        result = DocumentControl(store).extract_board(original)
    except DocumentControlError as error:
        messages = {
            413: "Le bordereau dépasse la taille autorisée.",
            415: "Le format du bordereau n’est pas pris en charge.",
            422: "Le contenu du bordereau est illisible. Vérifiez ses colonnes et l’état du fichier.",
            503: "Le service d’extraction est indisponible. Réessayez dans un instant.",
        }
        raise MarketError("file", messages.get(error.status_code, str(error))) from error
    try:
        issues, rows = result["issues"], result["lines"]
        if not isinstance(issues, list) or any(not isinstance(issue, str) for issue in issues):
            raise ValueError
    except (TypeError, KeyError, ValueError) as error:
        raise MarketError("file", "L’extraction du bordereau a renvoyé un résultat inattendu.") from error
    if issues:
        summary = " ".join(" ".join(issue.split())[:220] for issue in issues[:3])
        raise MarketError("file", f"Corrigez le bordereau avant de créer le marché. {summary}")
    return board_lines(rows), optional_board_amount(result.get("total_ht"))


def optional_board_amount(value: object) -> Decimal | None:
    if value is None:
        return None
    amount = decimal_string(value)
    if amount is None:
        raise MarketError("file", "L’extraction du bordereau a renvoyé un montant illisible.")
    return Decimal(amount)


def optional_board_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().encode("utf-16-le", errors="ignore")[:limit * 2].decode("utf-16-le", errors="ignore")


def board_lines(rows: list[dict]) -> list[dict]:
    message = "Chaque prestation doit fournir un code, une quantité et un prix unitaire HT valides."
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10_000:
        raise MarketError("file", message)
    lines = []
    codes = set()
    for row in rows:
        if not isinstance(row, dict):
            raise MarketError("file", message)
        if not isinstance(row.get("code"), str):
            raise MarketError("file", message)
        code = normalize_code(row["code"])
        quantity = decimal_string(row.get("quantity"), unsigned=True)
        price = decimal_string(row.get("unit_price"), unsigned=True)
        if (
            not 1 <= len(code.encode("utf-16-le")) // 2 <= 64
            or quantity is None
            or price is None
            or any(unicodedata.category(character).startswith("C") for character in code)
        ):
            raise MarketError("file", message)
        if code in codes:
            raise MarketError("file", f"Le code {code} figure plusieurs fois dans le bordereau.")
        codes.add(code)
        lines.append({
            "code": code, "designation": optional_board_text(row.get("designation"), 512),
            "unit": optional_board_text(row.get("unit"), 50), "quantity": Decimal(quantity), "unit_price": Decimal(price),
            "amount_ht": optional_board_amount(row.get("amount_ht")),
        })
    return lines


def create_market(
    db: Session, user: User, details: dict, store: FileStore, original: StoredFile, bureau: User,
) -> Marche:
    try:
        if db.scalar(select(Marche.id).where(Marche.reference == details["reference"])) is not None:
            raise MarketError("reference", "Un marché existe déjà avec ce code.")
        lines, total_ht = extract_board(store, original)
        market = Marche(**details)
        db.add(market)
        db.flush()
        db.execute(marche_user.insert(), [{"marche_id": market.id, "user_id": member} for member in (user.id, bureau.id)])
        version = MarcheVersion(
            marche_id=market.id,
            number=1,
            effective_on=market.starts_on,
            total_ht=total_ht,
            source_file_path=original.path,
            source_file_name=original.name,
            source_sha256=original.sha256,
            source_uploaded_by=user.id,
            source_uploader_name=user.name,
            source_uploaded_at=utcnow(),
        )
        db.add(version)
        db.flush()
        for start in range(0, len(lines), 400):
            db.execute(insert(MarcheLine), [
                {**line, "marche_version_id": version.id} for line in lines[start:start + 400]
            ])
        db.commit()
        return market
    except IntegrityError as error:
        db.rollback()
        if db.scalar(select(Marche.id).where(Marche.reference == details["reference"])) is not None:
            raise MarketError("reference", "Un marché existe déjà avec ce code.") from error
        raise MarketError("file", "Certains codes de lignes se confondent dans le bordereau.") from error
