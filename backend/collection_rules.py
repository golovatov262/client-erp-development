"""Pure workflow rules. Estimates are not silently treated as confirmed legal deadlines."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import calendar

HOLIDAYS = {(1, d) for d in range(1, 9)} | {
    (2, 23),
    (3, 8),
    (5, 1),
    (5, 9),
    (6, 12),
    (11, 4),
}


def day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def money(value):
    try:
        n = Decimal(str(value or "0"))
        if not n.is_finite() or n < 0 or n > Decimal("9999999999999999.99"):
            raise ValueError()
        if n != n.quantize(Decimal(".01")):
            raise ValueError()
        return n
    except (InvalidOperation, ValueError):
        raise ValueError("Сумма должна быть неотрицательной, с точностью до копеек")


def working(d, overrides=None):
    return (overrides or {}).get(
        d.isoformat(), d.weekday() < 5 and (d.month, d.day) not in HOLIDAYS
    )


def effective_due(value, overrides=None):
    d = day(value)
    while not working(d, overrides):
        d += timedelta(days=1)
    return d


def months(value, count):
    d = day(value)
    index = d.year * 12 + d.month - 1 + count
    y, m = divmod(index, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def overdue(schedule, today=None, overrides=None):
    today = today or date.today()
    total = Decimal(0)
    oldest = None
    for row in schedule:
        if row["status"] in ("paid", "holiday", "holiday_pending"):
            continue
        remaining = max(
            Decimal(0), money(row["payment_amount"]) - money(row.get("paid_amount"))
        )
        due = effective_due(row["payment_date"], overrides)
        if remaining and due < today:
            total += remaining
            oldest = min(oldest, due) if oldest else due
    return {
        "overdue_amount": str(total),
        "overdue_days": (today - oldest).days if oldest else 0,
        "overdue_since": (oldest + timedelta(days=1)).isoformat() if oldest else None,
    }


def bankruptcy_deadline(data, overrides=None):
    if data.get("procedure") == "extrajudicial":
        return {
            "date": None,
            "basis": "Внесудебное банкротство: отдельная проверка перечня кредиторов и оснований обращения в суд",
            "confirmed": False,
        }
    dates = [data.get("efrsb_date"), data.get("publication_date")]
    if not all(dates):
        return {
            "date": None,
            "basis": "Нужны обе даты публичного извещения; дата решения не заменяет публикации",
            "confirmed": False,
        }
    start = max(map(day, dates))
    end = effective_due(months(start, 2), overrides)
    return {
        "date": end.isoformat(),
        "start": start.isoformat(),
        "basis": "2 месяца от более поздней публикации; ст. 213.8 / 213.24, п. 24–25 Пленума №45. Проверьте применимость и производственный календарь.",
        "confirmed": bool(
            data.get("deadline_confirmed") and data.get("deadline_basis")
        ),
        "confirmed_date": data.get("confirmed_deadline"),
    }


def execution_deadline(data, overrides=None):
    # All presentation episodes remain separate records. Special histories require review.
    result = {"earliest": None, "latest": None, "confirmed": False, "basis": ""}
    if data.get("return_ground") == "46.1.4" and data.get("ended_on"):
        result["earliest"] = months(
            data["ended_on"], 6 if data.get("document_type") in ("writ", "order") else 2
        ).isoformat()
    if data.get("sent_on") and data.get("return_ground", "").startswith("46.1."):
        result["latest"] = effective_due(
            months(data["sent_on"], 36), overrides
        ).isoformat()
        result["basis"] = (
            "Предварительный расчет по ст. 22: от направления постановления. Проверить вид документа и историю предъявлений."
        )
    elif data.get("document_type") in ("writ", "order"):
        start = (
            data.get("issued_on")
            if data["document_type"] == "order"
            else data.get("effective_on")
        )
        if start:
            result["latest"] = effective_due(months(start, 36), overrides).isoformat()
            result["basis"] = (
                "Предварительный общий срок по ст. 21; перерывы, отзыв, отсрочки и специальные основания проверяет юрист."
            )
    if data.get("return_ground") == "withdrawn":
        result["latest"] = None
        result["basis"] = (
            "Отзыв взыскателем: расчет по ч. 3.1 ст. 22 с учетом всей истории. Автоматическое прибавление трех лет запрещено."
        )
    if data.get("confirmed_deadline") and data.get("deadline_basis"):
        result["confirmed"] = True
        result["confirmed_date"] = data["confirmed_deadline"]
    return result


def agreement_progress(data, payments, today=None):
    """Monitoring allocation only, never creates or alters CRM payment accounting."""
    today = today or date.today()
    selected = set(map(int, data.get("payment_ids") or []))
    paid = sum(
        (money(p["amount"]) for p in payments if int(p["id"]) in selected), Decimal(0)
    )
    remaining = paid
    result = []
    overdue_amount = Decimal(0)
    for item in data.get("schedule") or []:
        amount = money(item["amount"])
        applied = min(amount, remaining)
        remaining -= applied
        unpaid = amount - applied
        if day(item["date"]) < today:
            overdue_amount += unpaid
        result.append(
            {
                "date": item["date"],
                "amount": str(amount),
                "applied": str(applied),
                "remaining": str(unpaid),
            }
        )
    return {
        "rows": result,
        "linked_paid": str(paid),
        "unallocated": str(remaining),
        "overdue_amount": str(overdue_amount),
    }
