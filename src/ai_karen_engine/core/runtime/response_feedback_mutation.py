"""Authenticated owner-feedback transaction coordination.

No client principal or attestation is accepted. RuntimePolicy admits the
operation inside the canonical transaction; persistence verifies the source.
"""
from __future__ import annotations

from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer
from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackMutation
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.persistence.repositories.response_feedback_repository import (
    FeedbackReceipt,
    ResponseFeedbackRepository,
)


class ResponseFeedbackMutation:
    """Coordinate a single owner-scoped write, returning only committed receipts."""

    async def execute(
        self, *, context: ChatExecutionContext, mutation: FeedbackMutation,
    ) -> FeedbackReceipt:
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
