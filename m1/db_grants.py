"""Reproducible local PostgreSQL capabilities. No login credentials or role creation."""
from psycopg import sql


def owner_grants(db):
    """Additional local console privileges only; never grant to the demo workers."""
    db.execute("""
        GRANT USAGE ON SCHEMA ode_setup TO ode_provision;
        GRANT SELECT, INSERT(site_id,version,actor_id,paused,reason) ON ode_setup.intake_event TO ode_provision;
        GRANT SELECT ON intake_state TO ode_provision;
        GRANT INSERT(actor_id,site_id,action,reason,target_id,details) ON ode_setup.event TO ode_provision;
        GRANT EXECUTE ON FUNCTION ode_setup.verify_stock(uuid,uuid,uuid,integer),
            ode_setup.init_stock(uuid,uuid,uuid,integer),
            ode_setup.adjust_stock(uuid,uuid,uuid,integer,text),
            ode_setup.set_free_stock(uuid,uuid,uuid,integer,integer,bigint,text),
            ode_setup.stock_summary(uuid) TO ode_provision;
        GRANT EXECUTE ON FUNCTION ode_setup.confirm_initial(uuid,bytea,bigint) TO ode_provision;
        GRANT SELECT ON partner_site,slot,policy,product,sku,offer,partner_verified_stock,
            partner_free_stock,partner_availability TO ode_provision;
        GRANT INSERT(active,locality), UPDATE(active) ON zone TO ode_provision;
        GRANT INSERT(id,zone_id,seller_id) ON site TO ode_provision;
        GRANT INSERT(id,label,own_stock), UPDATE(label) ON seller TO ode_provision;
        GRANT INSERT(site_id,seller_id,active,prep_minutes,response_minutes),
            UPDATE(active,prep_minutes,response_minutes) ON partner_site TO ode_provision;
        GRANT INSERT(version) ON policy TO ode_provision;
        GRANT INSERT(id,zone_id,starts_at,ends_at,capacity), UPDATE(capacity) ON slot TO ode_provision;
        GRANT INSERT(label,category,brand,aliases,names),
            UPDATE(label,category,brand,aliases,names) ON product TO ode_provision;
        GRANT INSERT(id,product_id,code,pack,variant,requires_expiry) ON sku TO ode_provision;
        GRANT INSERT(sku_id,seller_id,unit_paise,mrp_paise,listed,eligible),
            UPDATE(unit_paise,mrp_paise,listed,eligible) ON offer TO ode_provision;
    """)


def workforce_grants(db, role):
    # The separate provisioning login is never supplied to an HTTPS server.
    db.execute(sql.SQL("""GRANT USAGE ON SCHEMA public TO ode_provision;
        GRANT SELECT ON principal,site,zone,seller,staff_grant,vendor_grant TO ode_provision;
        GRANT INSERT(enabled) ON principal TO ode_provision;
        GRANT INSERT, UPDATE(ended_at) ON staff_grant,vendor_grant TO ode_provision;
        GRANT INSERT, UPDATE(invitation,invite_until,password_hash,suspended) ON workforce_account TO ode_provision;
        GRANT INSERT ON workforce_admin_event TO ode_provision;
        GRANT SELECT, INSERT ON workforce_recovery TO ode_provision;
        GRANT SELECT ON workforce_account,workforce_budget TO ode_provision;
        GRANT UPDATE(last_step) ON workforce_account TO {role},ode_provision;
        GRANT EXECUTE ON FUNCTION workforce_enabled(uuid) TO {role},ode_provision;
        GRANT INSERT, UPDATE(started_at,attempts) ON workforce_budget TO {role},ode_provision;
        GRANT UPDATE(password_hash,invitation,invite_until,factor) ON workforce_account TO {role};
        GRANT INSERT, UPDATE(seen_at,revoked_at,pending_factor,pending_until)
            ON workforce_session TO {role};
        GRANT INSERT ON workforce_security_event TO {role}""").format(role=sql.Identifier(role)))


def runtime_grants(db, *, workforce: bool, combined: bool):
    if combined and not workforce:
        raise ValueError("combined requires workforce")
    db.execute("GRANT USAGE ON SCHEMA public TO ode_checkout")
    db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO ode_checkout")
    db.execute("REVOKE SELECT ON delivery_stop,customer_destination,quote_destination FROM ode_checkout")
    db.execute("REVOKE SELECT ON workforce_security_event,workforce_admin_event,workforce_recovery FROM ode_checkout")
    # Remove only capabilities installed by the workforce profile. Clear both
    # possible grantees: the demo operator may inherit the checkout role.
    for role in ("ode_checkout", "ode_operator"):
        if not db.execute("SELECT to_regrole(%s)", (role,)).fetchone()[0]:
            continue
        db.execute(sql.SQL("""
            REVOKE SELECT, INSERT ON assignment_seen,shop_shortage,followup_review FROM {role};
            REVOKE SELECT, UPDATE(password_hash,invitation,invite_until,factor,last_step)
                ON workforce_account FROM {role};
            REVOKE SELECT, INSERT, UPDATE(started_at,attempts) ON workforce_budget FROM {role};
            REVOKE SELECT, INSERT, UPDATE(seen_at,revoked_at,pending_factor,pending_until)
                ON workforce_session FROM {role};
            REVOKE INSERT ON workforce_security_event FROM {role};
            REVOKE EXECUTE ON FUNCTION workforce_enabled(uuid) FROM {role}
        """).format(role=sql.Identifier(role)))
    if workforce:
        role = "ode_operator" if combined else "ode_checkout"
        db.execute(sql.SQL("GRANT SELECT ON workforce_account,workforce_session,workforce_budget TO {}")
                   .format(sql.Identifier(role)))
        db.execute(sql.SQL("GRANT SELECT, INSERT ON assignment_seen,shop_shortage,followup_review TO {}").format(sql.Identifier(role)))
        workforce_grants(db,role)
    elif db.execute("SELECT to_regrole('ode_provision')").fetchone()[0]:
        db.execute("""
            REVOKE USAGE ON SCHEMA public FROM ode_provision;
            REVOKE SELECT ON principal,site,zone,seller FROM ode_provision;
            REVOKE INSERT(enabled) ON principal FROM ode_provision;
            REVOKE SELECT, INSERT, UPDATE(ended_at) ON staff_grant,vendor_grant FROM ode_provision;
            REVOKE SELECT, INSERT, UPDATE(invitation,invite_until,password_hash,suspended,last_step)
                ON workforce_account FROM ode_provision;
            REVOKE INSERT ON workforce_admin_event FROM ode_provision;
            REVOKE SELECT, INSERT ON workforce_recovery FROM ode_provision;
            REVOKE SELECT, INSERT, UPDATE(started_at,attempts) ON workforce_budget FROM ode_provision;
            REVOKE EXECUTE ON FUNCTION workforce_enabled(uuid) FROM ode_provision
        """)
    db.execute("""GRANT EXECUTE ON FUNCTION m5_my_destinations(uuid,uuid,uuid),
        m5_write_destination(uuid,uuid,integer,uuid,text,boolean,bytea),
        m5_has_destination(uuid,uuid),m5_remove_destination(uuid,uuid,integer),
        m6_owner_stop(uuid,uuid),m6_rider_destination(uuid,uuid) TO ode_checkout""")
    db.execute("""GRANT EXECUTE ON FUNCTION m1_checkout_customer(uuid),
                  m1_checkout_slot(uuid,uuid), m1_checkout_items(uuid) TO ode_checkout""")
    db.execute("GRANT INSERT (customer_id, site_id, version), UPDATE (consumed, version) ON cart TO ode_checkout")
    db.execute("""GRANT INSERT, DELETE, UPDATE (qty, seen_unit_paise, seen_eligible)
                  ON cart_item TO ode_checkout""")
    db.execute("GRANT INSERT ON quote TO ode_checkout")
    db.execute("GRANT INSERT(enabled) ON principal TO ode_checkout")
    db.execute("GRANT INSERT(principal_id) ON customer TO ode_checkout")
    db.execute("GRANT EXECUTE ON FUNCTION m1_session_parent(text) TO ode_checkout")
    db.execute("""GRANT INSERT(phone_lookup,challenge_id,verifier,expires_at),
                  UPDATE(customer_id,challenge_id,verifier,expires_at,failures,failure_window)
                  ON login_subject TO ode_checkout""")
    db.execute("GRANT INSERT, UPDATE(window_start,sends) ON login_budget TO ode_checkout")
    db.execute("GRANT INSERT, UPDATE(revoked_at) ON customer_session TO ode_checkout")
    db.execute("GRANT UPDATE (booked) ON slot TO ode_checkout")
    db.execute("GRANT UPDATE (held) ON lot TO ode_checkout")
    db.execute("GRANT INSERT ON purchase, seller_group, order_line, revision, charge, reservation, tender, allocation, command_result TO ode_checkout")
    db.execute("GRANT EXECUTE ON FUNCTION m2_live_grants(uuid,text),m2_settle_holds(uuid,boolean,uuid,timestamptz) TO ode_checkout")
    db.execute("GRANT UPDATE(state,fulfilment_version) ON purchase TO ode_checkout")
    db.execute("GRANT UPDATE(disposition,bin_ref) ON reservation TO ode_checkout")
    db.execute("GRANT UPDATE(state) ON tender TO ode_checkout")
    db.execute("GRANT INSERT, UPDATE(packer_id,phase,hold_reason,checked_at,checked_by,checklist) ON packing TO ode_checkout")
    db.execute("GRANT INSERT ON packing_event TO ode_checkout")
    db.execute("REVOKE SELECT ON vendor_grant FROM ode_checkout")
    db.execute("GRANT EXECUTE ON FUNCTION m4_vendor_scope(uuid),m4_lock_vendor_offer(uuid,uuid) TO ode_checkout")
    db.execute("GRANT INSERT ON vendor_availability_event,partner_request,partner_decision,shop_ready,shop_release TO ode_checkout")
    db.execute("GRANT EXECUTE ON FUNCTION m4_service_terms(uuid,uuid),m4_decision_offer(uuid,uuid) TO ode_checkout")
    db.execute("""GRANT INSERT, UPDATE(rider_id,holder_id,phase,delivered_at,proof_id,proof_nonce,
               proof_expires,window_start,wrong_attempts,issues,pickup_manifest) ON delivery_task TO ode_checkout""")
    db.execute("GRANT INSERT ON cod_collection,cash_ack,delivery_event TO ode_checkout")


def rehearsal_grants(db):
    """Fresh isolated roles only. Unlike the old demo, operator is NOT a checkout member."""
    runtime_grants(db, workforce=True, combined=True)
    owner_grants(db)
    db.execute("""
        GRANT USAGE ON SCHEMA public TO ode_operator;
        GRANT SELECT ON ALL TABLES IN SCHEMA public TO ode_operator;
        REVOKE SELECT ON login_subject,login_budget,customer_session,delivery_stop,
            customer_destination,quote_destination,vendor_grant,workforce_security_event,
            workforce_admin_event,workforce_recovery FROM ode_operator;
        GRANT EXECUTE ON FUNCTION m6_rider_destination(uuid,uuid), m2_live_grants(uuid,text),
            m2_settle_holds(uuid,boolean,uuid,timestamptz),m4_vendor_scope(uuid),
            m4_lock_vendor_offer(uuid,uuid),m4_service_terms(uuid,uuid),
            m4_decision_offer(uuid,uuid) TO ode_operator;
        GRANT UPDATE(state,fulfilment_version) ON purchase TO ode_operator;
        GRANT UPDATE(state) ON tender TO ode_operator;
        GRANT INSERT ON vendor_availability_event,partner_decision,shop_ready,shop_release,
            cod_collection,cash_ack,delivery_event TO ode_operator;
        GRANT INSERT, UPDATE(rider_id,holder_id,phase,delivered_at,proof_id,proof_nonce,
            proof_expires,window_start,wrong_attempts,issues,pickup_manifest) ON delivery_task TO ode_operator;

        REVOKE INSERT ON vendor_availability_event,partner_decision,shop_ready,shop_release,
            cod_collection,cash_ack,delivery_event,delivery_task FROM ode_checkout;
        REVOKE UPDATE(rider_id,holder_id,phase,delivered_at,pickup_manifest) ON delivery_task FROM ode_checkout;
        REVOKE EXECUTE ON FUNCTION m6_rider_destination(uuid,uuid),m4_vendor_scope(uuid),
            m4_lock_vendor_offer(uuid,uuid),m4_decision_offer(uuid,uuid) FROM ode_checkout;
    """)
