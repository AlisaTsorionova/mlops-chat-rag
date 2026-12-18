import hashlib
import json
import os
import tomllib
from pathlib import Path

cfg = tomllib.loads(Path("conf/config.toml").read_text(encoding="utf-8"))
CONFIG = os.getenv("CONFIG", "baseline")
if CONFIG not in ("baseline", "candidate"):
    raise ValueError("CONFIG должен быть baseline или candidate")

EXPERIMENT = os.getenv("EXPERIMENT") == "1"
state = json.loads(Path("data/service_state.json").read_text(encoding="utf-8"))
TOKENS = {}
for person in state["identities"]:
    user = person["user_id"]
    TOKENS[user] = os.environ[user.upper() + "_TOKEN"]


def checksum(folder):
    digest = hashlib.sha256()
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file() and path.suffix != ".pyc":
            digest.update(str(path).encode())
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


VERSION = {
    "config": CONFIG, "model": os.environ["LLM_MODEL"], "embeddings": os.environ["EMBED_MODEL"],
    "code": checksum("nimbus"), "settings": checksum("conf"),
    "prompts": checksum("prompts"), "data": checksum("data")
}
