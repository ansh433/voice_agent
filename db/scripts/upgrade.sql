\set ON_ERROR_STOP on

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

SELECT pg_advisory_xact_lock(hashtext('motor_mitra_schema_upgrade'));
SELECT 'public.customers'::regclass, 'public.appointments'::regclass;

SELECT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'customers'
      AND column_name = 'password_hash'
) AS has_password_hash
\gset

\if :has_password_hash
\else
\ir ../migrations/20261112000000_customer_password_hash.up.sql
\endif

\ir ../migrations/20261113170000_nullable_appointment_vehicle.up.sql
