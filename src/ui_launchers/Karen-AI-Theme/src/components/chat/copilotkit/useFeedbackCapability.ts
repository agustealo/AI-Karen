"use client";

import { useLayoutEffect, useState } from "react";
import { captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { AUTH_INVALIDATED_EVENT, AUTH_USER_UPDATED_EVENT } from "@/lib/auth-events";
import { readFeedbackCapability } from "@/lib/response-feedback-api";

type Admission = { scope: ApiPrincipalScope; conversationId: string };

/** Mount-scoped presentation hint. No authorization or durable client cache. */
export function useFeedbackCapability(
  tenantId: string | undefined, userId: string | undefined, conversationId: string,
): boolean {
  const [admission, setAdmission] = useState<Admission | null>(null);
  useLayoutEffect(() => {
    setAdmission(null);
    if (!tenantId || !userId) return;
    let live = true;
    let pending: AbortController | null = null;
    const invalidate = () => {
      pending?.abort();
      pending = null;
      if (live) setAdmission(null);
    };
    const discover = () => {
      invalidate();
      const scope = captureApiPrincipalScope(tenantId, userId);
      if (!scope || !live) return;
      const controller = new AbortController();
      pending = controller;
      void readFeedbackCapability(scope, controller.signal).then(enabled => {
        if (live && pending === controller && !controller.signal.aborted &&
            isCurrentApiPrincipalScope(scope) && enabled === true) {
          setAdmission({ scope, conversationId });
        }
      }).catch(() => {
        if (live && pending === controller) setAdmission(null);
      });
    };
    // Do not start a new request on invalidation. The canonical auth host
    // decides when an authenticated session becomes available again.
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || ["access_token", "refresh_token", "user_data",
        "kari_session_expected", "kari_login_success_at"].includes(event.key)) invalidate();
    };
    window.addEventListener(AUTH_INVALIDATED_EVENT, invalidate);
    window.addEventListener(AUTH_USER_UPDATED_EVENT, discover);
    window.addEventListener("storage", onStorage);
    discover();
    return () => {
      live = false;
      invalidate();
      window.removeEventListener(AUTH_INVALIDATED_EVENT, invalidate);
      window.removeEventListener(AUTH_USER_UPDATED_EVENT, discover);
      window.removeEventListener("storage", onStorage);
    };
  }, [tenantId, userId, conversationId]);

  return admission !== null && admission.conversationId === conversationId &&
    admission.scope.tenant_id === tenantId && admission.scope.user_id === userId &&
    isCurrentApiPrincipalScope(admission.scope);
}
