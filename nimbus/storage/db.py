import os

import psycopg
from psycopg.rows import dict_row


async def connect():
    return await psycopg.AsyncConnection.connect(
        os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True, connect_timeout=5
    )


async def one(db, sql, params=()):
    cursor = await db.execute(sql, params)
    return await cursor.fetchone()


async def rows(db, sql, params=()):
    cursor = await db.execute(sql, params)
    return await cursor.fetchall()
