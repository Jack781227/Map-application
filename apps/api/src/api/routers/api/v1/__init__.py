"""Authenticated API group: every route below requires a gateway caller token."""

from fastapi import Depends, HTTPException, status
from mistralai_capabilities.apps.tokens import current_token


def _require_caller() -> None:
    if current_token() is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authenticated caller required",
        )


dependencies = [Depends(_require_caller)]
