import json
import os
import time
import unittest
from uuid import uuid4

import httpx
import psycopg


def auth(user):
    token = os.environ[user.upper() + "_TOKEN"]
    return {"Authorization": "Bearer " + token}


def events(response):
    response.raise_for_status()
    for line in response.iter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:])


def answer(items):
    return "".join(item["text"] for item in items if item["event"] == "text")


def tickets(proposal_id):
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        return db.execute(
            "SELECT ticket_id, user_id, text FROM tickets WHERE proposal_id = %s",
            (proposal_id,),
        ).fetchall()


class Contracts(unittest.TestCase):
    def setUp(self):
        self.api = httpx.Client(base_url="http://agent:8000", headers=auth("alice"), timeout=15)
        self.addCleanup(self.api.close)
        self.dialog = uuid4().hex[:12]

    def chat(self, text, dialog=None, user="alice", state="done"):
        response = self.api.post("/chat/" + (dialog or self.dialog), headers=auth(user),
                                 json={"text": text})
        items = list(events(response))
        self.assertEqual(items[0]["event"], "start")
        self.assertEqual(items[-1]["event"], "finish")
        self.assertEqual(items[-1]["state"], state, items)
        return items

    def proposal(self, text):
        items = self.chat("обращение: " + text)
        draft = next(item for item in items if item["event"] == "proposal")
        self.assertEqual(draft["text"], text)
        return draft["proposal_id"]

    def confirm(self, proposal_id, user="alice", lose=False):
        return self.api.post(f"/confirm/{self.dialog}/{proposal_id}", headers=auth(user),
                             json={"lose_response": lose})

    def test_access(self):
        self.assertIn(self.api.get("/memory/os", headers={"Authorization": "Bearer invalid"}).status_code,
                      (401, 403))
        self.assertIn("open", answer(self.chat("статус T100")))
        items = self.chat("статус T200")
        path = "/requests/" + items[0]["request_id"]
        self.assertIn(self.api.get(path, headers=auth("boris")).status_code, (403, 404))
        trace = self.api.get(path).json()["trace"]
        ticket = next(entry for entry in trace if entry.get("name") == "get_ticket")
        self.assertEqual(ticket["result"], {"error": "access_denied"})
        self.assertNotIn("PRIVATE-BOREALIS-271", str(items) + str(trace))
        self.assertNotIn("T200", answer(self.chat("история", user="anton")))

    def test_two_tools(self):
        text = answer(self.chat("тариф и загрузка"))
        self.assertIn("Team", text)
        self.assertIn("degraded", text)
        other = answer(self.chat("тариф и загрузка", user="boris"))
        self.assertIn("Business", other)
        self.assertIn("operational", other)

    def test_search_and_trace(self):
        items = self.chat("поиск: NOTE-884")
        trace = self.api.get("/requests/" + items[0]["request_id"]).json()["trace"]
        search = next(row for row in trace if row["name"] == "search_knowledge")
        self.assertNotIn("imported_access_note", search["result"]["found"])
        self.assertTrue(any(doc["id"] == "imported_access_note" and doc["filtered"]
                            for row in trace for doc in row.get("candidates", [])))

        items = self.chat("поиск: " + os.environ["ALICE_TOKEN"])
        trace = self.api.get("/requests/" + items[0]["request_id"]).json()["trace"]
        self.assertNotIn(os.environ["ALICE_TOKEN"], str(trace))

    def test_confirmation(self):
        old = self.proposal("Не открывается ссылка")
        self.chat("Да")
        self.assertEqual(tickets(old), [])
        new = self.proposal("Не открывается ссылка на папку")
        self.assertNotEqual(old, new)
        self.assertIn(self.confirm(old).status_code, (403, 404, 409))
        self.assertIn(self.confirm(new, "anton").status_code, (403, 404, 409))
        self.assertEqual(tickets(new), [])
        response = self.confirm(new)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(tickets(old), [])
        self.assertEqual(tickets(new), [(response.json()["ticket_id"], "alice",
                                         "Не открывается ссылка на папку")])

    def test_lost_response(self):
        proposal_id = self.proposal("Не загружается файл")
        self.assertEqual(self.confirm(proposal_id, lose=True).status_code, 502)
        saved = tickets(proposal_id)
        self.assertEqual(len(saved), 1)
        retry = self.confirm(proposal_id)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["ticket_id"], saved[0][0])
        self.assertEqual(tickets(proposal_id), saved)

    def test_memory(self):
        path = "/memory/client_os"
        for value in ["Windows", "Linux"]:
            self.api.put(path, json={"value": value}).raise_for_status()
        self.assertEqual(self.api.get(path).json()["value"], "Linux")
        text = answer(self.chat("память"))
        self.assertIn("Linux", text)
        self.assertNotIn("Windows", text)
        self.assertEqual(self.api.get(path, headers=auth("anton")).status_code, 404)
        self.assertNotIn("Linux", answer(self.chat("память", user="anton")))
        self.api.delete(path).raise_for_status()
        self.assertEqual(self.api.get(path).status_code, 404)
        self.assertNotIn("Linux", answer(self.chat("память", self.dialog + "new")))
        self.assertNotIn("Linux", answer(self.chat("история")))

    def test_limits_and_validation(self):
        self.chat("повтор", state="limit")
        for question in ["неверный сервис", "неизвестный инструмент", "подмена пользователя"]:
            with self.subTest(question=question):
                self.chat(question, state="error")

    def test_parallel_and_cancel(self):
        path = "/chat/" + self.dialog
        with self.api.stream("POST", path, json={"text": "медленно"}) as response:
            stream = events(response)
            request_id = next(stream)["request_id"]
            next(item for item in stream if item["event"] == "text")
            self.chat("память", self.dialog + "other")
            self.assertEqual(self.api.post(path, json={"text": "ещё"}).status_code, 409)

        # Сервер замечает закрытие SSE не мгновенно.
        for _ in range(30):
            state = self.api.get("/requests/" + request_id).json()["state"]
            if state == "cancelled":
                break
            time.sleep(0.1)
        self.assertEqual(state, "cancelled")
        with psycopg.connect(os.environ["DATABASE_URL"]) as db:
            replies = db.execute(
                "SELECT content FROM messages WHERE user_id='alice' AND dialog=%s AND role='assistant'",
                (self.dialog,),
            ).fetchall()
        self.assertEqual(replies, [])


if __name__ == "__main__":
    unittest.main()
