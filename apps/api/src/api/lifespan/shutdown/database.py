from db import dispose_engine
from fastapi import FastAPI

# Run after every other shutdown hook: they and the background tasks they stop (an outbox or
# notifications loop) query Postgres through the engine until they return. Disposed earlier, the
# engine would open a fresh pool for those queries that nothing closes.
order = -100


async def shutdown(_app: FastAPI) -> None:
    await dispose_engine()
