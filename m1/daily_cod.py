"""Manager-only current-day COD snapshot. No inferred shift or cash transfer."""
from collections import defaultdict
import json

from django.db import connection, transaction

from .checkout import IST, rows
from .delivery import cash_amounts
from .packing import visibility


def _balances(entries):
    # Net is a cross-check, not permission to offset one collection's excess
    # against another's shortage. Preserve both sides at receipt granularity.
    return {
        "openingPaise": sum(c["openingPaise"] for c in entries),
        "collectedPaise": sum(c["dayCollectedPaise"] for c in entries),
        "acknowledgedPaise": sum(c["dayReceivedPaise"] for c in entries),
        "closingPaise": sum(c["differencePaise"] for c in entries),
        "heldPaise": sum(c["heldPaise"] for c in entries),
        "overagePaise": sum(c["overagePaise"] for c in entries),
    }


@transaction.atomic
def daily_cod(actor, clock):
    with connection.cursor() as cur:
        scope, params = visibility(cur, actor, "manager")
        now = clock().astimezone(IST)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # One statement snapshot. Collapse acknowledgements before joining to
        # tenders: neither split receipts nor split collections multiply a bill.
        facts = rows(cur, """
            WITH scoped AS (
                SELECT p.id, q.site_id, p.state, t.expected_paise, d.phase, d.delivered_at
                FROM purchase p JOIN quote q ON q.id=p.quote_id JOIN tender t ON t.order_id=p.id
                LEFT JOIN delivery_task d ON d.order_id=p.id
                WHERE t.method='cod' AND t.state<>'cancelled'""" + scope + """
            ), ledger AS (
                SELECT c.order_id, c.ref, c.rider_id, c.amount_paise, c.collected_at,
                       coalesce(sum(a.actual_paise),0) AS received,
                       coalesce(sum(a.actual_paise) FILTER (WHERE a.received_at<%s),0) AS prior,
                       max(a.received_at) AS latest,
                       json_agg(json_build_object('handoverRef',a.ref,'actualPaise',a.actual_paise,
                            'receivedAt',a.received_at) ORDER BY a.received_at,a.ref)
                            FILTER (WHERE a.ref IS NOT NULL)::text AS receipts
                FROM scoped s JOIN cod_collection c ON c.order_id=s.id
                LEFT JOIN cash_ack a ON a.collection_ref=c.ref AND a.received_at<=%s
                WHERE c.collected_at<=%s GROUP BY c.ref
            ), context AS (
                SELECT s.*, l.ref, l.rider_id, l.amount_paise, l.collected_at, l.received, l.prior, l.receipts,
                       sum(l.amount_paise) OVER (PARTITION BY s.id) AS paid,
                       bool_or(l.collected_at>=%s OR l.latest>=%s OR l.amount_paise<>l.received)
                           OVER (PARTITION BY s.id) AS active_cash
                FROM scoped s LEFT JOIN ledger l ON l.order_id=s.id
            )
            SELECT * FROM context WHERE state<>'delivered' OR delivered_at IS NULL OR delivered_at>=%s
                OR active_cash OR coalesce(paid,0)<>expected_paise
            ORDER BY id, collected_at, ref""", (*params, start, now, now, start, start, start))

    orders = {}
    riders = defaultdict(list)
    for row in facts:
        order = orders.setdefault(row["id"], {
            "orderId": row["id"], "siteId": row["site_id"], "state": row["state"], "task": row["phase"],
            "billedPaise": row["expected_paise"], "duePaise": row["expected_paise"] - int(row["paid"] or 0),
            "collections": [],
        })
        if row["ref"] is None:
            continue
        amount = row["amount_paise"]
        today = amount if row["collected_at"] >= start else 0
        entry = {
            "collectionRef": row["ref"], "riderId": row["rider_id"], "collectedAt": row["collected_at"],
            "collectedPaise": amount, "acknowledgedPaise": int(row["received"]),
            "openingPaise": amount - today - int(row["prior"]), "dayCollectedPaise": today,
            "dayReceivedPaise": int(row["received"] - row["prior"]),
            "receipts": json.loads(row["receipts"]) if row["receipts"] else [],
        }
        cash_amounts(entry)
        order["collections"].append(entry)
        riders[row["rider_id"]].append(entry)

    trace = list(orders.values())
    totals = _balances([entry for order in trace for entry in order["collections"]])
    totals.update(billedPaise=sum(o["billedPaise"] for o in trace), duePaise=sum(o["duePaise"] for o in trace))
    return {
        "businessDate": now.date(), "timeZone": IST.key, "asOf": now, "totals": totals,
        "riders": [{"riderId": rider, **_balances(entries)} for rider, entries in riders.items()],
        "orders": trace,
    }
