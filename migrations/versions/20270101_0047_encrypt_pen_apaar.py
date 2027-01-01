"""PEN and APAAR ID encrypted like Aadhaar: the number under IDENTITY_ENCRYPTION_KEY, a keyed
index to find a pupil by it, and the last four digits in the clear. The copies inside a
transfer certificate's fields and an application's child are sealed the same way, and PEN
leaves the search text (a search by it goes through the index)

Revision ID: 0047
Revises: 0046
Create Date: 2027-01-01
"""

import base64
import hashlib
import hmac
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_KEYS = ("pen", "apaar_id")


# The app's field encryption and blind index (app/core/crypto.py), copied here so this
# migration keeps working whatever later happens to that module. The keys come from the
# same settings: IDENTITY_ENCRYPTION_KEY, one key or "NEW,OLD".


def _materials() -> list[str]:
    from app.core.config import get_settings

    s = get_settings()
    materials = [k.strip() for k in s.identity_encryption_key.split(",") if k.strip()]
    if not materials:
        if s.is_deployed:
            raise RuntimeError(
                "IDENTITY_ENCRYPTION_KEY must be set to encrypt PEN and APAAR IDs "
                "(the same key that encrypts Aadhaar numbers)"
            )
        materials = [s.secret_key]  # local and test only, as the app itself does
    return materials


def _fernet() -> MultiFernet:
    return MultiFernet(
        [
            Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"identity:{m}".encode()).digest()))
            for m in _materials()
        ]
    )


def _index(value: str, purpose: str) -> str:
    key = hashlib.sha256(f"blind-index:{purpose}:{_materials()[0]}".encode()).digest()
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def _clean(value: Any) -> str:
    return "".join(str(value).split()).replace("-", "")


@contextmanager
def _all_tenants(*tables: str) -> Iterator[sa.Connection]:
    """The owner role is bound by row-level security too, so the rows below would be
    invisible: lift it for the tables read and written here, then put it back."""
    for t in tables:
        op.execute(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
    yield op.get_bind()
    for t in tables:
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")


def _without(search: str, pen: str) -> str:
    """The search text with the PEN taken out (it was the last word put in)."""
    words = search.split(" ")
    for i in range(len(words) - 1, -1, -1):
        if words[i] == pen.lower():
            del words[i]
            break
    return " ".join(words)


def _seal(data: dict[str, Any], f: MultiFernet) -> dict[str, Any]:
    out = dict(data)
    for key in JSON_KEYS:
        value = out.pop(key, None)
        if value:
            digits = _clean(value)
            out[f"{key}_enc"] = f.encrypt(digits.encode()).decode()
            out[f"{key}_last4"] = digits[-4:]
    return out


def _unseal(data: dict[str, Any], f: MultiFernet) -> dict[str, Any]:
    out = dict(data)
    for key in JSON_KEYS:
        token = out.pop(f"{key}_enc", None)
        out.pop(f"{key}_last4", None)
        if token:
            out[key] = _decrypt(f, token)
    return out


def _decrypt(f: MultiFernet, token: str) -> str:
    try:
        return f.decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError(
            "A PEN or APAAR ID can't be decrypted with IDENTITY_ENCRYPTION_KEY; "
            "put back the key it was written with"
        ) from exc


def _json_rows(
    conn: sa.Connection, table: str, column: str, keys: tuple[str, ...]
) -> list[tuple[Any, dict[str, Any]]]:
    # Table, column and keys are this file's own names, never input.
    test = " OR ".join(f"{column} ? '{k}'" for k in keys)
    sql = f"SELECT id, {column} FROM {table} WHERE {test}"  # noqa: S608
    rows = conn.execute(sa.text(sql)).all()
    return [(r[0], r[1] if isinstance(r[1], dict) else json.loads(r[1])) for r in rows]


def _write_json(
    conn: sa.Connection, table: str, column: str, rows: list[tuple[Any, dict[str, Any]]]
) -> None:
    if not rows:
        return
    sql = f"UPDATE {table} SET {column} = :data WHERE id = :id"  # noqa: S608
    stmt = sa.text(sql).bindparams(sa.bindparam("data", type_=JSONB))
    conn.execute(stmt, [{"id": i, "data": d} for i, d in rows])


def upgrade() -> None:
    for col, kind in (
        ("pen_enc", sa.Text()),
        ("pen_index", sa.String(64)),
        ("pen_last4", sa.String(4)),
        ("apaar_enc", sa.Text()),
        ("apaar_index", sa.String(64)),
        ("apaar_last4", sa.String(4)),
    ):
        op.add_column("student", sa.Column(col, kind))
    f = _fernet()

    with _all_tenants("student", "transfer_certificate", "application") as conn:
        rows = conn.execute(
            sa.text(
                "SELECT id, pen, apaar_id, search_text FROM student "
                "WHERE pen IS NOT NULL OR apaar_id IS NOT NULL"
            )
        ).all()
        moved = []
        for sid, plain_pen, plain_apaar, search in rows:
            pen = _clean(plain_pen) if plain_pen else None
            apaar = _clean(plain_apaar) if plain_apaar else None
            moved.append(
                {
                    "id": sid,
                    "pen_enc": f.encrypt(pen.encode()).decode() if pen else None,
                    "pen_index": _index(pen, "pen") if pen else None,
                    "pen_last4": pen[-4:] if pen else None,
                    "apaar_enc": f.encrypt(apaar.encode()).decode() if apaar else None,
                    "apaar_index": _index(apaar, "apaar") if apaar else None,
                    "apaar_last4": apaar[-4:] if apaar else None,
                    "search": _without(search or "", pen) if pen else search,
                }
            )
        if moved:
            conn.execute(
                sa.text(
                    "UPDATE student SET pen_enc = :pen_enc, pen_index = :pen_index, "
                    "pen_last4 = :pen_last4, apaar_enc = :apaar_enc, "
                    "apaar_index = :apaar_index, apaar_last4 = :apaar_last4, "
                    "search_text = :search WHERE id = :id"
                ),
                moved,
            )
        for table, column in (("transfer_certificate", "fields"), ("application", "child")):
            found = _json_rows(conn, table, column, JSON_KEYS)
            _write_json(conn, table, column, [(i, _seal(d, f)) for i, d in found])

    op.execute("DROP INDEX IF EXISTS uq_student_apaar")
    op.execute("DROP INDEX IF EXISTS ix_student_pen")
    op.drop_column("student", "pen")
    op.drop_column("student", "apaar_id")
    op.execute(
        "CREATE UNIQUE INDEX uq_student_apaar ON student (org_id, apaar_index) "
        "WHERE apaar_index IS NOT NULL"
    )
    op.create_index("ix_student_pen_index", "student", ["pen_index"])


def downgrade() -> None:
    op.add_column("student", sa.Column("pen", sa.String(20)))
    op.add_column("student", sa.Column("apaar_id", sa.String(12)))
    enc_keys = tuple(f"{k}_enc" for k in JSON_KEYS)
    with _all_tenants("student", "transfer_certificate", "application") as conn:
        rows = conn.execute(
            sa.text(
                "SELECT id, pen_enc, apaar_enc, search_text FROM student "
                "WHERE pen_enc IS NOT NULL OR apaar_enc IS NOT NULL"
            )
        ).all()
        back = []
        f = _fernet()
        for sid, pen_enc, apaar_enc, search in rows:
            pen = _decrypt(f, pen_enc) if pen_enc else None
            back.append(
                {
                    "id": sid,
                    "pen": pen,
                    "apaar": _decrypt(f, apaar_enc) if apaar_enc else None,
                    "search": f"{search} {pen.lower()}".strip() if pen else search,
                }
            )
        if back:
            conn.execute(
                sa.text(
                    "UPDATE student SET pen = :pen, apaar_id = :apaar, search_text = :search "
                    "WHERE id = :id"
                ),
                back,
            )
        for table, column in (("transfer_certificate", "fields"), ("application", "child")):
            found = _json_rows(conn, table, column, enc_keys)
            _write_json(conn, table, column, [(i, _unseal(d, f)) for i, d in found])

    op.execute("DROP INDEX IF EXISTS uq_student_apaar")
    op.drop_index("ix_student_pen_index", "student")
    for col in ("pen_enc", "pen_index", "pen_last4", "apaar_enc", "apaar_index", "apaar_last4"):
        op.drop_column("student", col)
    op.execute(
        "CREATE UNIQUE INDEX uq_student_apaar ON student (org_id, apaar_id) "
        "WHERE apaar_id IS NOT NULL"
    )
    op.execute("CREATE INDEX ix_student_pen ON student (org_id, pen) WHERE pen IS NOT NULL")
