CREATE TABLE online_projections (
    stop TEXT NOT NULL REFERENCES trail_stops(code),
    contract_fingerprint TEXT NOT NULL,
    computed_for TEXT NOT NULL,
    condition_revision INTEGER NOT NULL,
    sample_revision INTEGER NOT NULL,
    dev_revision TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    written_at TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY(stop,contract_fingerprint),
    CHECK(expires_at>=computed_for)
);

CREATE INDEX projections_by_write ON online_projections(written_at);
