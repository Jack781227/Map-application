"""App-local FastAPI shutdown hooks.

Each module here declares ``async def shutdown(app: FastAPI) -> None``. FastAPIHooks awaits them
one at a time, in the reverse of the startup order: by the module's optional ``order`` (an ``int``,
default ``0``) from highest to lowest, then by file name from Z to A. So a lower ``order`` stops
later. A hook that closes something other hooks or their background tasks still use declares a
negative ``order``: fastapi-cache's ``cache.py`` (it closes the cache) declares ``order = -50`` and
fastapi-postgres's ``database.py`` (it disposes the database engine) ``order = -100``, so they run
after every hook that stops work, the database last. A hook that stops a background task waits for
the task to end before it returns, so that the task's last reads and queries run before the cache is
closed and the engine is disposed. A hook of the app's own that uses the cache or the database keeps
an ``order`` above ``-50``; the default ``0`` does.
"""
