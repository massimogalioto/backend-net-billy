-- Constraint rollback only. It deliberately refuses to rewrite user roles.
-- Before use, explicitly restore each promoted user by confirmed UUID if required.
BEGIN;

LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.users WHERE role IN ('tenant_admin', 'agent')
    ) THEN
        RAISE EXCEPTION 'Explicit per-user rollback is required before restoring the legacy constraint';
    END IF;
END $$;

ALTER TABLE public.users DROP CONSTRAINT users_role_check;
ALTER TABLE public.users
    ADD CONSTRAINT users_role_check
    CHECK (role IN ('admin', 'operator')) NOT VALID;
ALTER TABLE public.users VALIDATE CONSTRAINT users_role_check;
ALTER TABLE public.users ALTER COLUMN role SET DEFAULT 'operator';

COMMIT;
