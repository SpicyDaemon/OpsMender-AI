"""Database passwords that must never be printed or written, in part or whole.

The shapes SQLAlchemy accepts without percent-encoding (M1-182 review): an
"@", a ":" or a "/", quotes, a space, angle brackets and a bracket. Every run
of four letters or digits in one is a fragment to look for.
"""

from __future__ import annotations

import re

PASSWORDS = [
    "Tr0ub@dor99",
    "Pq4s@Wr7d",
    "Pq4s@Wr7d:Xy9z",
    "Pq4s:Wr7d",
    "Pq4s/Wr7d",
    "Pq4s'Wr7d",
    'Pq4s"Wr7d',
    "Pq4s Wr7d",
    "Pq4s<Wr7d>",
    "Pq4s]Wr7d",
]


def fragments(password: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]{4,}", password)


def database_url(password: str, host: str = "db:5432") -> str:
    return f"postgresql+asyncpg://opsmender:{password}@{host}/opsmender"
