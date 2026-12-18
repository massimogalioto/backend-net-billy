-- Phase 2: run only after the project owner confirms the four exact user UUIDs.
-- This script intentionally fails until the VALUES block is populated.
BEGIN;

LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE;

CREATE TEMP TABLE approved_tenant_admin_users (
    user_id uuid PRIMARY KEY
) ON COMMIT DROP;

-- Replace this commented template with the four explicitly approved UUIDs:
-- INSERT INTO approved_tenant_admin_users (user_id) VALUES
--   ('00000000-0000-0000-0000-000000000001'),
--   ('00000000-0000-0000-0000-000000000002'),
--   ('00000000-0000-0000-0000-000000000003'),
--   ('00000000-0000-0000-0000-000000000004');

DO $$
BEGIN
    IF (SELECT count(*) FROM approved_tenant_admin_users) <> 4 THEN
        RAISE EXCEPTION 'Exactly four explicitly approved user IDs are required';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM approved_tenant_admin_users approved
        LEFT JOIN public.users users ON users.id = approved.user_id
        WHERE users.id IS NULL OR users.role <> 'operator' OR users.is_active IS NOT TRUE
    ) THEN
        RAISE EXCEPTION 'Every approved ID must identify an active operator';
    END IF;
    IF (
        SELECT count(DISTINCT users.tenant_id)
        FROM public.users users
        JOIN approved_tenant_admin_users approved ON approved.user_id = users.id
    ) <> 4 THEN
        RAISE EXCEPTION 'Approved users must belong to four distinct tenants';
    END IF;
END $$;

UPDATE public.users users
SET role = 'tenant_admin'
FROM approved_tenant_admin_users approved
WHERE users.id = approved.user_id
  AND users.role = 'operator';

DO $$
BEGIN
    IF (
        SELECT count(*)
        FROM public.users users
        JOIN approved_tenant_admin_users approved ON approved.user_id = users.id
        WHERE users.role = 'tenant_admin'
    ) <> 4 THEN
        RAISE EXCEPTION 'Tenant admin promotion verification failed';
    END IF;
END $$;

COMMIT;
