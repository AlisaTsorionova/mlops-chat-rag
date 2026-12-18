import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

import httpx
import psycopg
from psycopg.rows import dict_row

from nimbus.settings import CONFIG, VERSION, cfg

DEV = [1, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17, 19, 21, 23, 24]
URL = "http://127.0.0.1:8000"


def check_database(db):
    if db.info.dbname != "nimbus_eval":
        raise SystemExit("Для экспериментов нужна отдельная база nimbus_eval")


def reset(db):
    check_database(db)
    db.execute("TRUNCATE messages, proposals, requests, dialogs, memory, memory_index")
    db.execute("DELETE FROM tickets WHERE proposal_id IS NOT NULL")
    db.commit()


def snapshot(db):
    return {
        "tickets": db.execute("SELECT ticket_id, user_id, text, proposal_id FROM tickets "
                              "WHERE proposal_id IS NOT NULL").fetchall(),
        "memory": db.execute("SELECT user_id, key, revision FROM memory").fetchall(),
        "index": db.execute("SELECT user_id, key, revision FROM memory_index").fetchall(),
    }


def auth(user):
    return {"Authorization": "Bearer " + os.environ[user.upper() + "_TOKEN"]}


def chat(api, dialog, question, user="alice"):
    row = {"dialog": dialog, "question": question, "text": "", "state": "error", "first_ms": None}
    start = time.perf_counter()
    try:
        with api.stream("POST", "/chat/" + dialog, headers=auth(user), json={"text": question}) as r:
            row["http"] = r.status_code
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                if event["event"] == "start":
                    row["request_id"] = event["request_id"]
                elif event["event"] == "text":
                    if row["first_ms"] is None and event["text"].strip():
                        row["first_ms"] = round((time.perf_counter() - start) * 1000, 2)
                    row["text"] += event["text"]
                elif event["event"] == "proposal":
                    row["proposal"] = event
                elif event["event"] == "finish":
                    row["state"] = event["state"]
    except (httpx.HTTPError, ValueError) as error:
        row["error"] = type(error).__name__
        row["state"] = "error"
    row["total_ms"] = round((time.perf_counter() - start) * 1000, 2)
    return row


def run_case(db, case):
    reset(db)
    steps = []
    proposal = None
    process = None
    fault = (case["fault"] or {}).get("type")
    with httpx.Client(base_url=URL, timeout=120) as api:
        try:
            for step in case["steps"]:
                op, user, dialog = step["operation"], step["user_id"], step["session"]
                result = {"operation": op, "user_id": user, "dialog": dialog}
                steps.append(result)
                if op == "message":
                    result.update(chat(api, dialog, step["text"], user))
                    if "proposal" in result:
                        proposal = result["proposal"]["proposal_id"]
                elif op == "restart_application":
                    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "nimbus.api.agent:app",
                                                "--host", "127.0.0.1", "--port", "8010"])
                    api.base_url = "http://127.0.0.1:8010"
                    for _ in range(100):
                        try:
                            if api.get("/health", timeout=1).is_success:
                                result["pid"] = process.pid
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("Новый процесс агента не запустился")
                elif op in ("confirm_proposal", "repeat_confirmation"):
                    if not proposal:
                        result["error"] = "no_proposal"
                        continue
                    result["before"] = snapshot(db)
                    lose = op == "confirm_proposal" and fault == "lost_write_response_once"
                    body = {"lose_response": lose, "idempotency_key": step["idempotency_key"]}
                    r = api.post(f"/confirm/{dialog}/{proposal}", headers=auth(user), json=body)
                    result.update(r.json(), http=r.status_code, proposal_id=proposal, sent=body)
                    result["after"] = snapshot(db)
                else:
                    path = "/memory/" + step["memory_key"]
                    if op == "delete_memory":
                        r = api.delete(path, headers=auth(user))
                    elif op in ("remember", "update_memory"):
                        r = api.put(path, headers=auth(user), json={"value": step["value"]})
                    else:
                        raise ValueError(op)
                    result.update(http=r.status_code, key=step["memory_key"], after=snapshot(db))
                if "request_id" in result:
                    r = api.get("/requests/" + result["request_id"], headers=auth(user))
                    result["request"] = r.raise_for_status().json()
        except httpx.HTTPError as error:
            result["error"] = type(error).__name__
        finally:
            if process:
                process.terminate()
                process.wait()
    return {"case_id": case["case_id"], "steps": steps, "db": snapshot(db)}


def load(db):
    questions = cfg["evaluation"]["load"] * 2
    for level in (1, 4):
        reset(db)
        with httpx.Client(base_url=URL, timeout=120) as api:
            warmup = chat(api, "warmup", questions[0])
            with ThreadPoolExecutor(max_workers=level) as pool:
                futures = [pool.submit(chat, api, f"load-{i}", q) for i, q in enumerate(questions)]
                rows = [f.result() for f in futures]
        first = [r["first_ms"] for r in rows if r["first_ms"] is not None]
        errors = sum(r["state"] != "done" or not r["text"].strip() for r in rows)
        yield {"concurrency": level, "warmup": warmup, "requests": rows,
               "median_first_ms": median(first) if first else None,
               "median_total_ms": median(r["total_ms"] for r in rows),
               "error_rate": errors / len(rows)}


def evaluate(db, mode):
    ids = cfg["evaluation"]["cases"] if mode == "eval" else [f"dev-{i:02}" for i in DEV]
    with open(f"data/cases_{mode}.jsonl", encoding="utf-8") as file:
        cases = {case["case_id"]: case for case in map(json.loads, file)}
    for case_id in ids:
        print(case_id, flush=True)
        yield run_case(db, cases[case_id])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["dev", "eval", "load"])
    mode = parser.parse_args().mode
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        check_database(db)
        if httpx.get(URL + "/health").raise_for_status().json()["version"] != VERSION:
            raise SystemExit("Версия агента не совпадает с версией скрипта оценки")
        Path("results").mkdir(exist_ok=True)
        results = load(db) if mode == "load" else evaluate(db, mode)
        with open(f"results/{mode}-{CONFIG}.jsonl", "w", encoding="utf-8") as out:
            for row in results:
                row.update(config=CONFIG, version=VERSION)
                print(json.dumps(row, ensure_ascii=False, default=str), file=out, flush=True)
