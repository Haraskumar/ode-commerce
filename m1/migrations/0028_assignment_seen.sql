-- One optional read receipt for the exact assignment, not a custody or order transition.
CREATE TABLE assignment_seen (
    order_id uuid NOT NULL, assignment_version integer NOT NULL,
    rider_id uuid NOT NULL REFERENCES principal, seen_at timestamptz NOT NULL,
    command_key text NOT NULL, expected_version integer NOT NULL,
    PRIMARY KEY(order_id,assignment_version), UNIQUE(rider_id,command_key),
    FOREIGN KEY(order_id,assignment_version) REFERENCES delivery_event(order_id,version)
);

CREATE FUNCTION check_assignment_seen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM purchase p JOIN quote q ON q.id=p.quote_id
        JOIN delivery_task t ON t.order_id=p.id
        JOIN m4_current_assignment a ON a.order_id=p.id AND a.assigned_rider=t.rider_id
        WHERE p.id=NEW.order_id AND p.fulfilment_version=NEW.expected_version
          AND a.version=NEW.assignment_version AND t.rider_id=NEW.rider_id AND t.phase='assigned'
          AND EXISTS (SELECT FROM m2_live_grants(NEW.rider_id,'rider') g WHERE g.site_id=q.site_id)
        FOR UPDATE OF p)
    THEN RAISE EXCEPTION 'not the current assignment' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER current_assignment_seen BEFORE INSERT ON assignment_seen
    FOR EACH ROW EXECUTE FUNCTION check_assignment_seen();
