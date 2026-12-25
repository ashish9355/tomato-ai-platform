-- Idempotency ledger for the trace worker's usage rollup (exactly-once usage accounting on redelivery)
CREATE TABLE IF NOT EXISTS trace_batches (
    token text PRIMARY KEY,
    at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS trace_batches_at ON trace_batches(at);
