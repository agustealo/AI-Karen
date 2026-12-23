"""Single governed service boundary for personal-planner operations.

HTTP ingress and ChatRuntime may call this service only with authenticated
UserData. It delegates durable writes to the canonical repository. It never
executes tasks, creates memory, or permits caller-supplied ownership scope.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.services.audit.audit_logging import AuditEvent, AuditEventType, AuditSeverity, get_audit_logger
from ai_karen_engine.core.runtime.presentation_contract import validate_presentation
from ai_karen_engine.core.planner.contracts import (
    CommitmentMutation,
    PersonalCommitment,
    PersistedCommitmentReceipt,
)
from ai_karen_engine.persistence.repositories.personal_planner_repository import (
    PersonalPlannerRepository,
)


class PlannerAuthorizationError(PermissionError):
    """An authenticated, active principal with valid tenant scope is required."""


@dataclass(frozen=True)
class PlannerPrincipal:
    tenant_id: UUID
    owner_id: UUID

    @classmethod
    def from_authenticated_user(cls, user: UserData) -> "PlannerPrincipal":
        if not user or getattr(user, "is_active", False) is not True:
            raise PlannerAuthorizationError("Active authenticated user required")
        if str(user.tenant_id or "").strip() in ("", "default"):
            raise PlannerAuthorizationError("Verified tenant identity required")
        try:
            tenant_id = UUID(str(user.tenant_id))
            owner_id = UUID(str(user.user_id))
        except (TypeError, ValueError) as exc:
            raise PlannerAuthorizationError("Valid tenant and user identities required") from exc
        return cls(tenant_id=tenant_id, owner_id=owner_id)


def _authorize(user: UserData, permission: Permission, *, correlation_id: str | None = None) -> None:
    allowed = get_rbac_manager().has_permission(user, permission)
    get_audit_logger().log_audit_event(AuditEvent(
        event_type=AuditEventType.ACCESS_GRANTED if allowed else AuditEventType.ACCESS_DENIED,
        severity=AuditSeverity.INFO if allowed else AuditSeverity.WARNING,
        message="personal_planner_permission_check",
        user_id=str(user.user_id),
        tenant_id=str(user.tenant_id),
        correlation_id=correlation_id,
        metadata={"permission": permission.value, "resource": "personal_planner"},
    ))
    if not allowed:
        raise PlannerAuthorizationError("Planner permission denied")


class PersonalPlannerService:
    def __init__(self, repository: PersonalPlannerRepository | None = None) -> None:
        self._repository = repository if repository is not None else PersonalPlannerRepository()

    async def list_owned(self, *, user: UserData, limit: int = 20) -> list[PersonalCommitment]:
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        return await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id, limit=limit,
        )

    @staticmethod
    def local_day_window(timezone: str, on_date: date) -> tuple[datetime, datetime]:
        """Half-open aware window [local midnight, next local midnight).

        Computing the next boundary from the local date (not from
        ``start + 24h``) keeps DST-transition days correct: 23h in spring,
        25h in autumn.
        """
        zone = ZoneInfo(timezone)
        start = datetime.combine(on_date, time.min, zone)
        end = datetime.combine(on_date + timedelta(days=1), time.min, zone)
        return start, end

    async def list_today(self, *, user: UserData, timezone: str) -> list[PersonalCommitment]:
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        today = datetime.now(ZoneInfo(timezone)).date()
        start, end = self.local_day_window(timezone, today)
        return await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            due_range=(start, end),
        )

    async def list_due_between(
        self, *, user: UserData, start: datetime, end: datetime,
        limit: int = 20,
    ) -> list[PersonalCommitment]:
        """Bounded due-range read for agenda composition; never cross-owner."""
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        for label, value in (("start", start), ("end", end)):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"Planner due-range {label} must be timezone-aware")
        if start >= end:
            raise ValueError("Planner due-range must end after it starts")
        return await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            due_range=(start, end), limit=limit,
        )

    _OPEN_STATUSES = ["todo", "in_progress"]

    async def list_overdue(self, *, user: UserData, timezone: str,
                           limit: int = 5) -> list[PersonalCommitment]:
        """Bounded open commitments whose due time precedes today's local start."""
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        today = datetime.now(ZoneInfo(timezone)).date()
        start, _end = self.local_day_window(timezone, today)
        return await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            limit=limit, due_before=start, statuses=list(self._OPEN_STATUSES),
        )

    async def list_undated(self, *, user: UserData,
                           limit: int = 5) -> list[PersonalCommitment]:
        """Bounded open commitments without any due time ("Unscheduled")."""
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        return await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            limit=limit, undated=True, statuses=list(self._OPEN_STATUSES),
        )

    async def list_presentation(
        self, *, user: UserData, correlation_id: str, limit: int = 20,
        today_timezone: str | None = None,
    ) -> dict:
        """Read-only presentation derived exclusively from authorized planner records."""
        if not isinstance(correlation_id, str) or not 1 <= len(correlation_id) <= 120:
            raise ValueError("Valid planner correlation ID required")
        commitments = (
            await self.list_today(user=user, timezone=today_timezone)
            if today_timezone else await self.list_owned(user=user, limit=limit)
        )
        if not commitments:
            return {"presentation": None, "empty": True}
        candidate = {
            "schema_version": 1,
            "presentation_id": f"planner-{correlation_id}",
            "component_type": "planner.task_list",
            "evidence_ref": f"planner-owned-read:{correlation_id}",
            "correlation_id": correlation_id,
            "data": {"tasks": [
                {"id": str(item.id), "title": item.title, "status": item.status.value}
                for item in commitments
            ]},
        }
        presentation = validate_presentation(candidate)
        if presentation is None:
            raise ValueError("Planner presentation unavailable")
        return {"presentation": presentation, "empty": False}

    async def get(self, *, user: UserData, commitment_id: UUID) -> PersonalCommitment:
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_READ)
        return await self._repository.get(
            tenant_id=identity.tenant_id,
            owner_id=identity.owner_id,
            commitment_id=commitment_id,
        )

    async def create(
        self, *, user: UserData, title: str, timezone: str,
        idempotency_key: UUID, correlation_id: str,
    ) -> tuple[PersonalCommitment, PersistedCommitmentReceipt]:
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_WRITE, correlation_id=correlation_id)
        if not correlation_id or len(correlation_id) > 128:
            raise ValueError("Correlation ID required")
        return await self._repository.create(
            tenant_id=identity.tenant_id,
            owner_id=identity.owner_id,
            title=title, timezone=timezone,
            idempotency_key=idempotency_key, correlation_id=correlation_id,
        )

    async def update(
        self, *, user: UserData, commitment_id: UUID,
        mutation: CommitmentMutation, correlation_id: str,
    ) -> tuple[PersonalCommitment, PersistedCommitmentReceipt]:
        identity = PlannerPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.PLANNER_WRITE, correlation_id=correlation_id)
        if not correlation_id or len(correlation_id) > 128:
            raise ValueError("Correlation ID required")
        return await self._repository.update(
            tenant_id=identity.tenant_id,
            owner_id=identity.owner_id,
            commitment_id=commitment_id, mutation=mutation,
            correlation_id=correlation_id,
        )
