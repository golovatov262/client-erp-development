"""Authenticated legal workspace. No implicit financial postings or external submissions."""

import base64
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from psycopg2.extras import Json

try:
    from .collection_rules import (
        money,
        day,
        overdue,
        bankruptcy_deadline,
        execution_deadline,
        agreement_progress,
    )
except ImportError:
    from collection_rules import (
        money,
        day,
        overdue,
        bankruptcy_deadline,
        execution_deadline,
        agreement_progress,
    )

STAGES = {
    "pretrial",
    "court",
    "execution_ready",
    "execution",
    "repeat",
    "settlement",
    "closed",
}
STATUSES = {
    "action": {"recorded"},
    "promise": {"open", "fulfilled", "broken", "cancelled"},
    "court": {
        "draft",
        "filed",
        "accepted",
        "hearing",
        "act",
        "effective",
        "appealed",
        "cancelled",
        "rejected",
    },
    "execution": {
        "draft",
        "submitted",
        "opened",
        "suspended",
        "returned",
        "completed",
        "terminated",
    },
    "claim": {"draft", "filed", "pending", "included", "partial", "rejected"},
    "settlement": {
        "draft",
        "negotiation",
        "signed",
        "submitted",
        "approved",
        "active",
        "fulfilled",
        "breached",
        "terminated",
        "rejected",
    },
    "writeoff": {"draft", "review", "approved", "rejected"},
    "expense": {"incurred", "claimed", "awarded", "reimbursed"},
}


def clean(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def rows(cur, sql, args=()):
    cur.execute(sql, args)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def one(cur, sql, args=()):
    result = rows(cur, sql, args)
    return result[0] if result else None


def audit(cur, staff, case_id, action, before=None, after=None):
    cur.execute(
        "INSERT INTO collection_audit(case_id,user_id,action,before_data,after_data) VALUES(%s,%s,%s,%s,%s)",
        (case_id, staff["user_id"], action, Json(clean(before)), Json(clean(after))),
    )


def allowed(cur, staff, org_id):
    if staff["role"] in ("admin", "manager"):
        return True
    cur.execute(
        "SELECT 1 FROM collection_access WHERE user_id=%s AND org_id=%s",
        (staff["user_id"], org_id),
    )
    return bool(cur.fetchone())


def case(cur, staff, case_id, lock=False):
    c = one(
        cur,
        "SELECT c.*,l.member_id FROM collection_cases c JOIN loans l ON l.id=c.loan_id WHERE c.id=%s"
        + (" FOR UPDATE OF c" if lock else ""),
        (int(case_id),),
    )
    if not c or not allowed(cur, staff, c["org_id"]):
        raise PermissionError("Дело недоступно")
    return c


def calendar_rows(cur):
    return {
        r["day"].isoformat(): r["is_working"]
        for r in rows(cur, "SELECT * FROM collection_work_calendar")
    }


def loan_snapshot(cur, lid):
    result = {}
    for key, sql in [
        ("loan", "SELECT row_to_json(l) AS data FROM loans l WHERE id=%s"),
        (
            "member",
            "SELECT row_to_json(m) AS data FROM members m JOIN loans l ON l.member_id=m.id WHERE l.id=%s",
        ),
        (
            "organization",
            "SELECT row_to_json(o) AS data FROM organizations o JOIN loans l ON l.org_id=o.id WHERE l.id=%s",
        ),
    ]:
        row = one(cur, sql, (lid,))
        result[key] = row["data"] if row else {}
    for key, table in [
        ("schedule", "loan_schedule"),
        ("payments", "loan_payments"),
        ("collateral", "loan_collateral"),
    ]:
        result[key] = [
            r["data"]
            for r in rows(
                cur,
                f"SELECT row_to_json(t) AS data FROM {table} t WHERE loan_id=%s ORDER BY id",
                (lid,),
            )
        ]
    member = result["member"]
    member["name"] = (
        member.get("company_name")
        or " ".join(
            str(member.get(k) or "") for k in ("last_name", "first_name", "middle_name")
        ).strip()
    )
    result["captured_at"] = datetime.now().astimezone().isoformat()
    return result


def record(cur, c, rid):
    r = one(
        cur,
        "SELECT * FROM collection_records WHERE id=%s AND case_id=%s",
        (int(rid), c["id"]),
    )
    if not r:
        raise ValueError("Запись не найдена в этом деле")
    return r


def require(data, *keys):
    missing = [k for k in keys if data.get(k) in (None, "", False)]
    if missing:
        raise ValueError("Заполните обязательные поля: " + ", ".join(missing))


def validate_dates(data):
    for key, value in data.items():
        if value and (
            key.endswith("_on")
            or key.endswith("_date")
            or key in ("confirmed_deadline", "start_date", "end_date")
        ):
            day(value)


def validate_record(cur, c, kind, status, data, staff):
    if kind not in STATUSES or status not in STATUSES[kind]:
        raise ValueError("Недопустимый вид записи или статус")
    validate_dates(data)
    if kind == "promise":
        require(data, "promised_on")
        money(data.get("promised_amount"))
        if money(data.get("promised_amount")) <= 0:
            raise ValueError("Укажите сумму обещания")
    if kind == "court" and status not in ("draft",):
        require(data, "court_name", "case_number", "basis")
        if status in ("act", "effective"):
            require(data, "act_date", "act_number", "resolution_text", "document_id")
        if status == "effective":
            require(data, "effective_on")
    if kind == "execution" and status != "draft":
        require(data, "document_type", "document_number", "issued_on", "basis")
        if status == "opened":
            require(data, "proceeding_number", "opened_on", "department", "document_id")
        if status == "returned":
            require(data, "ended_on", "sent_on", "return_ground", "document_id")
        if data.get("confirmed_deadline"):
            require(data, "deadline_basis")
    if kind == "claim" and status != "draft":
        require(data, "filed_on", "basis", "document_id")
    if kind == "settlement" and status in (
        "approved",
        "active",
        "fulfilled",
        "breached",
        "terminated",
    ):
        require(
            data,
            "agreement_type",
            "approved_on",
            "effective_on",
            "document_id",
            "basis",
            "terms",
            "schedule_mode",
        )
        if data["agreement_type"] == "separate_mortgage":
            require(data, "sole_housing_confirmed", "mortgage_confirmed")
        if data["schedule_mode"] == "custom":
            schedule = data.get("schedule")
            if not isinstance(schedule, list) or not schedule:
                raise ValueError("Добавьте график соглашения")
            last = None
            for item in schedule:
                d = day(item["date"])
                amount = money(item["amount"])
                if amount <= 0 or (last and d <= last):
                    raise ValueError(
                        "Даты графика должны возрастать, суммы должны быть положительными"
                    )
                last = d
            require(data, "accounting_basis")
    if kind == "writeoff" and status == "approved":
        if staff["role"] != "admin":
            raise PermissionError("Решение о списании подтверждает администратор")
        require(data, "basis", "document_id", "scope", "accounting_reference")
        # This records approval only; accounting must have its own independently verified operation.
        require(data, "accounting_verified")
    if data.get("document_id"):
        doc = one(
            cur,
            "SELECT id FROM collection_documents WHERE id=%s AND case_id=%s",
            (int(data["document_id"]), c["id"]),
        )
        if not doc:
            raise ValueError("Документ-основание должен принадлежать этому делу")
    if data.get("collateral_id"):
        found = one(
            cur,
            "SELECT id FROM loan_collateral WHERE id=%s AND loan_id=%s",
            (int(data["collateral_id"]), c["loan_id"]),
        )
        if not found:
            raise ValueError("Обеспечение не принадлежит договору")


def task(cur, c, rid, key, title, due, staff):
    if not due:
        return
    if rid is None and key:
        cur.execute(
            "SELECT id FROM collection_tasks WHERE case_id=%s AND record_id IS NULL AND rule_key=%s FOR UPDATE",
            (c["id"], key),
        )
        previous = cur.fetchone()
        if previous:
            cur.execute(
                "UPDATE collection_tasks SET title=%s,due_on=%s,done=false,completed_at=NULL WHERE id=%s",
                (title, day(due), previous[0]),
            )
            return
    cur.execute(
        """INSERT INTO collection_tasks(case_id,record_id,rule_key,title,due_on,created_by)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(record_id,rule_key) DO UPDATE
        SET title=EXCLUDED.title,due_on=EXCLUDED.due_on,done=false,completed_at=NULL""",
        (c["id"], rid, key, title, day(due), staff["user_id"]),
    )


def record_tasks(cur, c, r, staff):
    d = r["data"]
    rid = r["id"]
    status = r["status"]
    kind = r["kind"]
    cur.execute(
        "UPDATE collection_tasks SET done=true,completed_at=now() WHERE record_id=%s AND rule_key IS NOT NULL AND NOT done",
        (rid,),
    )
    if kind == "promise" and status == "open":
        task(
            cur, c, rid, "promise", "Проверить обещание оплаты", d["promised_on"], staff
        )
    if kind == "court":
        if status != "draft":
            task(
                cur,
                c,
                rid,
                "bki_review",
                "Проверить судебное событие и срок передачи в БКИ",
                date.today(),
                staff,
            )
        if d.get("hearing_on"):
            task(
                cur,
                c,
                rid,
                "hearing",
                "Судебное заседание: " + r["title"],
                d["hearing_on"],
                staff,
            )
        if status == "filed":
            task(
                cur,
                c,
                rid,
                "acceptance",
                "Проверить принятие заявления судом",
                r.get("due_on") or date.today(),
                staff,
            )
    if kind == "execution" and status == "returned":
        calc = execution_deadline(d, calendar_rows(cur))
        task(
            cur,
            c,
            rid,
            "review",
            "Проверить основание окончания и расчет сроков",
            date.today(),
            staff,
        )
        if calc.get("earliest"):
            task(
                cur,
                c,
                rid,
                "repeat",
                "Проверить возможность повторного предъявления",
                calc["earliest"],
                staff,
            )
    if d.get("confirmed_deadline"):
        task(
            cur,
            c,
            rid,
            "deadline",
            "Юридический срок: " + r["title"],
            d["confirmed_deadline"],
            staff,
        )
    if r.get("due_on") and status not in (
        "fulfilled",
        "completed",
        "terminated",
        "rejected",
        "cancelled",
    ):
        task(cur, c, rid, "followup", "Контроль: " + r["title"], r["due_on"], staff)
    if kind == "settlement" and status in ("approved", "active", "breached"):
        task(
            cur,
            c,
            rid,
            "settlement",
            "Сверить исполнение соглашения и учетные условия",
            r.get("due_on") or date.today(),
            staff,
        )


def portfolio(cur, staff, target_loan=None):
    restrict = (
        ""
        if staff["role"] in ("admin", "manager")
        else " AND l.org_id IN (SELECT org_id FROM collection_access WHERE user_id=%s)"
    )
    result = rows(
        cur,
        """SELECT c.*, l.id AS loan_id,l.org_id,l.contract_no,l.balance,l.status AS loan_status,
        l.member_id,COALESCE(NULLIF(m.company_name,''),concat_ws(' ',m.last_name,m.first_name,m.middle_name)) AS member_name,o.name AS org_name,u.name AS owner_name,
        b.data AS bankruptcy_data
        FROM loans l JOIN members m ON m.id=l.member_id JOIN organizations o ON o.id=l.org_id
        LEFT JOIN collection_cases c ON c.loan_id=l.id LEFT JOIN users u ON u.id=c.owner_id
        LEFT JOIN collection_bankruptcies b ON b.member_id=l.member_id
        WHERE (c.id IS NOT NULL OR l.status IN ('active','overdue') OR l.id=%s)"""
        + restrict
        + " ORDER BY c.updated_at DESC NULLS LAST,l.id",
        (
            (int(target_loan or 0),)
            if not restrict
            else (int(target_loan or 0), staff["user_id"])
        ),
    )
    if not result:
        return []
    schedules = rows(
        cur,
        "SELECT loan_id,payment_date,payment_amount,paid_amount,status FROM loan_schedule WHERE loan_id=ANY(%s)",
        ([r["loan_id"] for r in result],),
    )
    grouped = {}
    for s in schedules:
        grouped.setdefault(s["loan_id"], []).append(s)
    overrides = calendar_rows(cur)
    for r in result:
        r.update(overdue(grouped.get(r["loan_id"], []), overrides=overrides))
    return [
        r
        for r in result
        if r.get("id") or r["overdue_days"] > 0 or r["loan_id"] == int(target_loan or 0)
    ]


def detail(cur, staff, c):
    snapshot = loan_snapshot(cur, c["loan_id"])
    result = dict(c, **snapshot)
    result["overdue"] = overdue(snapshot["schedule"], overrides=calendar_rows(cur))
    result["records"] = rows(
        cur,
        "SELECT * FROM collection_records WHERE case_id=%s ORDER BY occurred_on DESC,id DESC",
        (c["id"],),
    )
    for r in result["records"]:
        if r["kind"] == "execution":
            r["deadline"] = execution_deadline(r["data"], calendar_rows(cur))
        if r["kind"] == "settlement" and r["data"].get("schedule_mode") == "custom":
            r["progress"] = agreement_progress(r["data"], snapshot["payments"])
        if r["kind"] == "promise":
            ids = r["data"].get("payment_ids") or []
            linked = [p for p in snapshot["payments"] if p["id"] in ids]
            r["matched_amount"] = str(
                sum((money(p["amount"]) for p in linked), Decimal(0))
            )
            r["overdue"] = (
                r["status"] == "open" and day(r["data"]["promised_on"]) < date.today()
            )
    result["tasks"] = rows(
        cur,
        "SELECT * FROM collection_tasks WHERE case_id=%s ORDER BY done,due_on,id",
        (c["id"],),
    )
    result["documents"] = rows(
        cur,
        "SELECT id,record_id,name,mime,sha256,metadata,created_at FROM collection_documents WHERE case_id=%s ORDER BY id DESC",
        (c["id"],),
    )
    result["bankruptcy"] = one(
        cur,
        "SELECT * FROM collection_bankruptcies WHERE member_id=%s",
        (c["member_id"],),
    )
    if result["bankruptcy"]:
        result["bankruptcy"]["deadline"] = bankruptcy_deadline(
            result["bankruptcy"]["data"], calendar_rows(cur)
        )
    result["audit"] = rows(
        cur,
        "SELECT a.*,u.name AS user_name FROM collection_audit a LEFT JOIN users u ON u.id=a.user_id WHERE a.case_id=%s ORDER BY a.id DESC LIMIT 150",
        (c["id"],),
    )
    result["bki"] = rows(
        cur,
        """SELECT k.*,e.event_name,e.event_occurred_at,e.status FROM collection_bki_links k
        JOIN collection_records r ON r.id=k.record_id JOIN nbki_crm_events e ON e.id=k.event_id
        WHERE r.case_id=%s ORDER BY k.id DESC""",
        (c["id"],),
    )
    try:
        from .nbki_delivery import delivery_state
        from .okb_delivery import delivery_state as okb_state
    except ImportError:
        from nbki_delivery import delivery_state
        from okb_delivery import delivery_state as okb_state
    for e in result["bki"]:
        e["nbki"] = delivery_state(cur, c["org_id"], e["event_id"])
        if c["org_id"] == 2:
            e["okb"] = okb_state(cur, c["org_id"], e["event_id"])
    return result


def handle(method, params, body, staff, cur, conn):
    if not staff or staff["role"] not in ("admin", "manager", "lawyer"):
        raise PermissionError("Требуется доступ сотрудника")
    action = params.get("action") if method == "GET" else body.get("action")
    if method not in ("GET", "POST"):
        raise ValueError("Метод не поддерживается")
    if method == "POST" and staff["role"] == "manager":
        raise PermissionError("Изменять дела может юрист или администратор")
    if action == "list" and method == "GET":
        portfolio_rows = portfolio(cur, staff, params.get("loan_id"))
        ids = [r["id"] for r in portfolio_rows if r.get("id")]
        tasks = (
            rows(
                cur,
                """SELECT t.*,l.contract_no,COALESCE(NULLIF(m.company_name,''),concat_ws(' ',m.last_name,m.first_name,m.middle_name)) AS member_name FROM collection_tasks t
            JOIN collection_cases c ON c.id=t.case_id JOIN loans l ON l.id=c.loan_id JOIN members m ON m.id=l.member_id
            WHERE t.case_id=ANY(%s) AND NOT t.done ORDER BY t.due_on,t.id""",
                (ids,),
            )
            if ids
            else []
        )
        orgs = rows(cur, "SELECT id,name FROM organizations ORDER BY name")
        orgs = [o for o in orgs if allowed(cur, staff, o["id"])]
        users = rows(
            cur,
            "SELECT id,name,role FROM users WHERE role IN ('lawyer','admin') AND status='active' ORDER BY name",
        )
        return clean(
            {
                "cases": portfolio_rows,
                "tasks": tasks,
                "organizations": orgs,
                "users": users,
                "can_edit": staff["role"] != "manager",
                "access": (
                    rows(cur, "SELECT * FROM collection_access")
                    if staff["role"] == "admin"
                    else []
                ),
            }
        )
    if action == "access" and method == "POST":
        if staff["role"] != "admin":
            raise PermissionError("Только администратор")
        uid = int(body["user_id"])
        orgs = list(set(map(int, body.get("org_ids", []))))
        user = one(cur, "SELECT id FROM users WHERE id=%s AND role='lawyer'", (uid,))
        if not user:
            raise ValueError("Выберите пользователя с ролью юриста")
        before = rows(
            cur, "SELECT org_id FROM collection_access WHERE user_id=%s", (uid,)
        )
        cur.execute("DELETE FROM collection_access WHERE user_id=%s", (uid,))
        for org in orgs:
            cur.execute("INSERT INTO collection_access VALUES(%s,%s)", (uid, org))
        audit(cur, staff, None, "access", before, {"user_id": uid, "org_ids": orgs})
        conn.commit()
        return {"success": True}
    if action == "create" and method == "POST":
        loan = one(
            cur,
            "SELECT id,org_id FROM loans WHERE id=%s FOR UPDATE",
            (int(body["loan_id"]),),
        )
        if not loan or not allowed(cur, staff, loan["org_id"]):
            raise PermissionError("Договор недоступен")
        cur.execute(
            """INSERT INTO collection_cases(loan_id,org_id,owner_id,next_action,next_date)
            VALUES(%s,%s,%s,%s,CURRENT_DATE) ON CONFLICT(loan_id) DO NOTHING RETURNING id""",
            (
                loan["id"],
                loan["org_id"],
                staff["user_id"],
                "Проверить расчет и выбрать следующий шаг",
            ),
        )
        created = cur.fetchone()
        c = one(cur, "SELECT * FROM collection_cases WHERE loan_id=%s", (loan["id"],))
        if created:
            audit(cur, staff, c["id"], "create", None, c)
            task(cur, c, None, "next_action", c["next_action"], c["next_date"], staff)
        conn.commit()
        return clean(c)
    c = case(cur, staff, body.get("case_id") or params.get("case_id"), method == "POST")
    if action == "detail" and method == "GET":
        return clean(detail(cur, staff, c))
    if action == "calculation" and method == "GET":
        try:
            from .nbki_lifecycle import capture, facts_from_snapshot, debt_evidence, MSK
        except ImportError:
            from nbki_lifecycle import capture, facts_from_snapshot, debt_evidence, MSK
        at = datetime.now(MSK)
        snapshot = capture(cur, c["loan_id"], at)
        facts, principal = facts_from_snapshot(snapshot)
        evidence = debt_evidence(cur, snapshot, principal)
        interest = Decimal(evidence["debt"]["overdue_interest"]) + Decimal(
            evidence["interest"]["remaining_interest_candidate"]
        )
        return clean(
            {
                "principal": str(principal),
                "interest": str(interest),
                "penalty": str(evidence["debt"]["penalty_candidate"]["remaining"]),
                "costs": "0",
                "calculation_date": at.date().isoformat(),
                "calculation_basis": "Текущий проверенный срез CRM на "
                + at.isoformat()
                + ". Применимость к судебному требованию проверяет юрист.",
            }
        )
    if action == "download" and method == "GET":
        doc = one(
            cur,
            "SELECT * FROM collection_documents WHERE id=%s AND case_id=%s",
            (int(params["document_id"]), c["id"]),
        )
        if not doc:
            raise ValueError("Документ не найден")
        return {
            "name": doc["name"],
            "mime": doc["mime"],
            "content_base64": base64.b64encode(bytes(doc["content"])).decode(),
        }
    if method != "POST":
        raise ValueError("Неизвестное действие")
    if action == "update":
        if int(body["version"]) != c["version"]:
            raise ValueError("Дело уже изменено. Обновите страницу")
        stage = body.get("stage", c["stage"])
        priority = body.get("priority", c["priority"])
        if stage not in STAGES or priority not in ("normal", "high", "urgent"):
            raise ValueError("Недопустимый статус")
        if stage == "closed":
            require(body, "close_basis")
        else:
            require(body, "next_action", "next_date")
        owner = body.get("owner_id") or None
        if owner:
            valid = one(
                cur,
                "SELECT id,role FROM users WHERE id=%s AND role IN ('admin','lawyer') AND status='active'",
                (int(owner),),
            )
            if not valid or (
                valid["role"] == "lawyer"
                and not allowed(
                    cur, {"role": "lawyer", "user_id": int(owner)}, c["org_id"]
                )
            ):
                raise ValueError("Ответственный не имеет доступа к организации")
        cur.execute(
            """UPDATE collection_cases SET stage=%s,priority=%s,owner_id=%s,next_action=%s,next_date=%s,
            close_basis=%s,version=version+1,updated_at=now() WHERE id=%s""",
            (
                stage,
                priority,
                owner,
                body.get("next_action", ""),
                body.get("next_date") or None,
                body.get("close_basis"),
                c["id"],
            ),
        )
        if stage != "closed":
            task(
                cur,
                c,
                None,
                "next_action",
                body["next_action"],
                body["next_date"],
                staff,
            )
        audit(cur, staff, c["id"], "case_update", c, body)
    elif action == "task":
        if body.get("id"):
            before = one(
                cur,
                "SELECT * FROM collection_tasks WHERE id=%s AND case_id=%s",
                (int(body["id"]), c["id"]),
            )
            if not before:
                raise ValueError("Задача не найдена")
            cur.execute(
                "UPDATE collection_tasks SET done=%s,completed_at=CASE WHEN %s THEN now() ELSE NULL END WHERE id=%s",
                (bool(body["done"]), bool(body["done"]), before["id"]),
            )
            audit(cur, staff, c["id"], "task_update", before, body)
        else:
            require(body, "title", "due_on")
            cur.execute(
                "INSERT INTO collection_tasks(case_id,title,due_on,created_by) VALUES(%s,%s,%s,%s)",
                (
                    c["id"],
                    str(body["title"])[:500],
                    day(body["due_on"]),
                    staff["user_id"],
                ),
            )
            audit(cur, staff, c["id"], "task_create", None, body)
    elif action == "record":
        data = body.get("data") or {}
        kind = body["kind"]
        status = body["status"]
        if not isinstance(data, dict):
            raise ValueError("Некорректные данные")
        if len(json.dumps(data)) > 100000:
            raise ValueError("Запись слишком велика")
        require(body, "title", "occurred_on")
        before = record(cur, c, body["id"]) if body.get("id") else None
        if before and (
            before["kind"] != kind or int(body.get("version", 0)) != before["version"]
        ):
            raise ValueError("Запись уже изменена. Обновите страницу")
        validate_record(cur, c, kind, status, data, staff)
        if kind in ("promise", "settlement"):
            ids = list(set(map(int, data.get("payment_ids") or [])))
            ps = (
                rows(
                    cur,
                    "SELECT id,amount FROM loan_payments WHERE id=ANY(%s) AND loan_id=%s",
                    (ids, c["loan_id"]),
                )
                if ids
                else []
            )
            if len(ps) != len(ids):
                raise ValueError("Платежи должны принадлежать этому договору")
            if (
                kind == "promise"
                and status == "fulfilled"
                and sum((money(p["amount"]) for p in ps), Decimal(0))
                < money(data["promised_amount"])
            ):
                raise ValueError(
                    "Для выполнения обещания свяжите проведенные платежи на нужную сумму"
                )
        amount = money(body["amount"]) if body.get("amount") not in (None, "") else None
        values = (
            body["title"][:500],
            status,
            Json(clean(data)),
            day(body["occurred_on"]),
            body.get("due_on") or None,
            amount,
        )
        if before:
            cur.execute(
                """UPDATE collection_records SET title=%s,status=%s,data=%s,occurred_on=%s,due_on=%s,amount=%s,
                version=version+1,updated_at=now() WHERE id=%s RETURNING id""",
                values + (before["id"],),
            )
        else:
            cur.execute(
                """INSERT INTO collection_records(title,status,data,occurred_on,due_on,amount,case_id,kind,created_by)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                values + (c["id"], kind, staff["user_id"]),
            )
        rid = cur.fetchone()[0]
        saved = record(cur, c, rid)
        record_tasks(cur, c, saved, staff)
        audit(cur, staff, c["id"], "record_" + kind, before, saved)
    elif action == "bankruptcy":
        d = body.get("data") or {}
        validate_dates(d)
        if d.get("procedure") not in (
            "monitoring",
            "restructuring",
            "realization",
            "completed",
            "terminated",
            "extrajudicial",
        ):
            raise ValueError("Выберите процедуру")
        require(d, "case_number", "basis")
        if d["procedure"] == "realization":
            require(d, "decision_date", "court_name")
        if d.get("deadline_confirmed"):
            require(d, "confirmed_deadline", "deadline_basis")
        before = one(
            cur,
            "SELECT * FROM collection_bankruptcies WHERE member_id=%s FOR UPDATE",
            (c["member_id"],),
        )
        if before and before["version"] != int(body.get("version", 0)):
            raise ValueError("Банкротство уже изменено. Обновите страницу")
        cur.execute(
            """INSERT INTO collection_bankruptcies(member_id,data) VALUES(%s,%s)
            ON CONFLICT(member_id) DO UPDATE SET data=EXCLUDED.data,version=collection_bankruptcies.version+1,updated_at=now()""",
            (c["member_id"], Json(clean(d))),
        )
        # Shared factual dossier, tasks remain organization-specific. No auto-closure or write-off.
        calc = bankruptcy_deadline(d, calendar_rows(cur))
        deadline = (
            d.get("confirmed_deadline") if calc["confirmed"] else calc.get("date")
        )
        task(
            cur,
            c,
            None,
            "bankruptcy_claim",
            "Проверить и предъявить требование кредитора"
            + (" (предварительный срок)" if not calc["confirmed"] else ""),
            deadline or date.today(),
            staff,
        )
        audit(cur, staff, c["id"], "bankruptcy", before, d)
    elif action == "upload":
        require(body, "name", "content_base64")
        name = str(body["name"]).replace("/", "_").replace("\\", "_")[:240]
        ext = name.rsplit(".", 1)[-1].lower()
        types = {
            "pdf": "application/pdf",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "txt": "text/plain",
        }
        if ext not in types:
            raise ValueError("Допустимы PDF, DOCX, PNG, JPG, TXT")
        raw = base64.b64decode(body["content_base64"], validate=True)
        if not raw or len(raw) > 10485760:
            raise ValueError("Размер документа: от 1 байта до 10 МБ")
        rid = body.get("record_id")
        if rid:
            record(cur, c, rid)
        metadata = {
            k: str(body.get(k) or "")[:1000]
            for k in (
                "document_type",
                "document_date",
                "received_on",
                "original_location",
            )
        }
        cur.execute(
            """INSERT INTO collection_documents(case_id,record_id,name,mime,content,sha256,metadata,created_by)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                c["id"],
                rid,
                name,
                types[ext],
                raw,
                hashlib.sha256(raw).hexdigest(),
                Json(metadata),
                staff["user_id"],
            ),
        )
        audit(
            cur,
            staff,
            c["id"],
            "document_upload",
            None,
            {"id": cur.fetchone()[0], "name": name, "metadata": metadata},
        )
    elif action == "generate":
        try:
            from .collection_documents import generate
        except ImportError:
            from collection_documents import generate
        generate(cur, c, staff, body, loan_snapshot(cur, c["loan_id"]))
    elif action == "court_bki":
        r = record(cur, c, body["record_id"])
        if r["kind"] != "court":
            raise ValueError("Выберите судебную запись")
        try:
            from .collection_bki import register
        except ImportError:
            from collection_bki import register
        result = register(cur, c, r, body, staff)
        audit(cur, staff, c["id"], "court_bki", None, result)
    else:
        raise ValueError("Неизвестное действие")
    conn.commit()
    return {"success": True, "case_id": c["id"]}
