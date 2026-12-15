"""App-local FastAPI startup hooks.

Each module here declares ``async def startup(app: FastAPI) -> None``. FastAPIHooks awaits them one
at a time: by the module's optional ``order`` (an ``int``, default ``0``) from lowest to highest,
then by file name from A to Z. Shutdown hooks run in the reverse order (see ``../shutdown``).
"""
