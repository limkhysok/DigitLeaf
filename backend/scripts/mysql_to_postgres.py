"""Copy all data from the old MySQL database into PostgreSQL.

The MySQL side must be at Alembic revision 194da953f1d2 and is only read. The
PostgreSQL side comes from .env and must already have the baseline schema.

Run from backend/ (needs `pip install pymysql`, which the app no longer uses):
    alembic upgrade head
    python -m scripts.mysql_to_postgres "mysql://user:password@host:3306/dbname"

Add --replace to empty the PostgreSQL tables first. Everything happens in one
transaction, so a failure leaves PostgreSQL as it was.
"""
import argparse
import re
import sys
from typing import Any
from urllib.parse import unquote, urlsplit

import psycopg
import pymysql
from psycopg import sql
from pymysql.cursors import SSCursor

from app.core.config import settings

MYSQL_REVISION = "194da953f1d2"
_ZERO_DATE = re.compile(r"^0000-|-00")


def clean_date(value: str | None) -> str | None:
    """MySQL '0000-00-00' and partial dates have no PostgreSQL equivalent."""
    return None if value is None or _ZERO_DATE.search(value[:10]) else value


def clean_text(value: str | None) -> str | None:
    return value.replace("\x00", "") if value else value


def clean_number(value: str | None) -> str | None:
    """Only matters for text columns that became integers ('' -> NULL)."""
    return value or None


def cleaner(data_type: str) -> Any:
    if data_type in ("date", "timestamp without time zone"):
        return clean_date
    if data_type in ("character varying", "text", "json"):
        return clean_text
    return clean_number


def copy_table(my: Any, cur: psycopg.Cursor[Any], table: str, columns: list[tuple[str, str, bool]]) -> int:
    my.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %s", (table,))
    source = {row[0] for row in my.fetchall()}
    target = {name for name, _, _ in columns}
    if source != target:
        raise SystemExit(f"{table}: columns differ between MySQL and PostgreSQL: {sorted(source ^ target)}")

    cleaners = [cleaner(data_type) for _, data_type, _ in columns]
    my.execute("SELECT {} FROM `{}`".format(", ".join(f"`{name}`" for name, _, _ in columns), table))
    copied = 0
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.Identifier(name) for name, _, _ in columns)
    )
    with cur.copy(statement) as copy:
        for row in my:
            copy.write_row([clean(value) for clean, value in zip(cleaners, row)])
            copied += 1

    for name, _, is_identity in columns:
        if is_identity:
            cur.execute(
                sql.SQL("SELECT setval(pg_get_serial_sequence(%s, %s), COALESCE(MAX({c}), 0) + 1, false) FROM {t}").format(
                    c=sql.Identifier(name), t=sql.Identifier(table)
                ),
                (f'"{table}"', name),
            )
    return copied


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mysql_url")
    parser.add_argument("--replace", action="store_true", help="empty the PostgreSQL tables first")
    args = parser.parse_args()

    url = urlsplit(args.mysql_url)
    mysql = pymysql.connect(
        host=url.hostname or "127.0.0.1", port=url.port or 3306,
        user=unquote(url.username or ""), password=unquote(url.password or ""),
        database=url.path.lstrip("/"), charset="utf8mb4",
        conv={},  # keep every value as MySQL's own text, so numbers copy exactly
        cursorclass=SSCursor,
    )
    assert settings.DATABASE_URL is not None
    with mysql, psycopg.connect(settings.DATABASE_URL.replace("+asyncpg", "")) as pg, pg.cursor() as cur:
        my = mysql.cursor()
        my.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        my.execute("START TRANSACTION READ ONLY")
        my.execute("SELECT version_num FROM alembic_version")
        revisions = [row[0] for row in my.fetchall()]
        if revisions != [MYSQL_REVISION]:
            raise SystemExit(f"MySQL is at revision {revisions}, expected {MYSQL_REVISION}. Upgrade it first.")

        cur.execute(
            """SELECT table_name, column_name, data_type, is_identity = 'YES'
               FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name <> 'alembic_version'
               ORDER BY table_name, ordinal_position"""
        )
        tables: dict[str, list[tuple[str, str, bool]]] = {}
        for table, name, data_type, is_identity in cur.fetchall():
            tables.setdefault(table, []).append((name, data_type, is_identity))
        if not tables:
            raise SystemExit("PostgreSQL has no tables. Run `alembic upgrade head` first.")

        names = sql.SQL(", ").join(map(sql.Identifier, tables))
        if args.replace:
            cur.execute(sql.SQL("TRUNCATE {}").format(names))
        else:
            for table in tables:
                cur.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(table)))
                row = cur.fetchone()
                if row and row[0]:
                    raise SystemExit(f"PostgreSQL table {table} already has data. Use --replace to overwrite it.")

        # Parents before children, so foreign keys hold while copying.
        order = sorted(tables, key=lambda t: (t in ("dl_role_permission", "dl_user_role"), t))
        total = 0
        for table in order:
            copied = copy_table(my, cur, table, tables[table])
            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
            row = cur.fetchone()
            if not row or row[0] != copied:
                raise SystemExit(f"{table}: read {copied} rows but PostgreSQL has {row}")
            total += copied
            print(f"{table}: {copied}")
        cur.execute("ANALYZE")
    print(f"Copied {total} rows into {len(tables)} tables.")


if __name__ == "__main__":
    sys.exit(main())
