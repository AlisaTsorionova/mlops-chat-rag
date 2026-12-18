import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from nimbus.settings import cfg


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Literal["search_knowledge", "get_account", "get_service_status",
                  "get_ticket", "create_ticket", "finish"]
    argument: str = Field(max_length=700)


def headers(name):
    key = os.getenv(name)
    return {"Authorization": "Bearer " + key} if key else {}


async def embed(client, text):
    response = await client.post(
        os.environ["EMBED_URL"] + "/embeddings",
        headers=headers("EMBED_API_KEY"),
        json={"model": os.environ["EMBED_MODEL"], "input": text}
    )
    vector = response.raise_for_status().json()["data"][0]["embedding"]
    return json.dumps(vector, allow_nan=False)


def request_body(prompt, context):
    system = Path(f"prompts/{prompt}.md").read_text(encoding="utf-8")
    return {
        "model": os.environ["LLM_MODEL"],
        "temperature": cfg["agent"]["temperature"],
        "max_tokens": cfg["agent"]["max_tokens"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]
    }


async def plan(client, context):
    body = request_body("plan", context)
    body["response_format"] = {
        "type": "json_schema", "json_schema": {"name": "action", "schema": Action.model_json_schema()}
    }
    response = await client.post(os.environ["LLM_URL"] + "/chat/completions",
                                 headers=headers("LLM_API_KEY"), json=body)
    message = response.raise_for_status().json()["choices"][0]["message"]
    return Action.model_validate_json(message["content"])


async def answer(client, context):
    body = request_body("answer", context)
    body["stream"] = True
    sources = [f"[{d['document_id']} v{d['version']}]" for d in context["sources"]]
    body["messages"][0]["content"] += "\nДопустимые ссылки на правила: " + ", ".join(sources)
    buffer = ""
    async with client.stream("POST", os.environ["LLM_URL"] + "/chat/completions",
                             headers=headers("LLM_API_KEY"), json=body) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            choices = json.loads(data)["choices"]
            if choices:
                if choices[0].get("finish_reason") == "length":
                    raise ValueError("answer_too_long")
                part = choices[0]["delta"].get("content")
                if part:
                    # Одна ссылка может прийти несколькими токенами.
                    buffer += part
                    if buffer.rfind("[") > buffer.rfind("]"):
                        continue
                    for link in re.findall(r"\[[\w .:-]+\]", buffer):
                        if link not in sources:
                            buffer = buffer.replace(link, "")
                    if buffer:
                        yield buffer
                    buffer = ""
        raise ValueError("incomplete_stream")
