\set ON_ERROR_STOP on

-- Canonical schema entrypoint. The migration remains the source of truth.
\ir migrations/20261008190000_initial_schema.up.sql
\ir migrations/20261112000000_customer_password_hash.up.sql
\ir migrations/20261113170000_nullable_appointment_vehicle.up.sql
