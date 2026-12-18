import json
import unittest
from pathlib import Path

import httpx

from nimbus.seed import index_documents
from nimbus.storage.db import connect, rows


class IndexTest(unittest.IsolatedAsyncioTestCase):
    async def test_update(self):
        lines = Path("data/knowledge.jsonl").read_text(encoding="utf-8").splitlines()
        docs = [json.loads(line) for line in lines]
        expected = {(d["document_id"], d["version"]) for d in docs
                    if d["scope"] == "public" and d["status"] == "current"}

        async with await connect() as db, httpx.AsyncClient() as client:
            # После проверки откатываем временную версию документа.
            async with db.transaction(force_rollback=True):
                before = await rows(db, "SELECT document_id,version,chunk_id FROM chunks")
                self.assertEqual({(d["document_id"], d["version"]) for d in before}, expected)
                await index_documents(db, docs, client)
                self.assertEqual(len(before), len(await rows(db, "SELECT chunk_id FROM chunks")))
                current = next(d for d in docs if d["document_id"] == "upload_limits"
                               and d["status"] == "current")
                current["status"] = "obsolete"
                docs.append(dict(current, status="current", version=current["version"] + 1,
                                 text="Лимит одного файла для Team составляет 1500 МиБ."))
                await index_documents(db, docs, client)
                found = await rows(db, "SELECT version,text FROM chunks WHERE document_id='upload_limits'")
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["version"], current["version"] + 1)
                self.assertIn("1500", found[0]["text"])
