-- Existing sites have no pause. Never infer resume from elapsed time or service startup.
CREATE TABLE ode_setup.intake_event (
    site_id uuid NOT NULL REFERENCES site,
    version bigint NOT NULL CHECK (version > 0),
    actor_id uuid NOT NULL REFERENCES workforce_account,
    paused boolean NOT NULL,
    reason text NOT NULL CHECK (reason ~ '^[a-z][a-z_]{2,47}$'),
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (site_id,version)
);

CREATE VIEW intake_state AS
SELECT s.id AS site_id, coalesce(last.paused,false) AS paused, coalesce(last.version,0) AS version
FROM site s LEFT JOIN LATERAL (
    SELECT e.paused,e.version FROM ode_setup.intake_event e
    WHERE e.site_id=s.id ORDER BY version DESC LIMIT 1
) last ON true;
