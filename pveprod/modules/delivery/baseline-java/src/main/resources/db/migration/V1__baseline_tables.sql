CREATE TABLE baseline_probe (
    id uuid PRIMARY KEY,
    value text NOT NULL,
    embedding public.vector(3) NOT NULL
);

CREATE INDEX baseline_probe_hnsw
    ON baseline_probe USING hnsw (embedding public.vector_l2_ops);

CREATE TABLE baseline_event_inbox (
    id uuid PRIMARY KEY,
    deliveries integer NOT NULL CHECK (deliveries > 0),
    acknowledged integer NOT NULL DEFAULT 0 CHECK (acknowledged BETWEEN 0 AND deliveries)
);

CREATE TABLE baseline_event_effect (
    id uuid PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE baseline_event_reject (
    id uuid PRIMARY KEY,
    rejected_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON baseline_flyway_history FROM app_runtime;
