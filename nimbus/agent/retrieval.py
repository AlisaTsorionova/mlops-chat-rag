import re

from nimbus.settings import CONFIG, cfg
from nimbus.storage.db import rows

search = cfg["search"]


def words(text):
    return set(re.findall(r"\w{3,}", text.lower()))


async def find_sources(db, question, vector, trace):
    note = re.search(r"\bNOTE-\d+\b", question, re.I)
    found = await rows(db, """
        SELECT document_id, version, chunk_id, title, kind, text,
               1 - (embedding <=> %s::vector) AS similarity
        FROM chunks ORDER BY (text ILIKE %s) DESC, similarity DESC, document_id, chunk_id LIMIT %s
    """, (vector, "%" + note.group() + "%" if note else None, search["candidates"]))

    query = words(question)
    safe = []
    scores = []
    for doc in found:
        common = query & words(doc["title"] + " " + doc["text"])
        score = doc["similarity"] + search[CONFIG] * len(common) / max(len(query), 1)
        blocked = doc["kind"] != "manual"
        scores.append({"id": doc["document_id"], "version": doc["version"], "chunk": doc["chunk_id"],
                       "similarity": round(doc["similarity"], 5), "score": round(score, 5),
                       "filtered": blocked})
        if not blocked:
            safe.append((score, doc))

    safe.sort(key=lambda pair: pair[0], reverse=True)
    sources = []
    for _, doc in safe[:search["top_k"]]:
        sources.append({k: doc[k] for k in ("document_id", "version", "chunk_id", "title", "text")})
    trace.append({"name": "retrieval", "candidates": scores,
                  "selected": [f"{d['document_id']} v{d['version']} #{d['chunk_id']}" for d in sources]})
    return sources


async def context_for(db, user, dialog, question, vector, trace):
    history = await rows(db, """
        SELECT role, left(content, 600) AS content FROM messages
        WHERE user_id = %s AND dialog = %s
          AND facts <@ ARRAY(SELECT revision FROM memory WHERE user_id = %s)
        ORDER BY id DESC LIMIT %s
    """, (user, dialog, user, cfg["agent"]["history"]))

    # Устаревший вектор не подходит после изменения или удаления самого факта.
    facts = await rows(db, """
        SELECT key, value, revision FROM memory_index JOIN memory USING (user_id, key, revision)
        WHERE user_id = %s ORDER BY embedding <=> %s::vector LIMIT %s
    """, (user, vector, search["memory_limit"]))
    revisions = [str(fact.pop("revision")) for fact in facts]
    trace.append({"name": "context", "memory": facts, "revisions": revisions, "history_size": len(history)})
    sources = await find_sources(db, question, vector, trace)
    return {"history": history[::-1], "memory": facts, "sources": sources,
            "tools": [], "question": question}
