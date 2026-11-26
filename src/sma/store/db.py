from pathlib import Path

import aiosqlite

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


async def connect(path: Path | str) -> aiosqlite.Connection:
    conn = await aiosqlite.connect(path)
    try:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.execute("PRAGMA journal_mode = WAL")
        await conn.execute("PRAGMA synchronous = NORMAL")
        await conn.execute("PRAGMA busy_timeout = 5000")
        await migrate(conn)
    except BaseException:
        await conn.close()
        raise
    return conn


async def migrate(conn: aiosqlite.Connection) -> int:
    current = await _user_version(conn)
    for version, file in _migration_files():
        if version <= current:
            continue
        sql = file.read_text(encoding="utf-8")
        script = f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
        try:
            await conn.executescript(script)
        except BaseException:
            await conn.rollback()
            raise
        current = version
    return current


async def _user_version(conn: aiosqlite.Connection) -> int:
    async with conn.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    return int(row[0]) if row is not None else 0


def _migration_files() -> list[tuple[int, Path]]:
    files = [(int(f.name.split("_", 1)[0]), f) for f in MIGRATIONS_DIR.glob("[0-9]*_*.sql")]
    return sorted(files)