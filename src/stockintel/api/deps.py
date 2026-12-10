"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.db import session_scope


def get_session() -> Iterator[Session]:
    """One database session per request (``stockintel.core.db.session_scope``).

    Tests override this dependency with their own session.
    """
    with session_scope() as session:
        yield session


def get_company_or_404(isin: str, session: Annotated[Session, Depends(get_session)]) -> m.Company:
    from stockintel.api.queries import get_company

    company = get_company(session, isin)
    if company is None:
        raise HTTPException(status_code=404, detail=f"Company {isin} not found")
    return company


SessionDep = Annotated[Session, Depends(get_session)]
CompanyDep = Annotated[m.Company, Depends(get_company_or_404)]
