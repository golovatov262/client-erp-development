-- Per-loan owner-approved policy; no default changes for other loans.
CREATE TABLE IF NOT EXISTS loan_payment_allocation_policies (
 loan_id integer PRIMARY KEY REFERENCES loans(id),
 fixed_payment numeric(18,2) NOT NULL CHECK (fixed_payment>0),
 include_current_month boolean NOT NULL DEFAULT true,
 early_strategy text NOT NULL DEFAULT 'reduce_term' CHECK (early_strategy='reduce_term'),
 reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
