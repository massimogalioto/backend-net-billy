-- Phase 1: deploy before code that creates tenant_admin users.
-- Safe to run repeatedly only after confirming the current constraint name.
BEGIN;

LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE;

ALTER TABLE public.users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE public.users
    ADD CONSTRAINT users_role_check
    CHECK (role IN ('admin', 'operator', 'tenant_admin', 'agent')) NOT VALID;
ALTER TABLE public.users VALIDATE CONSTRAINT users_role_check;
ALTER TABLE public.users ALTER COLUMN role SET DEFAULT 'operator';

COMMIT;

-- Post-check:
-- SELECT role, count(*) FROM public.users GROUP BY role ORDER BY role;
