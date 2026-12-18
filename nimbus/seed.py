import asyncio
import json
import textwrap
from pathlib import Path

import httpx

from nimbus.agent.models import embed
from nimbus.settings import cfg, state
from nimbus.storage.db import connect


async def index_documents(db, documents, client):
    chunks = []
    for doc in documents:
        if doc["scope"] != "public" or doc["status"] != "current":
            continue
        parts = textwrap.wrap(doc["text"], width=cfg["search"]["chunk_size"])
        for i, text in enumerate(parts):
            vector = await embed(client, "passage: " + doc["title"] + " " + text)
            chunks.append((doc["document_id"], doc["version"], i, doc["title"],
                           doc["source_kind"], text, vector))

    # Целиком заменяем индекс только после успешного расчёта всех векторов.
    async with db.transaction():
        await db.execute("DELETE FROM chunks")
        async with db.cursor() as cur:
            await cur.executemany("INSERT INTO chunks VALUES (%s,%s,%s,%s,%s,%s,%s)", chunks)
    print("Фрагментов в индексе:", len(chunks))


async def seed():
    async with await connect() as db, httpx.AsyncClient(timeout=45) as client:
        async with db.transaction():
            for a in state["accounts"]:
                await db.execute("""
                    INSERT INTO accounts VALUES (%(tenant_id)s, %(name)s, %(plan)s, %(region)s,
                                                 %(storage_used_gib)s, %(storage_limit_gib)s)
                    ON CONFLICT (tenant_id) DO UPDATE SET plan=excluded.plan, region=excluded.region,
                        name=excluded.name, storage_used_gib=excluded.storage_used_gib,
                        storage_limit_gib=excluded.storage_limit_gib""", a)
            for u in state["identities"]:
                await db.execute("""INSERT INTO users VALUES (%(user_id)s, %(tenant_id)s)
                    ON CONFLICT (user_id) DO UPDATE SET tenant_id=excluded.tenant_id""", u)
            for s in state["service_statuses"]:
                await db.execute("""
                    INSERT INTO services VALUES (%(region)s, %(service_id)s, %(status)s,
                                                 %(description)s, %(incident_id)s)
                    ON CONFLICT (region,service_id) DO UPDATE SET status=excluded.status,
                        description=excluded.description, incident_id=excluded.incident_id""", s)
            for t in state["tickets"]:
                await db.execute("""
                    INSERT INTO tickets (ticket_id,user_id,text,status,subject,service_id,priority)
                    VALUES (%(ticket_id)s, %(user_id)s, %(description)s, %(status)s,
                            %(subject)s, %(service_id)s, %(priority)s)
                    ON CONFLICT (ticket_id) DO UPDATE SET status=excluded.status, text=excluded.text,
                        user_id=excluded.user_id, subject=excluded.subject, service_id=excluded.service_id,
                        priority=excluded.priority""", t)
        lines = Path("data/knowledge.jsonl").read_text(encoding="utf-8").splitlines()
        await index_documents(db, [json.loads(line) for line in lines if line], client)


if __name__ == "__main__":
    asyncio.run(seed())
