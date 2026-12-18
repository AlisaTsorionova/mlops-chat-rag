import argparse
import json

import httpx

from nimbus.settings import TOKENS


def chat(api, dialog, text):
    with api.stream("POST", "/chat/" + dialog, json={"text": text}) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            item = json.loads(line[5:])
            if item["event"] == "start":
                print("Запрос", item["request_id"])
            elif item["event"] == "text":
                print(item["text"], end="", flush=True)
            elif item["event"] == "proposal":
                print("\nЧерновик", item["proposal_id"], item["text"])
            elif item["event"] == "finish":
                print("\nСостояние", item["state"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", choices=TOKENS, default="alice")
    commands = parser.add_subparsers(dest="action", required=True)
    message = commands.add_parser("chat")
    message.add_argument("dialog")
    message.add_argument("text")
    confirm = commands.add_parser("confirm")
    confirm.add_argument("dialog")
    confirm.add_argument("proposal_id")
    for action in ["remember", "recall", "forget"]:
        sub = commands.add_parser(action)
        sub.add_argument("key")
        if action == "remember":
            sub.add_argument("value")
    commands.add_parser("trace").add_argument("request_id")
    args = parser.parse_args()
    headers = {"Authorization": "Bearer " + TOKENS[args.user]}
    with httpx.Client(base_url="http://127.0.0.1:8000", headers=headers, timeout=120) as api:
        if args.action == "chat":
            return chat(api, args.dialog, args.text)
        if args.action == "confirm":
            response = api.post(f"/confirm/{args.dialog}/{args.proposal_id}", json={})
        elif args.action == "trace":
            response = api.get("/requests/" + args.request_id)
        elif args.action == "remember":
            response = api.put("/memory/" + args.key, json={"value": args.value})
        elif args.action == "recall":
            response = api.get("/memory/" + args.key)
        else:
            response = api.delete("/memory/" + args.key)
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))
        if response.is_error:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
