import os
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from nimbus.api.auth import current_user
from nimbus.storage.db import connect, one

app = FastAPI(title="NimbusDesk")
Service = Literal["upload", "search", "auth"]


class Account(BaseModel):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class Status(BaseModel):
    service_id: Service
    region: str
    status: str
    description: str
    incident_id: str | None


class Ticket(BaseModel):
    ticket_id: str
    text: str
    status: str
    subject: str | None
    service_id: str | None
    priority: str | None


class CreateTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: UUID
    text: str = Field(min_length=1, max_length=700)


class Created(BaseModel):
    ticket_id: str


@app.get("/account", response_model=Account)
async def account(user=Depends(current_user)):
    async with await connect() as db:
        return await one(db, """SELECT accounts.* FROM accounts JOIN users USING (tenant_id)
                                WHERE user_id = %s""", (user,))


@app.get("/status/{service_id}", response_model=Status)
async def service_status(service_id: Service, user=Depends(current_user)):
    async with await connect() as db:
        return await one(db, """SELECT services.* FROM services JOIN accounts USING (region)
                                JOIN users USING (tenant_id)
                                WHERE user_id = %s AND service_id = %s""", (user, service_id))


@app.get("/tickets/{ticket_id}", response_model=Ticket)
async def ticket(ticket_id: str, user=Depends(current_user)):
    async with await connect() as db:
        row = await one(db, "SELECT * FROM tickets WHERE ticket_id = %s AND user_id = %s",
                        (ticket_id, user))
        if not row:
            raise HTTPException(404, "Обращение недоступно")
        return row


@app.post("/tickets", response_model=Created)
async def create_ticket(body: CreateTicket, user=Depends(current_user), x_service_key: str = Header("")):
    if x_service_key != os.environ["SERVICE_KEY"]:
        raise HTTPException(403, "Запись доступна только агенту")
    async with await connect() as db:
        # Ключ принадлежит конкретному пользователю и неизменяемому предложению.
        row = await one(db, """
            INSERT INTO tickets (ticket_id, user_id, text, status, proposal_id)
            VALUES (%s, %s, %s, 'open', %s)
            ON CONFLICT (proposal_id) DO NOTHING RETURNING ticket_id
        """, ("T" + uuid4().hex[:12], user, body.text, body.proposal_id))
        if row:
            return row
        saved = await one(db, """SELECT ticket_id FROM tickets
                                 WHERE proposal_id = %s AND user_id = %s AND text = %s""",
                          (body.proposal_id, user, body.text))
        if not saved:
            raise HTTPException(409, "Содержание предложения изменилось")
        return saved
