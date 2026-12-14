"""Non-mutating infrastructure readiness for canonical memory persistence.

The probe reads no memory rows, supplies no fabricated tenant/user identity,
and never grants a memory capability. ORM column resolution checks the
deployed schema rather than treating SELECT 1 as proof of ledger availability.
"""
from __future__ import annotations

from sqlalchemy import false, select, text

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope

from .ledger_models import (
    ConsentScope, MemoryAssertion, MemoryEpisode, MemoryEvent, MemoryOpenLoop,
    MemoryProspectiveItem, MemoryUserGoal, ProfileFact, ProjectionStatus,
    RetentionPolicy,
)


async def probe_memory_ledger_schema() -> bool:
    """Verify readable mapped columns on the active canonical PG session.

    Deliberately no row sampling, counts, DDL, DML, credentials, or synthetic
    consent. This establishes schema/read-path infrastructure only, not a
    successful scoped recall, durable commit, projection or recovery.
    """
    models = (
        MemoryEvent, MemoryAssertion, MemoryEpisode, ProfileFact,
        ConsentScope, RetentionPolicy, ProjectionStatus, MemoryUserGoal,
        MemoryProspectiveItem, MemoryOpenLoop,
    )
    async with async_transaction_scope() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        for model in models:
            result = await session.execute(select(model.__table__).where(false()))
            if result.first() is not None:
                return False
    return True
