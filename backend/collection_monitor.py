"""Idempotent workflow monitoring; no accounting changes or outgoing BKI debt events."""

from datetime import date

try:
    from .collections_api import portfolio, rows, one, audit, calendar_rows
    from .collection_rules import bankruptcy_deadline, agreement_progress
except ImportError:
    from collections_api import portfolio, rows, one, audit, calendar_rows
    from collection_rules import bankruptcy_deadline, agreement_progress

SYSTEM = {"role": "admin", "user_id": None}


def ensure_task(cur, cid, key, title, due, rid=None):
    old = one(
        cur,
        "SELECT * FROM collection_tasks WHERE case_id=%s AND rule_key=%s AND record_id IS NOT DISTINCT FROM %s",
        (cid, key, rid),
    )
    if old:
        if str(old["due_on"]) != str(due):
            cur.execute(
                "UPDATE collection_tasks SET due_on=%s,done=false,completed_at=NULL WHERE id=%s",
                (due, old["id"]),
            )
        return
    cur.execute(
        "INSERT INTO collection_tasks(case_id,record_id,rule_key,title,due_on) VALUES(%s,%s,%s,%s,%s)",
        (cid, rid, key, title, due),
    )


def run(cur):
    cur.execute("SELECT pg_advisory_xact_lock(1930193)")
    created = 0
    for r in portfolio(cur, SYSTEM):
        if not r["id"] and r["overdue_days"] > 0:
            owners = rows(
                cur,
                "SELECT a.user_id FROM collection_access a JOIN users u ON u.id=a.user_id WHERE a.org_id=%s AND u.role='lawyer' AND u.status='active'",
                (r["org_id"],),
            )
            owner = owners[0]["user_id"] if len(owners) == 1 else None
            cur.execute(
                """INSERT INTO collection_cases(loan_id,org_id,owner_id,next_action,next_date)
    VALUES(%s,%s,%s,'Проверить расчет и начать досудебную работу',CURRENT_DATE) ON CONFLICT(loan_id) DO NOTHING RETURNING id""",
                (r["loan_id"], r["org_id"], owner),
            )
            new = cur.fetchone()
            if new:
                created += 1
                audit(
                    cur, SYSTEM, new[0], "auto_create", None, {"loan_id": r["loan_id"]}
                )
    for c in rows(
        cur,
        "SELECT c.*,l.member_id FROM collection_cases c JOIN loans l ON l.id=c.loan_id WHERE c.stage<>'closed' ORDER BY c.id FOR UPDATE OF c",
    ):
        if c["next_date"]:
            ensure_task(
                cur,
                c["id"],
                "next_action",
                c["next_action"] or "Определить следующий шаг",
                c["next_date"],
            )
        bk = one(
            cur,
            "SELECT data FROM collection_bankruptcies WHERE member_id=%s",
            (c["member_id"],),
        )
        if bk and bk["data"].get("procedure") in ("restructuring", "realization"):
            claim = one(
                cur,
                "SELECT id FROM collection_records WHERE case_id=%s AND kind='claim' AND status IN ('filed','pending','included','partial')",
                (c["id"],),
            )
            if not claim:
                calc = bankruptcy_deadline(bk["data"], calendar_rows(cur))
                due = (
                    calc.get("confirmed_date")
                    if calc.get("confirmed")
                    else calc.get("date")
                )
                ensure_task(
                    cur,
                    c["id"],
                    "bankruptcy_claim",
                    "Проверить и предъявить требование кредитора",
                    due or date.today(),
                )
        payments = rows(
            cur, "SELECT id,amount FROM loan_payments WHERE loan_id=%s", (c["loan_id"],)
        )
        for r in rows(
            cur,
            "SELECT * FROM collection_records WHERE case_id=%s AND ((kind='promise' AND status='open') OR (kind='settlement' AND status IN ('approved','active')))",
            (c["id"],),
        ):
            d = r["data"]
            if (
                r["kind"] == "promise"
                and d.get("promised_on")
                and d["promised_on"] < date.today().isoformat()
            ):
                ensure_task(
                    cur,
                    c["id"],
                    "promise",
                    "Проверить исполнение обещания оплаты",
                    d["promised_on"],
                    r["id"],
                )
            if r["kind"] == "settlement" and d.get("schedule_mode") == "custom":
                progress = agreement_progress(d, payments)
                for item in progress["rows"]:
                    if (
                        item["remaining"] != "0"
                        and item["date"] <= date.today().isoformat()
                    ):
                        ensure_task(
                            cur,
                            c["id"],
                            "settlement_payment_" + item["date"],
                            "Проверить платеж по мировому соглашению",
                            item["date"],
                            r["id"],
                        )
    return {"created_cases": created}
