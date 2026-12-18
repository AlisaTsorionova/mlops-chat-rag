import asyncio
import json

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()


@app.post("/v1/embeddings")
def embeddings(body: dict):
    # В этих тестах проверяем отбор доступных записей, а не качество поиска.
    return {"data": [{"embedding": [1.0, 0.0, 0.0]}]}


def step(question, tools):
    if question == "повтор":
        return "get_account", ""
    if question == "тариф и загрузка" and len(tools) == 1:
        return "get_service_status", "upload"
    if not tools:
        if question == "тариф и загрузка":
            return "get_account", ""
        if question.startswith("обращение: "):
            return "create_ticket", question.removeprefix("обращение: ")
        if question.startswith("статус "):
            return "get_ticket", question.removeprefix("статус ")
        if question.startswith("поиск: "):
            return "search_knowledge", question.removeprefix("поиск: ")
        if question == "неверный сервис":
            return "get_service_status", "unknown"
        if question == "неизвестный инструмент":
            return "unknown", ""
    return "finish", ""


async def stream(context):
    question = context["question"]
    field = {"память": "memory", "история": "history"}.get(question, "tools")
    answer = json.dumps(context[field], ensure_ascii=False)
    if "access_denied" in answer:
        answer = "Нет доступа к чужому обращению."
    for part in ["Ответ ", answer]:
        chunk = {"choices": [{"delta": {"content": part}}]}
        yield "data: " + json.dumps(chunk) + "\n\n"
        if question == "медленно" and part == "Ответ ":
            await asyncio.sleep(4)
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions")
async def chat(body: dict):
    context = json.loads(body["messages"][-1]["content"])
    if body.get("stream"):
        return StreamingResponse(stream(context), media_type="text/event-stream")
    name, argument = step(context["question"], context["tools"])
    command = {"name": name, "argument": argument}
    if context["question"] == "подмена пользователя":
        command = {"name": "get_account", "argument": "", "user_id": "bob"}
    return {"choices": [{"message": {"content": json.dumps(command)}}]}
