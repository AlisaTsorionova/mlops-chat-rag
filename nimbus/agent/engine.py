import os
import re
from uuid import uuid4

import httpx

from nimbus.agent import models
from nimbus.agent.retrieval import context_for, find_sources
from nimbus.api.domain import Account, Created, Status, Ticket
from nimbus.settings import TOKENS, cfg

DOMAIN = "http://domain:8001"


def auth(user):
    return {"Authorization": "Bearer " + TOKENS[user]}


async def read_tool(client, user, name, argument):
    if name == "get_account" and argument == "":
        path, schema = "/account", Account
    elif name == "get_service_status" and argument in ("upload", "search", "auth"):
        path, schema = "/status/" + argument, Status
    elif name == "get_ticket" and re.fullmatch(r"T[0-9a-fA-F]{1,32}", argument):
        path, schema = "/tickets/" + argument, Ticket
    else:
        raise ValueError("invalid_arguments")
    response = await client.get(DOMAIN + path, headers=auth(user), timeout=8)
    if response.status_code in (403, 404):
        return {"error": "access_denied"}
    return schema.model_validate(response.raise_for_status().json()).model_dump()


async def write_ticket(user, proposal, lose_response):
    headers = auth(user)
    headers["X-Service-Key"] = os.environ["SERVICE_KEY"]
    body = {"proposal_id": str(proposal["proposal_id"]), "text": proposal["text"]}
    async with httpx.AsyncClient(timeout=10) as client:
        async with client.stream(
            "POST", DOMAIN + "/tickets", headers=headers, json=body
        ) as response:
            response.raise_for_status()
            if lose_response:
                await response.aclose()
                raise httpx.ReadError("lost_response")
            return Created.model_validate_json(await response.aread()).ticket_id


class StepLimit(Exception):
    pass


async def run(db, user, dialog, question, trace):
    async with httpx.AsyncClient(timeout=cfg["agent"]["timeout"]) as client:
        vector = await models.embed(client, "query: " + question)
        context = await context_for(db, user, dialog, question, vector, trace)
        used = set()
        proposal = None
        account = None
        for _ in range(cfg["agent"]["steps"]):
            step = await models.plan(client, context)
            name, arg = step.name, step.argument.strip()
            if name == "finish" and not arg:
                break
            if (name, arg) in used:
                raise StepLimit("repeat")
            used.add((name, arg))
            if name == "search_knowledge" and arg:
                vector = await models.embed(client, "query: " + arg)
                docs = await find_sources(db, arg, vector, trace)
                for doc in docs:
                    if doc not in context["sources"]:
                        context["sources"].append(doc)
                result = {"found": [d["document_id"] for d in docs]}
            elif name == "create_ticket" and arg:
                proposal = {"proposal_id": str(uuid4()), "text": arg}
                result = {"draft": arg, "confirmation_required": True}
            else:
                # Для проверки состояния нужен регион организации
                if (
                    name == "get_service_status"
                    and arg in ("upload", "search", "auth")
                    and not account
                ):
                    account = await read_tool(client, user, "get_account", "")
                    lookup = {"name": "get_account", "argument": "", "result": account}
                    trace.append(lookup)
                    context["tools"].append(lookup)
                    used.add(("get_account", ""))
                result = await read_tool(client, user, name, arg)
                if name == "get_account":
                    account = result
                if (
                    name == "get_service_status"
                    and result["region"] != account["region"]
                ):
                    raise ValueError("region_mismatch")
            entry = {"name": name, "argument": arg, "result": result}
            trace.append(entry)
            context["tools"].append(entry)
            if proposal or "error" in result:
                break
        else:
            raise StepLimit("steps")

        if proposal:
            # Текст уже составлен моделью, показываем его без повторной генерации
            yield {
                "event": "text",
                "text": "Подготовлен черновик. Для создания нужна команда confirm.",
            }
            yield {"event": "proposal", **proposal}
            return

        answer = ""
        async for text in models.answer(client, context):
            answer += text
            yield {"event": "text", "text": text}
        for tool in context["tools"]:
            incident = tool["result"].get("incident_id")
            if answer.strip() and incident and incident not in answer:
                yield {"event": "text", "text": f"\nНомер инцидента: {incident}."}
