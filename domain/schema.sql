CREATE TABLE trail_stops (
    code TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    corridor TEXT NOT NULL,
    chainage_m INTEGER NOT NULL CHECK(chainage_m>=0),
    reach TEXT NOT NULL CHECK(reach IN ('outbound','inbound','both')),
    route_offset_m INTEGER NOT NULL CHECK(route_offset_m>=0),
    staff_dusk INTEGER NOT NULL CHECK(staff_dusk IN (0,1)),
    water INTEGER NOT NULL CHECK(water IN (0,1)),
    blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1)),
    condition_revision INTEGER NOT NULL DEFAULT 1 CHECK(condition_revision>0),
    UNIQUE(corridor,chainage_m,reach)
);

CREATE TABLE access_orders (
    reference TEXT PRIMARY KEY,
    stop TEXT NOT NULL REFERENCES trail_stops(code),
    previous_revision INTEGER NOT NULL,
    new_revision INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('closed','open')),
    explanation TEXT NOT NULL,
    inspection TEXT,
    UNIQUE(stop,new_revision),
    CHECK (new_revision=previous_revision+1),
    CHECK ((action='open' AND inspection IS NOT NULL) OR action='closed')
);

CREATE INDEX stops_on_corridor ON trail_stops(corridor, chainage_m);

CREATE TABLE amenity_orders (
    reference TEXT PRIMARY KEY,
    stop TEXT NOT NULL REFERENCES trail_stops(code),
    previous_revision INTEGER NOT NULL,
    new_revision INTEGER NOT NULL,
    previous_water INTEGER NOT NULL CHECK (previous_water IN (0,1)),
    next_water INTEGER NOT NULL CHECK (next_water IN (0,1)),
    previous_staff INTEGER NOT NULL CHECK (previous_staff IN (0,1)),
    next_staff INTEGER NOT NULL CHECK (next_staff IN (0,1)),
    explanation TEXT NOT NULL,
    UNIQUE (stop,new_revision),
    CHECK (new_revision=previous_revision+1),
    CHECK (next_staff<>previous_staff OR next_water<>previous_water)
);
