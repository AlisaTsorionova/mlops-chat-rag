from pathlib import Path
from secrets import token_urlsafe

with Path(".env").open("x", encoding="utf-8") as file:
    print(Path(".env.example").read_text(encoding="utf-8"), file=file)
    for name in ["ALICE_TOKEN", "BORIS_TOKEN", "ANTON_TOKEN", "OLGA_TOKEN", "DB_PASSWORD", "SERVICE_KEY"]:
        print(f"{name}={token_urlsafe(24)}", file=file)
