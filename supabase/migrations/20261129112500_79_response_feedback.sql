-- KUX-04B1C: owner-scoped response feedback and retry receipts. Runtime activation requires live acceptance.
BEGIN;
ALTER TABLE public.runtime_chat_runs
 ADD CONSTRAINT runtime_chat_runs_feedback_reference_unique
 UNIQUE (execution_id, tenant_id, user_id, conversation_id, assistant_message_id, assistant_message_digest);
CREATE TABLE public.response_feedback (
 tenant_id uuid NOT NULL,
 user_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 assistant_message_id uuid NOT NULL,
 execution_id uuid NOT NULL,
 response_digest char(64) NOT NULL CHECK (response_digest ~ '^[0-9a-f]{64}$'),
 rating text CHECK (rating IN ('helpful','not_helpful')),
 revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY (tenant_id,user_id,conversation_id,assistant_message_id),
 UNIQUE (tenant_id,user_id,conversation_id,assistant_message_id,execution_id,response_digest),
 FOREIGN KEY (conversation_id,tenant_id,user_id)
   REFERENCES public.conversations(conversation_id,tenant_id,user_id) ON DELETE CASCADE,
 FOREIGN KEY (conversation_id,assistant_message_id)
   REFERENCES public.messages(conversation_id,message_id) ON DELETE CASCADE,
 FOREIGN KEY (execution_id,tenant_id,user_id,conversation_id,assistant_message_id,response_digest)
   REFERENCES public.runtime_chat_runs(execution_id,tenant_id,user_id,conversation_id,assistant_message_id,assistant_message_digest) ON DELETE CASCADE
);
CREATE TABLE public.response_feedback_mutation_receipts (
 tenant_id uuid NOT NULL,
 user_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 assistant_message_id uuid NOT NULL,
 execution_id uuid NOT NULL,
 response_digest char(64) NOT NULL,
 idempotency_key uuid NOT NULL,
 request_digest char(64) NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
 rating text CHECK (rating IN ('helpful','not_helpful')),
 revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY (tenant_id,user_id,idempotency_key),
 UNIQUE (tenant_id,user_id,conversation_id,assistant_message_id,revision),
 FOREIGN KEY (tenant_id,user_id,conversation_id,assistant_message_id,execution_id,response_digest)
   REFERENCES public.response_feedback(tenant_id,user_id,conversation_id,assistant_message_id,execution_id,response_digest) ON DELETE CASCADE
);
ALTER TABLE public.response_feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.response_feedback FORCE ROW LEVEL SECURITY;
CREATE POLICY response_feedback_owner ON public.response_feedback FOR ALL
 USING (tenant_id = NULLIF(current_setting('app.current_tenant_id',true),'')::uuid
 AND user_id = NULLIF(current_setting('app.current_user_id',true),'')::uuid)
 WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id',true),'')::uuid
 AND user_id = NULLIF(current_setting('app.current_user_id',true),'')::uuid);
REVOKE ALL ON public.response_feedback FROM PUBLIC;
ALTER TABLE public.response_feedback_mutation_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.response_feedback_mutation_receipts FORCE ROW LEVEL SECURITY;
CREATE POLICY response_feedback_mutation_receipts_owner ON public.response_feedback_mutation_receipts FOR ALL
 USING (tenant_id = NULLIF(current_setting('app.current_tenant_id',true),'')::uuid
 AND user_id = NULLIF(current_setting('app.current_user_id',true),'')::uuid)
 WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id',true),'')::uuid
 AND user_id = NULLIF(current_setting('app.current_user_id',true),'')::uuid);
REVOKE ALL ON public.response_feedback_mutation_receipts FROM PUBLIC;
DO $revoke$
BEGIN
 IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
   REVOKE ALL ON public.response_feedback, public.response_feedback_mutation_receipts FROM anon;
 END IF;
 IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
   REVOKE ALL ON public.response_feedback, public.response_feedback_mutation_receipts FROM authenticated;
 END IF;
END;
$revoke$;
COMMIT;
