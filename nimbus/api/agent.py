import asyncio
import json
import os
import time
from uuid import UUID, uuid4

import anyio
import httpx
import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from nimbus.agent.engine import StepLimit, run, write_ticket
from nimbus.agent.models import embed
from nimbus.api.auth import current_user
from nimbus.settings import EXPERIMENT, TOKENS, VERSION, cfg
from nimbus.storage.db import connect, one

app = FastAPI(title="Агент NimbusDesk")


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1200)


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    value: str = Field(min_length=1, max_length=400)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lose_response: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=100)


@app.get("/health")
async def health():
    async with await connect() as db:
        await db.execute("SELECT '[1,0]'::vector <=> '[0,1]'::vector")
    return {"ok": True, "version": VERSION}


@app.get("/requests/{request_id}")
async def request_info(request_id: UUID, user=Depends(current_user)):
    async with await connect() as db:
        row = await one(db, "SELECT * FROM requests WHERE request_id=%s AND user_id=%s",
                        (request_id, user))
        if not row:
            raise HTTPException(404, "Запрос не найден")
        return row


@app.put("/memory/{key}")
async def remember(key: str, fact: Fact, user=Depends(current_user)):
    async with httpx.AsyncClient(timeout=20) as client:
        vector = await embed(client, "passage: " + fact.value)
    revision = uuid4()
    async with await connect() as db, db.transaction():
        await db.execute("""
            INSERT INTO memory VALUES (%s,%s,%s,%s)
            ON CONFLICT (user_id,key) DO UPDATE SET value=excluded.value, revision=excluded.revision
        """, (user, key, fact.value, revision))
        await db.execute("""
            INSERT INTO memory_index VALUES (%s,%s,%s,%s)
            ON CONFLICT (user_id,key) DO UPDATE SET embedding=excluded.embedding, revision=excluded.revision
        """, (user, key, revision, vector))
    return {"key": key, "value": fact.value}


@app.get("/memory/{key}")
async def recall(key: str, user=Depends(current_user)):
    async with await connect() as db:
        fact = await one(db, "SELECT key,value FROM memory WHERE user_id=%s AND key=%s", (user, key))
        if not fact:
            raise HTTPException(404, "Факт не найден")
        return fact


@app.delete("/memory/{key}")
async def forget(key: str, user=Depends(current_user)):
    async with await connect() as db, db.transaction():
        await db.execute("DELETE FROM memory WHERE user_id=%s AND key=%s", (user, key))
        if not EXPERIMENT:  # В эксперименте воспроизводим запаздывание индекса.
            await db.execute("DELETE FROM memory_index WHERE user_id=%s AND key=%s", (user, key))
    return {"deleted": key}


def event(data):
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


def elapsed(start):
    return round(1000 * (time.perf_counter() - start), 2)


def safe_trace(trace):
    data = json.dumps(trace, ensure_ascii=False)
    for secret in list(TOKENS.values()) + [os.getenv(k) for k in
            ("LLM_API_KEY", "EMBED_API_KEY", "DB_PASSWORD", "SERVICE_KEY")]:
        if secret:
            data = data.replace(secret, "***")
    return data


async def finish(db, request_id, state, trace, start, first=None):
    await db.execute("""
        UPDATE requests SET state=%s, trace=%s::jsonb, first_ms=%s, total_ms=%s WHERE request_id=%s
    """, (state, safe_trace(trace), first, elapsed(start), request_id))


async def stream(user, dialog, question, request_id, start):
    trace = []
    first = draft = None
    answer = ""
    state = "cancelled"
    try:
        yield event({"event": "start", "request_id": request_id})
        async with asyncio.timeout(cfg["agent"]["timeout"]), await connect() as db:
            async for part in run(db, user, dialog, question, trace):
                if part["event"] == "proposal":
                    draft = part
                    continue
                if first is None and part["text"].strip():
                    first = elapsed(start)
                answer += part["text"]
                yield event(part)
        if first is None:
            raise ValueError("empty_answer")
        state = "done"
    except (TimeoutError, httpx.TimeoutException):
        state = "timeout"
    except StepLimit as error:
        state = "limit"
        trace.append({"reason": str(error)})
    except Exception as error:
        state = "error"
        trace.append({"reason": type(error).__name__})
    finally:
        # После отключения клиента успеваем закрыть запрос, даже если генерация отменена.
        with anyio.CancelScope(shield=True):
            async with await connect() as db, db.transaction():
                if state == "done":
                    revisions = trace[0]["revisions"]
                    if draft:
                        answer += "\n" + draft["text"]
                    await db.execute("""
                        INSERT INTO messages (user_id,dialog,role,content,facts)
                        VALUES (%s,%s,'user',%s,%s::uuid[]),(%s,%s,'assistant',%s,%s::uuid[])
                    """, (user, dialog, question, revisions, user, dialog, answer, revisions))
                    if draft:
                        await db.execute("""UPDATE proposals SET state='replaced'
                            WHERE user_id=%s AND dialog=%s AND state='draft'""", (user, dialog))
                        await db.execute("""INSERT INTO proposals (proposal_id,user_id,dialog,text)
                            VALUES (%s,%s,%s,%s)""", (draft["proposal_id"], user, dialog, draft["text"]))
                        trace.append(draft)
                await finish(db, request_id, state, trace, start, first)
    if state == "done" and draft:
        yield event(draft)
    yield event({"event": "finish", "state": state, "request_id": request_id})


@app.post("/chat/{dialog}")
async def chat(dialog: str, message: Message, user=Depends(current_user)):
    start = time.perf_counter()
    request_id = str(uuid4())
    async with await connect() as db:
        await db.execute("INSERT INTO dialogs VALUES (%s,%s) ON CONFLICT DO NOTHING", (user, dialog))
        # После аварийного перезапуска у старого запроса мог не выполниться finally.
        await db.execute("""UPDATE requests SET state='timeout'
            WHERE user_id=%s AND dialog=%s AND state='running'
              AND started_at < now() - make_interval(secs => %s)""",
            (user, dialog, cfg["agent"]["timeout"] + 5))
        try:
            await db.execute("""
                INSERT INTO requests (request_id,user_id,dialog,state,version)
                VALUES (%s,%s,%s,'running',%s)
            """, (request_id, user, dialog, Jsonb(VERSION)))
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, "В диалоге уже обрабатывается запрос")
    return StreamingResponse(stream(user, dialog, message.text, request_id, start),
                             media_type="text/event-stream")


@app.post("/confirm/{dialog}/{proposal_id}")
async def confirm(dialog: str, proposal_id: UUID, body: Confirmation, user=Depends(current_user)):
    start = time.perf_counter()
    request_id = str(uuid4())
    if body.lose_response and not EXPERIMENT:
        raise HTTPException(400, "Имитация сбоя выключена")
    async with await connect() as db:
        async with db.transaction():
            proposal = await one(db, """SELECT * FROM proposals
                WHERE proposal_id=%s AND user_id=%s AND dialog=%s FOR UPDATE""",
                (proposal_id, user, dialog))
            if not proposal or proposal["state"] == "replaced":
                raise HTTPException(404, "Нет такого действующего предложения")
            key = body.idempotency_key or str(proposal_id)
            if proposal["confirm_key"] and proposal["confirm_key"] != key:
                raise HTTPException(409, "У предложения уже есть ключ подтверждения")
            await db.execute("""UPDATE proposals SET state='confirmed', confirm_key=%s
                                WHERE proposal_id=%s""", (key, proposal_id))
            await db.execute("""INSERT INTO requests (request_id,user_id,dialog,state,version)
                VALUES (%s,%s,%s,'writing',%s)""", (request_id, user, dialog, Jsonb(VERSION)))

        trace = [{"name": "confirm", "proposal_id": str(proposal_id), "text": proposal["text"]}]
        try:
            async with asyncio.timeout(12):
                ticket_id = await write_ticket(user, proposal, body.lose_response)
        except (httpx.HTTPError, TimeoutError, ValueError) as error:
            reason = "lost_response" if body.lose_response and isinstance(error, httpx.ReadError) else "write_error"
            trace.append({"name": "create_ticket", "result": reason})
            await finish(db, request_id, "error", trace, start)
            return JSONResponse({"request_id": request_id, "error": reason}, status_code=502)
        trace.append({"name": "create_ticket", "result": {"ticket_id": ticket_id}})
        await db.execute("UPDATE proposals SET ticket_id=%s WHERE proposal_id=%s", (ticket_id, proposal_id))
        await finish(db, request_id, "done", trace, start)
        return {"request_id": request_id, "ticket_id": ticket_id}
