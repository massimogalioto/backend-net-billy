-- Phase 3: run only after compatible code is deployed and no legacy admin remains.
BEGIN;

LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.users WHERE role = 'admin') THEN
        RAISE EXCEPTION 'Legacy admin users must be resolved before finalizing roles';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.users
        WHERE role NOT IN ('tenant_admin', 'operator', 'agent')
    ) THEN
        RAISE EXCEPTION 'Unknown user roles prevent finalization';
    END IF;
END $$;

ALTER TABLE public.users DROP CONSTRAINT users_role_check;
ALTER TABLE public.users
    ADD CONSTRAINT users_role_check
    CHECK (role IN ('tenant_admin', 'operator', 'agent')) NOT VALID;
ALTER TABLE public.users VALIDATE CONSTRAINT users_role_check;
ALTER TABLE public.users ALTER COLUMN role SET DEFAULT 'operator';

COMMIT;
