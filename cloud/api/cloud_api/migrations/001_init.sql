-- WiseWatch Cloud, first version.
-- Every customer is one row in `companies`. Every other table leads back to it, and every query the API
-- makes on behalf of a person is limited to that person's company.

CREATE TABLE companies (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    active      boolean NOT NULL DEFAULT true,          -- false = suspended: no sign-in, no uploads from its boxes
    keep_days   integer NOT NULL DEFAULT 90 CHECK (keep_days BETWEEN 1 AND 3650),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id    uuid NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    email         text NOT NULL UNIQUE CHECK (email = lower(email)),
    name          text NOT NULL,
    role          text NOT NULL CHECK (role IN ('owner', 'manager', 'viewer')),
    password_hash text,                                 -- NULL until the person opens their invite link
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_login_at timestamptz
);
CREATE INDEX users_company ON users(company_id);

-- Only the SHA-256 of a login cookie, invite link or box key is stored. A stolen database opens no doors.
CREATE TABLE sessions (
    token_hash  text PRIMARY KEY,
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at  timestamptz NOT NULL
);
CREATE INDEX sessions_user ON sessions(user_id);

CREATE TABLE invites (
    token_hash  text PRIMARY KEY,
    user_id     uuid NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,   -- one working link per person
    expires_at  timestamptz NOT NULL
);

CREATE TABLE attempts (                                 -- slows down password guessing
    key          text PRIMARY KEY,
    count        integer NOT NULL,
    window_start timestamptz NOT NULL
);

CREATE TABLE sites (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id       uuid NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    name             text NOT NULL,
    key_hash         text NOT NULL UNIQUE,
    interval_seconds integer NOT NULL DEFAULT 60,       -- how often the box says it will report
    last_seen_at     timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (company_id, name),
    UNIQUE (id, company_id)
);

CREATE TABLE cameras (
    site_id     uuid NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    camera_key  text NOT NULL,                          -- the camera's id in the box's config.yaml
    name        text NOT NULL,
    online      boolean NOT NULL,
    PRIMARY KEY (site_id, camera_key)
);

CREATE TABLE alerts (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id      uuid NOT NULL,
    site_id         uuid NOT NULL,
    external_id     text NOT NULL,                      -- the box's own id: sending an alert twice stores it once
    kind            text NOT NULL,
    title           text NOT NULL,
    camera_name     text NOT NULL,
    zone            text,
    happened_at     timestamptz NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    acknowledged_by text,                               -- the name, so it survives the person being removed
    UNIQUE (site_id, external_id),
    FOREIGN KEY (site_id, company_id) REFERENCES sites(id, company_id) ON DELETE CASCADE
);
CREATE INDEX alerts_feed ON alerts(company_id, happened_at DESC, id DESC);
CREATE INDEX alerts_open ON alerts(company_id) WHERE acknowledged_at IS NULL;
CREATE INDEX alerts_received ON alerts(company_id, received_at);

CREATE TABLE hourly (
    site_id     uuid NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    camera_key  text NOT NULL,
    hour        timestamptz NOT NULL,
    sightings   integer NOT NULL,
    max_people  integer NOT NULL,
    PRIMARY KEY (site_id, camera_key, hour)
);
CREATE INDEX hourly_hour ON hourly(hour);

CREATE TABLE activity (                                 -- who did what (owners can read it)
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id  uuid NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    who         text NOT NULL,
    what        text NOT NULL,
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX activity_feed ON activity(company_id, id DESC);
