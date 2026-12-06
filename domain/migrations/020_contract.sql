CREATE TABLE feature_contracts (
    major INTEGER NOT NULL CHECK(major>0),
    minor INTEGER NOT NULL CHECK(minor>=0),
    state TEXT NOT NULL CHECK(state IN ('draft','published')),
    fingerprint TEXT NOT NULL,
    attestation TEXT UNIQUE,
    PRIMARY KEY(major,minor)
);

CREATE TABLE feature_fields (
    major INTEGER NOT NULL,
    minor INTEGER NOT NULL,
    field TEXT NOT NULL,
    attribute TEXT NOT NULL CHECK(attribute IN ('light','slope','water','staff_dusk')),
    unit TEXT NOT NULL,
    mandatory INTEGER NOT NULL CHECK(mandatory IN (0,1)),
    PRIMARY KEY(major,minor,field),
    UNIQUE(major,minor,attribute),
    FOREIGN KEY(major,minor) REFERENCES feature_contracts(major,minor)
);
