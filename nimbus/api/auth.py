from fastapi import Header, HTTPException

from nimbus.settings import TOKENS


def current_user(authorization: str = Header("")):
    for user, token in TOKENS.items():
        if token and authorization == "Bearer " + token:
            return user
    raise HTTPException(401, "Неверный токен")
