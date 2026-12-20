"""Owner-authenticated bulk CSV catalogue importer (local N1B).

Uses ONE owner_action transaction for apply, and a READ ONLY transaction for dry-run.
Never writes stock over existing verified balances, never deletes by omission, and
never uses floating-point arithmetic for INR prices.
"""
import argparse
import csv
from dataclasses import dataclass
from getpass import GetPassWarning, getpass
import hashlib
import io
import json
from pathlib import Path
import sys
from uuid import UUID
import warnings

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from psycopg.types.json import Jsonb

from . import provision
from .checkout import Denied
from .workforce_admin import owner_action, require_console

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1000
REQUIRED_COLUMNS = (
    "sku_code", "name_en", "name_gu", "name_hi", "brand", "category", "aliases",
    "pack", "variant", "requires_expiry", "selling_price_inr", "mrp_inr",
    "fee_eligible", "listed",
)
OPTIONAL_COLUMNS = ("initial_verified_stock",)
ALLOWED_COLUMNS = set(REQUIRED_COLUMNS) | set(OPTIONAL_COLUMNS)


class ImportRejected(Denied):
    def __init__(self, errors: list[dict], summary: dict | None = None):
        super().__init__(400, "import_rejected")
        self.errors = errors
        self.summary = summary or {}


@dataclass(frozen=True)
class ImportRow:
    row: int
    sku_code: str
    name_en: str
    name_gu: str
    name_hi: str
    brand: str
    category: str
    aliases: list[str]
    pack: str
    variant: str
    requires_expiry: bool
    unit_paise: int
    mrp_paise: int
    eligible: bool
    listed: bool
    initial_verified_stock: int | None


def _parse_bool(raw: str, field: str) -> bool:
    value = raw.strip().lower()
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"{field} must be 'true' or 'false'")


def _parse_initial_stock(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if not text.isascii() or not text.isdigit():
        raise ValueError("initial_verified_stock must be blank or a non-negative whole number")
    value = int(text)
    if value > 2**31 - 1:
        raise ValueError("initial_verified_stock exceeds maximum supported integer")
    return value


def _check_spreadsheet_formula(value: str, field: str) -> None:
    # Reject accidental Excel formula exports on text/code fields (except aliases/empty).
    if value and value[0] in ("=", "@"):
        raise ValueError(f"{field} cannot start with '{value[0]}' (remove spreadsheet formula)")


def _read_bounded(file_path: Path) -> bytes:
    """Read at most MAX_BYTES + 1 so oversized files are rejected without full allocation."""
    with Path(file_path).open("rb") as handle:
        return handle.read(MAX_BYTES + 1)


def parse_csv_bytes(raw: bytes) -> tuple[list[ImportRow], list[dict], str]:
    """Strictly parse UTF-8 / UTF-8-BOM CSV bytes into validated ImportRow records."""
    if len(raw) > MAX_BYTES:
        return [], [{"row": 0, "sku_code": "", "field": "file", "message": f"File exceeds {MAX_BYTES} bytes limit"}], ""
    if b"\x00" in raw:
        return [], [{"row": 0, "sku_code": "", "field": "file", "message": "File contains NUL bytes"}], ""
    digest = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        return [], [{"row": 0, "sku_code": "", "field": "file", "message": f"File must be valid UTF-8: {exc.reason}"}], digest

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
    except csv.Error as exc:
        return [], [{"row": 1, "sku_code": "", "field": "header", "message": f"Malformed CSV header: {exc}"}], digest
    if not header:
        return [], [{"row": 0, "sku_code": "", "field": "header", "message": "CSV file is empty"}], digest
    columns = [col.strip() for col in header]
    if len(columns) != len(set(columns)):
        seen, dups = set(), []
        for col in columns:
            if col in seen and col not in dups:
                dups.append(col)
            seen.add(col)
        return [], [{"row": 1, "sku_code": "", "field": "header", "message": f"Duplicate column(s): {', '.join(dups)}"}], digest
    missing = [col for col in REQUIRED_COLUMNS if col not in columns]
    unknown = [col for col in columns if col not in ALLOWED_COLUMNS]
    if missing or unknown:
        parts = []
        if missing:
            parts.append("missing: " + ", ".join(missing))
        if unknown:
            parts.append("unknown: " + ", ".join(unknown))
        return [], [{"row": 1, "sku_code": "", "field": "header", "message": "Invalid columns (" + "; ".join(parts) + ")"}], digest

    parsed: list[ImportRow] = []
    errors: list[dict] = []
    seen_codes: dict[str, int] = {}
    data_rows = 0
    row_number = 1
    while True:
        try:
            cells = next(reader)
            row_number += 1
        except StopIteration:
            break
        except csv.Error as exc:
            row_number += 1
            errors.append({"row": row_number, "sku_code": "", "field": "file",
                           "message": f"Malformed CSV syntax or oversized field: {exc}"})
            break
        if not any(cell.strip() for cell in cells):
            continue
        data_rows += 1
        if data_rows > MAX_ROWS:
            errors.append({"row": row_number, "sku_code": "", "field": "file",
                           "message": f"File exceeds maximum of {MAX_ROWS} data rows"})
            break
        if len(cells) != len(columns):
            errors.append({"row": row_number, "sku_code": "", "field": "row",
                           "message": f"Expected {len(columns)} columns, found {len(cells)}"})
            continue
        rec = dict(zip(columns, cells))
        code_hint = rec["sku_code"].strip().upper()
        row_errors = False

        def fail(field: str, msg: str):
            nonlocal row_errors
            row_errors = True
            errors.append({"row": row_number, "sku_code": code_hint, "field": field, "message": msg})

        try:
            code = provision.sku_code(rec["sku_code"])
        except ValueError:
            fail("sku_code", "Use 2-64 ASCII letters, digits, '.', '_' or '-' (starting with letter or digit)")
            code = ""
        if code:
            if code.lower() in seen_codes:
                fail("sku_code", f"Duplicate sku_code in file (already used on row {seen_codes[code.lower()]})")
            else:
                seen_codes[code.lower()] = row_number

        def text_field(col: str, required: bool = False) -> str:
            raw_val = rec[col]
            try:
                _check_spreadsheet_formula(raw_val.strip(), col)
                return provision.label(raw_val) if required else provision.optional_text(raw_val)
            except ValueError as exc:
                fail(col, str(exc) if "formula" in str(exc) else (
                    f"{col} is required (1-128 characters, no control chars)" if required
                    else f"{col} must be <=128 characters with no control chars"
                ))
                return ""

        name_en = text_field("name_en", required=True)
        name_gu = text_field("name_gu")
        name_hi = text_field("name_hi")
        brand = text_field("brand")
        category = text_field("category")
        pack = text_field("pack", required=True)
        variant = text_field("variant")
        try:
            aliases_raw = rec["aliases"].strip()
            _check_spreadsheet_formula(aliases_raw, "aliases")
            aliases = provision.alias_list(aliases_raw)
        except ValueError:
            fail("aliases", "Pipe-separated aliases (max 20 items, <=64 chars each, no control chars/formulas)")
            aliases = []

        def bool_field(col: str) -> bool:
            try:
                return _parse_bool(rec[col], col)
            except ValueError as exc:
                fail(col, str(exc))
                return False

        requires_expiry = bool_field("requires_expiry")
        eligible = bool_field("fee_eligible")
        listed = bool_field("listed")

        try:
            unit_paise = provision.rupees_to_paise(rec["selling_price_inr"], positive=True)
        except ValueError:
            fail("selling_price_inr", "Use positive INR amount with up to 2 decimals, e.g. 40, 99.50 (no ₹ or commas)")
            unit_paise = 0
        try:
            mrp_paise = provision.rupees_to_paise(rec["mrp_inr"], positive=True)
        except ValueError:
            fail("mrp_inr", "Use positive INR amount with up to 2 decimals, e.g. 120.00 (no ₹ or commas)")
            mrp_paise = 0
        if unit_paise and mrp_paise and unit_paise > mrp_paise:
            fail("selling_price_inr", "Selling price cannot be greater than MRP")

        initial_stock = None
        if "initial_verified_stock" in rec:
            try:
                initial_stock = _parse_initial_stock(rec["initial_verified_stock"])
            except ValueError as exc:
                fail("initial_verified_stock", str(exc))

        if not row_errors:
            parsed.append(ImportRow(
                row=row_number, sku_code=code, name_en=name_en, name_gu=name_gu, name_hi=name_hi,
                brand=brand, category=category, aliases=aliases, pack=pack, variant=variant,
                requires_expiry=requires_expiry, unit_paise=unit_paise, mrp_paise=mrp_paise,
                eligible=eligible, listed=listed, initial_verified_stock=initial_stock,
            ))

    if data_rows == 0 and not errors:
        errors.append({"row": 0, "sku_code": "", "field": "file", "message": "CSV contains no product rows"})
    return parsed, errors, digest


def _empty_summary(row_count: int, digest: str, dry_run: bool, update_master: bool) -> dict:
    return {
        "mode": "dry_run" if dry_run else "apply",
        "update_master": update_master,
        "file_sha256": digest,
        "rows": row_count,
        "sku_created": 0,
        "sku_updated": 0,
        "sku_unchanged": 0,
        "offer_created": 0,
        "offer_updated": 0,
        "offer_unchanged": 0,
        "stock_initialized": 0,
        "stock_ignored_existing": 0,
        "master_changes": [],
        "master_plan_hash": None,
        "errors": [],
    }


def _master_plan_hash(changes: list[dict], *, site_id: UUID, seller: UUID) -> str | None:
    if not changes:
        return None
    plan = {
        "operation": "csv_update_master",
        "site_id": str(site_id),
        "seller_id": str(seller),
        "items": sorted([c["sku_code"], c["approval_hash"]] for c in changes),
    }
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _json_safe(data: dict) -> dict:
    return {k: str(v) if isinstance(v, UUID) else v for k, v in data.items()}


def _process_rows(cur, actor: UUID | None, seller: UUID, parsed: list[ImportRow], digest: str,
                  *, dry_run: bool, update_master: bool,
                  expected_master_hash: str | None = None) -> dict:
    provision.require_area(cur)
    if not provision.shop(cur, seller):
        raise Denied(409, "invalid_scope")
    site_id = provision.selected()
    summary = _empty_summary(len(parsed), digest, dry_run, update_master)
    errors: list[dict] = []
    planned_master: dict[str, dict] = {}

    if not dry_run and update_master:
        # Pre-check the canonical aggregate approval plan before applying any write.
        for item in parsed:
            current = provision.sku_by_code(cur, item.sku_code)
            if not current:
                continue
            if (current["pack"], current["variant"], current["requires_expiry"]) != (
                item.pack, item.variant, item.requires_expiry
            ):
                continue
            new_names = provision.names_map(item.name_gu, item.name_hi)
            cur_meta = (current["label"], current["names"], current["brand"],
                        current["category"], list(current["aliases"]))
            new_meta = (item.name_en, new_names, item.brand, item.category, item.aliases)
            if cur_meta != new_meta and current["product_sku_count"] == 1:
                impact = provision.master_impact(cur, current)
                proposed = {"label": item.name_en, "names": new_names, "brand": item.brand,
                            "category": item.category, "aliases": item.aliases}
                approval = provision.master_approval_hash(
                    operation="csv_update_master", site_id=site_id, impact=impact,
                    proposed=proposed, scope_seller_id=seller,
                )
                planned_master[item.sku_code] = {
                    "row": item.row, "sku_code": item.sku_code,
                    "product_id": impact["product_id"], "sku_id": impact["sku_id"],
                    "approval_hash": approval,
                    "expected_master_hash": impact["snapshot"],
                    "proposed": proposed,
                    "affected_sellers": impact["affected_sellers"],
                    "affected_sites": impact["affected_sites"],
                }
        if planned_master:
            live_plan_hash = _master_plan_hash(list(planned_master.values()), site_id=site_id, seller=seller)
            supplied = expected_master_hash.strip().lower() if isinstance(expected_master_hash, str) else None
            if not supplied or supplied != live_plan_hash:
                summary["master_changes"] = list(planned_master.values())
                summary["master_plan_hash"] = live_plan_hash
                raise Denied(
                    409, "stale_master", expected=supplied, current_master_plan_hash=live_plan_hash,
                    master_changes=summary["master_changes"],
                    message="Run --dry-run, review affected shops/sites and proposed changes, and supply --expected-master-hash.",
                )

    for item in parsed:
        try:
            if dry_run:
                current = provision.sku_by_code(cur, item.sku_code)
                if not current:
                    summary["sku_created"] += 1
                    summary["offer_created"] += 1
                    if item.initial_verified_stock is not None:
                        summary["stock_initialized"] += 1
                    continue
                if (current["pack"], current["variant"], current["requires_expiry"]) != (
                    item.pack, item.variant, item.requires_expiry
                ):
                    raise Denied(409, "sku_conflict")
                cur_meta = (current["label"], current["names"], current["brand"],
                            current["category"], list(current["aliases"]))
                new_names = provision.names_map(item.name_gu, item.name_hi)
                new_meta = (item.name_en, new_names, item.brand, item.category, item.aliases)
                if cur_meta == new_meta:
                    summary["sku_unchanged"] += 1
                elif not update_master:
                    raise Denied(409, "master_conflict")
                elif current["product_sku_count"] > 1:
                    raise Denied(409, "shared_product_conflict")
                else:
                    impact = provision.master_impact(cur, current)
                    proposed = {"label": item.name_en, "names": new_names, "brand": item.brand,
                                "category": item.category, "aliases": item.aliases}
                    approval = provision.master_approval_hash(
                        operation="csv_update_master", site_id=site_id, impact=impact,
                        proposed=proposed, scope_seller_id=seller,
                    )
                    summary["sku_updated"] += 1
                    summary["master_changes"].append({
                        "row": item.row, "sku_code": item.sku_code,
                        "product_id": impact["product_id"], "sku_id": impact["sku_id"],
                        "approval_hash": approval,
                        "expected_master_hash": impact["snapshot"],
                        "before": {"label": current["label"], "names": current["names"], "brand": current["brand"],
                                   "category": current["category"], "aliases": list(current["aliases"])},
                        "after": proposed,
                        "affected_sellers": impact["affected_sellers"],
                        "affected_sites": impact["affected_sites"],
                    })

                existing_offer = provision.first(cur, """SELECT id,unit_paise,mrp_paise,eligible,listed
                    FROM offer WHERE sku_id=%s AND seller_id=%s""", (current["id"], seller))
                if not existing_offer:
                    summary["offer_created"] += 1
                    if item.initial_verified_stock is not None:
                        summary["stock_initialized"] += 1
                else:
                    same = (existing_offer["unit_paise"], existing_offer["mrp_paise"],
                            existing_offer["eligible"], existing_offer["listed"]) == (
                        item.unit_paise, item.mrp_paise, item.eligible, item.listed
                    )
                    summary["offer_unchanged" if same else "offer_updated"] += 1
                    if item.initial_verified_stock is not None:
                        has_stock = provision.first(
                            cur, "SELECT 1 FROM partner_verified_stock WHERE offer_id=%s", (existing_offer["id"],)
                        )
                        summary["stock_ignored_existing" if has_stock else "stock_initialized"] += 1
                continue

            row_hash = planned_master.get(item.sku_code, {}).get("approval_hash")
            sku_status, sku_row, sku_before = provision.upsert_sku_meta(
                cur, code=item.sku_code, name_en=item.name_en, name_gu=item.name_gu, name_hi=item.name_hi,
                brand=item.brand, category=item.category, aliases=item.aliases,
                pack=item.pack, variant=item.variant, requires_expiry=item.requires_expiry,
                update_master=update_master, expected_master_hash=row_hash,
                operation="csv_update_master", scope_seller_id=seller,
            )
            summary[f"sku_{sku_status}"] += 1
            if sku_status in ("created", "updated"):
                after_clean = {k: v for k, v in sku_row.items() if k != "audit_scope"}
                payload = {"after": _json_safe(after_clean)}
                if sku_before is not None:
                    payload["before"] = _json_safe(sku_before)
                if "audit_scope" in sku_row:
                    payload.update(sku_row["audit_scope"])
                    summary["master_changes"].append({
                        "row": item.row, "sku_code": item.sku_code,
                        "product_id": str(sku_row["product_id"]), "sku_id": str(sku_row["id"]),
                        "approval_hash": sku_row["audit_scope"]["approval_hash"],
                        "expected_master_hash": sku_row["audit_scope"]["previous_snapshot"],
                        "affected_sellers": sku_row["audit_scope"]["affected_sellers"],
                        "affected_sites": sku_row["audit_scope"]["affected_sites"],
                    })
                cur.execute("""INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
                    VALUES (%s,%s,'sku',%s,%s,%s)""",
                    (actor, site_id, "import_create" if sku_status == "created" else "import_update_master",
                     sku_row["id"], Jsonb(payload)))

            offer_status, offer_row, offer_before = provision.upsert_offer(
                cur, seller, sku_row["id"], item.unit_paise, item.mrp_paise, item.eligible, item.listed
            )
            summary[f"offer_{offer_status}"] += 1
            if offer_status in ("created", "updated"):
                payload = {"after": _json_safe(offer_row)}
                if offer_before is not None:
                    payload["before"] = _json_safe(offer_before)
                cur.execute("""INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
                    VALUES (%s,%s,'offer',%s,%s,%s)""",
                    (actor, site_id, "import_create" if offer_status == "created" else "import_update",
                     offer_row["id"], Jsonb(payload)))

            if item.initial_verified_stock is not None:
                stock_result = provision.init_stock(cur, actor, offer_row["id"], item.initial_verified_stock)
                summary["stock_initialized" if stock_result["created"] else "stock_ignored_existing"] += 1
        except Denied as exc:
            hints = {
                "sku_conflict": "pack, variant and requires_expiry cannot change on an existing sku_code; use a new sku_code",
                "master_conflict": "Shared product metadata differs; keep fields identical or rerun with --update-master",
                "shared_product_conflict": "Multiple SKUs share this product record; edit shared master intentionally instead",
                "stale_master": "Shared product metadata or approval plan changed; rerun --dry-run and pass --expected-master-hash",
                "invalid_scope_or_sku": "Seller must be an unshared partner shop linked to the selected site",
            }
            errors.append({"row": item.row, "sku_code": item.sku_code, "field": "sku_code",
                           "message": f"{exc.body['error']}: {hints.get(exc.body['error'], exc.body['error'])}"})

    summary["master_plan_hash"] = _master_plan_hash(summary["master_changes"], site_id=site_id, seller=seller)
    if errors:
        summary["errors"] = errors
        raise ImportRejected(errors, summary)

    if not dry_run:
        cur.execute("""INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
            VALUES (%s,%s,'import','csv_import',%s,%s)""",
            (actor, provision.selected(), seller, Jsonb({k: v for k, v in summary.items() if k != "errors"})))
    return summary


def dry_run_import(seller: UUID, file_path: Path, *, update_master: bool = False) -> dict:
    """Validate CSV and database invariants in a READ ONLY transaction (no writes, no MFA burn)."""
    require_console()
    raw = _read_bounded(file_path)
    parsed, errors, digest = parse_csv_bytes(raw)
    if errors:
        raise ImportRejected(errors, {**_empty_summary(len(parsed), digest, True, update_master), "errors": errors})
    with transaction.atomic(using="provision"), connections["provision"].cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        try:
            return _process_rows(cur, None, seller, parsed, digest, dry_run=True, update_master=update_master)
        finally:
            transaction.set_rollback(True, using="provision")


def apply_import(owner: str, password: str, code: str, seller: UUID, file_path: Path,
                 *, update_master: bool = False, expected_master_hash: str | None = None) -> dict:
    """Validate and apply an entire CSV atomically under ONE owner_action MFA transaction."""
    raw = _read_bounded(file_path)
    parsed, errors, digest = parse_csv_bytes(raw)
    if errors:
        raise ImportRejected(errors, {**_empty_summary(len(parsed), digest, False, update_master), "errors": errors})
    with owner_action(owner, password, code) as (cur, actor):
        # Re-read/revalidate against live DB state inside the single owner transaction.
        return _process_rows(cur, actor, seller, parsed, digest, dry_run=False,
                             update_master=update_master, expected_master_hash=expected_master_hash)


def main():
    import os
    from . import local_owner
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, type=UUID, help="Explicit target service site UUID")
    parser.add_argument("--seller", required=True, type=UUID, help="Target partner shop seller UUID")
    parser.add_argument("--file", required=True, type=Path, help="UTF-8 / UTF-8-BOM CSV file")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Validate only (no writes)")
    mode.add_argument("--apply", action="store_true", help="Apply atomically with owner MFA")
    parser.add_argument("--update-master", action="store_true",
                        help="Explicitly allow updating shared product names/brand/category/aliases")
    parser.add_argument("--expected-master-hash", default=None,
                        help="Reviewed master_plan_hash from --dry-run (required when updating shared metadata)")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise SystemExit("A private interactive terminal is required.")
    warnings.simplefilter("error", GetPassWarning)
    try:
        env_site = os.environ.get("ODE_LOCAL_SITE")
        if env_site and UUID(env_site) != args.site:
            raise ValueError("ODE_LOCAL_SITE does not match --site")
        os.environ["ODE_LOCAL_SITE"] = str(args.site)
        port = local_owner.local_port()
        local_owner.configure_console(port)
        if args.dry_run:
            result = dry_run_import(args.seller, args.file, update_master=args.update_master)
        else:
            owner, password, code = local_owner.credentials()
            result = apply_import(owner, password, code, args.seller, args.file,
                                  update_master=args.update_master,
                                  expected_master_hash=args.expected_master_hash)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except ImportRejected as exc:
        print(json.dumps(exc.summary or {"errors": exc.errors}, indent=2, ensure_ascii=False))
        raise SystemExit(2) from None
    except Denied as exc:
        if len(exc.body) > 1:
            print(json.dumps(exc.body, indent=2, ensure_ascii=False))
        else:
            print("Denied:", exc.body["error"])
        raise SystemExit(2) from None
    except (KeyError, ValueError, OSError, DatabaseError, GetPassWarning, EOFError):
        raise SystemExit("Import failed. Check dedicated cluster, selected site, file path and credentials.") from None
    finally:
        if settings.configured:
            connections.close_all()


if __name__ == "__main__":
    main()
