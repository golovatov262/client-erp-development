"""Versioned DOCX/PDF legal drafts with frozen CRM evidence and reviewed calculations."""

from io import BytesIO
from datetime import date
from decimal import Decimal
from pathlib import Path
import hashlib
from xml.sax.saxutils import escape
from psycopg2.extras import Json

try:
    from .collection_rules import money, day
except ImportError:
    from collection_rules import money, day

TITLES = {
    "bankruptcy_claim": "Заявление об установлении и включении требований в реестр требований кредиторов",
    "demand": "Требование об исполнении обязательств по договору займа",
    "execution": "Заявление о возбуждении исполнительного производства",
    "repeat_execution": "Заявление о повторном предъявлении исполнительного документа",
    "settlement": "Проект мирового соглашения",
    "court_claim": "Исковое заявление о взыскании задолженности по договору займа",
    "court_order": "Заявление о выдаче судебного приказа",
}


def paragraphs(snapshot, case, bankruptcy, record, body):
    kind = body["template"]
    l = snapshot["loan"]
    m = snapshot["member"]
    org = snapshot["organization"]
    d = (record or {}).get("data") or {}
    b = (bankruptcy or {}).get("data") or {}
    if kind not in TITLES:
        raise ValueError("Неизвестный шаблон")
    for key in ("representative", "authority", "calculation_date", "calculation_basis"):
        if not body.get(key):
            raise ValueError("Заполните: " + key)
    if body.get("calculation_confirmed") is not True:
        raise ValueError("Юрист должен проверить расчет на выбранную дату")
    if day(body["calculation_date"]) > date.today():
        raise ValueError("Дата расчета не может быть в будущем")
    for key in ("principal", "interest", "penalty", "costs"):
        if body.get(key) in (None, ""):
            raise ValueError("Укажите сумму или явный ноль: " + key)
    amounts = {
        k: money(body.get(k)) for k in ("principal", "interest", "penalty", "costs")
    }
    total = sum(amounts.values(), Decimal(0))
    if not total:
        raise ValueError("Укажите состав требований")
    if not org.get("name") or not org.get("inn") or not m.get("name"):
        raise ValueError("В CRM не заполнены реквизиты сторон")
    addr = m.get("registration_address") or m.get("address") or ""
    if not addr:
        raise ValueError("У должника не заполнен адрес; дополните карточку пайщика")
    court = body.get("recipient") or d.get("court_name") or b.get("court_name")
    if not court:
        raise ValueError("Укажите суд / адресата")
    result = [
        court,
        f"Дело № {b.get('case_number','') if kind=='bankruptcy_claim' else d.get('case_number','')}",
        f"Кредитор: {org['name']}, ИНН {org['inn']}, ОГРН {org.get('ogrn','')}. Адрес: {org.get('legal_address','')}",
        f"Представитель: {body['representative']}. Полномочия: {body['authority']}",
        f"Должник: {m['name']}. Дата рождения: {m.get('birth_date','')}. ИНН: {m.get('inn','')}. Адрес: {addr}",
        TITLES[kind],
        f"Между {org['name']} и {m['name']} заключен договор займа № {l['contract_no']} от {l['start_date']} на сумму {l['amount']} руб.",
        f"По проверенному расчету на {body['calculation_date']} требования составляют {total:.2f} руб.: основной долг — {amounts['principal']:.2f}, проценты — {amounts['interest']:.2f}, неустойка — {amounts['penalty']:.2f}, расходы — {amounts['costs']:.2f} руб.",
        "Основание и период расчета: " + body["calculation_basis"],
    ]
    if kind == "bankruptcy_claim":
        if not b.get("case_number") or not b.get("procedure"):
            raise ValueError("Сначала заполните карточку банкротства")
        result += [
            f"В отношении должника рассматривается дело о банкротстве № {b['case_number']}. Процедура: {b['procedure']}. Дата судебного акта: {b.get('decision_date','')}.",
            f"Публикации: ЕФРСБ — {b.get('efrsb_date','')}, сообщение {b.get('efrsb_number','')}; официальное издание — {b.get('publication_date','')}, {b.get('publication_number','')}.",
            f"Финансовый управляющий: {b.get('manager_name','')}, адрес: {b.get('manager_address','')}.",
            "На основании Федерального закона № 127-ФЗ «О несостоятельности (банкротстве)» прошу установить требования кредитора и включить их в реестр требований кредиторов должника с учетом состава и очередности требований, указанных в расчете.",
        ]
        if body.get("secured"):
            cid = int(body.get("collateral_id") or 0)
            collateral = next(
                (x for x in snapshot["collateral"] if x["id"] == cid), None
            )
            if not collateral:
                raise ValueError("Выберите обеспечение договора")
            if not body.get("security_description"):
                raise ValueError(
                    "Укажите реквизиты залога, предмет и обеспеченную сумму"
                )
            result += [
                "Прошу признать требования обеспеченными залогом имущества должника: "
                + body["security_description"]
            ]
    elif kind in ("execution", "repeat_execution"):
        if not d.get("document_number") or not d.get("issued_on"):
            raise ValueError("Выберите запись исполнительного документа")
        result += [
            f"Исполнительный документ № {d['document_number']} от {d['issued_on']}.",
            "Прошу возбудить исполнительное производство по приложенному исполнительному документу в пределах неисполненных требований.",
        ]
        if kind == "repeat_execution":
            if not d.get("return_ground") or not d.get("sent_on"):
                raise ValueError(
                    "Заполните основание и дату направления постановления об окончании"
                )
            result += [
                f"Предыдущее производство: {d.get('proceeding_number','')}. Основание окончания: {d['return_ground']}, постановление направлено {d['sent_on']}.",
                "Основания повторного предъявления и расчет срока: "
                + d.get("deadline_basis", "ТРЕБУЕТСЯ ПРОВЕРКА ЮРИСТА"),
            ]
    elif kind == "settlement":
        if not d.get("terms"):
            raise ValueError("Заполните согласованные условия соглашения")
        result += [
            "Стороны согласовали следующие условия:",
            d["terms"],
            "Условия сохранения обеспечения: "
            + d.get("security_terms", "Подлежат согласованию"),
            "Последствия нарушения: " + d.get("breach_terms", "Подлежат согласованию"),
        ]
        if d.get("schedule_mode") == "original":
            result += ["Исполнение производится по первоначальному графику договора."]
        else:
            result += [
                f"Платеж {i+1}: {x['date']} — {money(x['amount']):.2f} руб."
                for i, x in enumerate(d.get("schedule") or [])
            ]
    elif kind == "demand":
        result += [
            "Предлагаем исполнить обязательства по договору. Срок и основание требования: "
            + body.get("request_terms", "указать после проверки договора")
        ]
    else:
        result += [
            "На основании приложенного договора, расчета и подтверждающих документов прошу "
            + (
                "выдать судебный приказ о взыскании"
                if kind == "court_order"
                else "взыскать"
            )
            + f" с должника указанную задолженность в размере {total:.2f} руб."
        ]
    result += [
        f"Реквизиты для перечисления: {org.get('bank_name','')}; БИК {org.get('bik','')}; р/с {org.get('rs','')}; к/с {org.get('ks','')}.",
        "Приложения: договор займа и приложения; доказательства выдачи; расчет требований; документы об оплатах; документы о полномочиях; доказательства направления участникам; документы по обеспечению (при наличии); документ об уплате госпошлины либо основание освобождения/ходатайство (если применимо).",
        "Дополнительные обстоятельства и приложения: "
        + body.get("additional_text", ""),
        f"Дата: {date.today().isoformat()}. Представитель: {body['representative']}. Подпись: __________________",
    ]
    result += [
        "Приложение. Расчет требований и сведения CRM",
        f"Дата расчета: {body['calculation_date']}. Основной долг: {amounts['principal']:.2f}; проценты: {amounts['interest']:.2f}; неустойка: {amounts['penalty']:.2f}; расходы: {amounts['costs']:.2f}; всего: {total:.2f} руб.",
        "Методика и период: " + body["calculation_basis"],
        "Проведенные платежи по договору до даты расчета:",
    ]
    for payment in snapshot.get("payments", []):
        if str(payment["payment_date"]) <= body["calculation_date"]:
            result.append(
                f"{payment['payment_date']}: {payment['amount']} руб.; основной долг {payment.get('principal_part',0)}, проценты {payment.get('interest_part',0)}, неустойка {payment.get('penalty_part',0)} руб."
            )
    return result


def render(lines, fmt):
    buffer = BytesIO()
    if fmt == "docx":
        from docx import Document
        from docx.shared import Pt

        doc = Document()
        doc.styles["Normal"].font.name = "Times New Roman"
        doc.styles["Normal"].font.size = Pt(12)
        for line in lines:
            doc.add_paragraph(line)
        doc.save(buffer)
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif fmt == "pdf":
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
        from reportlab.lib.styles import ParagraphStyle

        font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if not font.exists():
            raise ValueError("Не установлен шрифт для PDF; сформируйте DOCX")
        if "CollectionSans" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("CollectionSans", str(font)))
        style = ParagraphStyle(
            "body", fontName="CollectionSans", fontSize=10, leading=15
        )
        story = []
        for line in lines:
            story.extend(
                [Paragraph(escape(line).replace("\n", "<br/>"), style), Spacer(1, 8)]
            )
        SimpleDocTemplate(
            buffer, rightMargin=40, leftMargin=50, topMargin=40, bottomMargin=40
        ).build(story)
        mime = "application/pdf"
    else:
        raise ValueError("Выберите PDF или DOCX")
    return buffer.getvalue(), mime


def generate(cur, c, staff, body, snapshot):
    try:
        from .collections_api import one, record, clean, audit
    except ImportError:
        from collections_api import one, record, clean, audit
    bk = one(
        cur,
        "SELECT * FROM collection_bankruptcies WHERE member_id=%s",
        (c["member_id"],),
    )
    r = record(cur, c, body["record_id"]) if body.get("record_id") else None
    lines = paragraphs(snapshot, c, bk, r, body)
    fmt = body.get("format", "docx")
    raw, mime = render(lines, fmt)
    name = (
        body["template"]
        + "_"
        + snapshot["loan"]["contract_no"].replace("/", "_")
        + "_"
        + date.today().isoformat()
        + "."
        + fmt
    )
    evidence = clean(
        {
            "template": body["template"],
            "reviewed_input": body,
            "crm_snapshot": snapshot,
            "bankruptcy": bk,
            "record": r,
            "state": "generated_draft",
        }
    )
    cur.execute(
        """INSERT INTO collection_documents(case_id,record_id,name,mime,content,sha256,metadata,created_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (
            c["id"],
            body.get("record_id"),
            name,
            mime,
            raw,
            hashlib.sha256(raw).hexdigest(),
            Json(evidence),
            staff["user_id"],
        ),
    )
    audit(
        cur,
        staff,
        c["id"],
        "document_generated",
        None,
        {"id": cur.fetchone()[0], "name": name, "template": body["template"]},
    )
