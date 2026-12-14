-- Recovery milestones do not release the persistent reservation or permit purge.
ALTER TABLE public.model_removal_operations
    DROP CONSTRAINT model_removal_operations_state_check,
    ADD CONSTRAINT model_removal_operations_state_check CHECK (
        state IN ('prepared', 'quarantined', 'restore_requested', 'restored')
    ),
    ADD COLUMN state_changed_at timestamptz NOT NULL DEFAULT clock_timestamp();

CREATE FUNCTION public.enforce_model_removal_transition()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NOT (
        (OLD.state = 'prepared' AND NEW.state = 'quarantined')
        OR (OLD.state = 'quarantined' AND NEW.state = 'restore_requested')
        OR (OLD.state = 'restore_requested' AND NEW.state = 'restored')
    ) THEN
        RAISE EXCEPTION 'Invalid model removal recovery transition' USING ERRCODE = '23514';
    END IF;
    IF (to_jsonb(NEW) - 'state' - 'state_changed_at')
        IS DISTINCT FROM (to_jsonb(OLD) - 'state' - 'state_changed_at') THEN
        RAISE EXCEPTION 'Model removal identity is immutable' USING ERRCODE = '23514';
    END IF;
    NEW.state_changed_at := clock_timestamp();
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.enforce_model_removal_transition() FROM PUBLIC;
CREATE TRIGGER trg_model_removal_transition
    BEFORE UPDATE ON public.model_removal_operations
    FOR EACH ROW EXECUTE FUNCTION public.enforce_model_removal_transition();

DO $acl$
BEGIN
    IF to_regrole('service_role') IS NOT NULL THEN
        EXECUTE 'GRANT UPDATE (state) ON public.model_removal_operations TO service_role';
    END IF;
END
$acl$;

COMMENT ON TABLE public.model_removal_operations IS
    'Operation-bound recovery milestones. Every state retains mutation exclusion; no purge or release authority.';
