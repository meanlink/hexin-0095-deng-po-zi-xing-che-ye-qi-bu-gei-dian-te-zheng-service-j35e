CREATE TABLE survey_devices (
    reference TEXT PRIMARY KEY,
    partner TEXT NOT NULL,
    medium TEXT NOT NULL CHECK(medium IN ('light','slope')),
    valid_from TEXT NOT NULL,
    expires TEXT NOT NULL,
    source_revision INTEGER NOT NULL DEFAULT 1,
    calibration_error REAL NOT NULL CHECK(calibration_error>=0),
    withdrawn INTEGER NOT NULL DEFAULT 0 CHECK(withdrawn IN (0,1)),
    CHECK(expires>valid_from)
);

CREATE TABLE field_samples (
    monument TEXT NOT NULL REFERENCES survey_devices(reference),
    sequence INTEGER NOT NULL CHECK(sequence>0),
    stop TEXT NOT NULL REFERENCES trail_stops(code),
    measured TEXT NOT NULL,
    value REAL NOT NULL,
    observed_unit TEXT NOT NULL,
    canonical REAL,
    source_revision INTEGER NOT NULL,
    classification TEXT NOT NULL CHECK(classification IN ('valid','unit_incompatible','outside_calibration')),
    checksum TEXT NOT NULL,
    PRIMARY KEY (monument,sequence),
    CHECK ((classification='valid' AND canonical IS NOT NULL) OR
           (classification<>'valid' AND canonical IS NULL))
);

CREATE TABLE survey_heads (
    stop TEXT PRIMARY KEY REFERENCES trail_stops(code),
    revision INTEGER NOT NULL CHECK(revision>0)
);

CREATE INDEX samples_by_stop ON field_samples(stop,measured DESC,monument);
