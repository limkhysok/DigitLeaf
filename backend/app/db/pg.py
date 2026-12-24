"""PostgreSQL helpers shared by the domain crud modules."""
from typing import Any

from sqlalchemy import Integer, String, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession


def text_to_int(column: Any) -> Any:
    """Read a legacy text column (e.g. tobacco_purchase.vendor) as an integer id.

    Uses the leading digits, so "0123" is 123, and free text is NULL, which never
    matches an id. dl_text_to_int() is created by the baseline migration.
    """
    return func.dl_text_to_int(column, type_=Integer)


def year_of(column: Any) -> Any:
    return extract("year", column)


def same_name(column: Any, name: Any) -> Any:
    """Match a person's name, ignoring case, zero-width spaces and Khmer register marks.

    The same person is spelled with and without them across legacy records.
    The dl_name_match collation is created by the baseline migration.
    """
    return func.rtrim(column, type_=String).collate("dl_name_match") == func.rtrim(name)


async def lock_until_commit(db: AsyncSession, key: str) -> None:
    """Serialize concurrent transactions that use the same key.

    PostgreSQL has no gap locks, so FOR UPDATE can't guard a row that doesn't
    exist yet (the first invoice of the day), and it is rejected on aggregates.
    The lock is released when the transaction commits or rolls back.
    """
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
