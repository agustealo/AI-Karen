"""Authenticated owner-feedback transaction coordination.

No client principal or attestation is accepted. RuntimePolicy admits the
operation inside the canonical transaction; persistence verifies the source.
"""
from __future__ import annotations

from ai_karen_engine.config.runtime import get_runtime_settings
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer
from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackMutation, FeedbackTarget
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.persistence.repositories.response_feedback_repository import (
    FeedbackReceipt, FeedbackState,
    ResponseFeedbackRepository,
)


class ResponseFeedbackMutation:
    """Coordinate a single owner-scoped write, returning only committed receipts."""

    @staticmethod
    def mutations_enabled(features: object) -> bool:
        return all(
            getattr(features, name, False) is True
            for name in (
                "enable_ag_ui_bridge",
                "enable_ag_ui_durable_runs",
                "enable_response_feedback_mutations",
            )
        )

    @classmethod
    def describe_capabilities(
        cls, *, context: ChatExecutionContext, features: object,
    ) -> dict[str, object]:
        """Authenticated feature discovery only, never response authorization."""
        context.require_authenticated_user()
        if not (
            context.tenant_id and context.user_id
            and context.request_id and context.correlation_id
        ):
            raise PermissionError("Authenticated feedback capability context required")
        enabled = cls.mutations_enabled(features)
        return {"schema_version": 1, "mutation_enabled": enabled}

    async def read_current(
        self, *, context: ChatExecutionContext, target: FeedbackTarget,
    ) -> FeedbackState:
        """Read state for the same owner eligible to mutate this exact response."""
        if not self.mutations_enabled(get_runtime_settings().features):
            raise PermissionError("feedback_mutations_disabled")
        if not isinstance(context, ChatExecutionContext):
            raise PermissionError("feedback_context_required")
        principal = context.require_authenticated_user()
        if not context.request_id or not context.correlation_id:
            raise PermissionError("feedback_context_incomplete")
        if type(target) is not FeedbackTarget:
            raise ValueError("feedback_target_required")
        tenant_id, user_id = str(context.tenant_id), str(context.user_id)
        target.validate_scope(tenant_id=tenant_id, user_id=user_id)
        async with async_transaction_scope(tenant_id, user_id=user_id) as session:
            await RuntimePolicyEnforcer.authorize_response_feedback_write(
                context=context, db_session=session,
            )
            if (
                context.require_authenticated_user() is not principal
                or str(context.tenant_id) != tenant_id
                or str(context.user_id) != user_id
            ):
                raise PermissionError("feedback_context_changed")
            state = await ResponseFeedbackRepository().read_current(
                session, tenant_id=tenant_id, user_id=user_id, target=target,
            )
        return state

    async def execute(
        self, *, context: ChatExecutionContext, mutation: FeedbackMutation,
    ) -> FeedbackReceipt:
        if not self.mutations_enabled(get_runtime_settings().features):
            raise PermissionError("feedback_mutations_disabled")
        if not isinstance(context, ChatExecutionContext):
            raise PermissionError("feedback_context_required")
        principal = context.require_authenticated_user()
        if not context.request_id or not context.correlation_id:
            raise PermissionError("feedback_context_incomplete")
        if type(mutation) is not FeedbackMutation:
            raise ValueError("feedback_mutation_required")
        tenant_id, user_id = str(context.tenant_id), str(context.user_id)
        # Validate canonical scope before opening the transaction.
        mutation.request_digest(tenant_id=tenant_id, user_id=user_id)
        async with async_transaction_scope(tenant_id, user_id=user_id) as session:
            await RuntimePolicyEnforcer.authorize_response_feedback_write(
                context=context, db_session=session,
            )
            if (
                context.require_authenticated_user() is not principal
                or str(context.tenant_id) != tenant_id
                or str(context.user_id) != user_id
            ):
                raise PermissionError("feedback_context_changed")
            receipt = await ResponseFeedbackRepository().mutate(
                session, tenant_id=tenant_id, user_id=user_id, mutation=mutation,
            )
        # The context manager has completed commit and cleanup successfully.
        return receipt
