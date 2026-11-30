"""Court event 2.6, immutable facts, shared NBKI/OKB delivery pipeline."""

import base64
from datetime import datetime
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
from psycopg2.extras import Json

try:
    from .nbki_lifecycle import checksum, capture, encoded
    from .nbki_xml_builder import document_xml
    from .collection_rules import money
except ImportError:
    from nbki_lifecycle import checksum, capture, encoded
    from nbki_xml_builder import document_xml
    from collection_rules import money
import json

MSK = ZoneInfo("Europe/Moscow")


def add(parent, name, value=None):
    n = ET.SubElement(parent, name)
    if value is not None:
        n.text = str(value)
    return n


def court_event(p):
    d = p["court"]
    at = p["occurred_at"]
    event = ET.Element(
        "FL_Event_2_6", {"operationCode": "B", "orderNum": "1", "eventDateTime": at}
    )
    deal = add(event, "FL_17_DealUid")
    add(deal, "uid", p["uid"])
    add(deal, "num", p["contract_no"])
    add(deal, "openDate", p["open_date"])
    block = add(event, "FL_39_Court")
    exists = d.get("dispute_exists")
    if not isinstance(exists, bool):
        raise ValueError("Подтвердите признак судебного спора")
    add(block, "exist_" + str(int(exists)))
    if exists:
        has_act = d.get("has_act")
        if not isinstance(has_act, bool):
            raise ValueError("Подтвердите наличие судебного акта")
        add(block, "actExist_" + str(int(has_act)))
        if has_act:
            for k in ("act_date", "act_number", "resolution_code", "awarded_amount"):
                if d.get(k) in (None, ""):
                    raise ValueError("Заполните судебный показатель: " + k)
            if d["resolution_code"] not in ("1", "2", "3", "4", "99"):
                raise ValueError("Недопустимый код решения суда")
            if not isinstance(d.get("act_effective"), bool):
                raise ValueError("Подтвердите вступление акта в силу")
            if d["act_date"] > at[:10]:
                raise ValueError("Судебный акт не может быть позже события")
            add(block, "date", d["act_date"])
            add(block, "num", d["act_number"])
            add(block, "actResolution", d["resolution_code"])
            add(block, "actStartExist_" + str(int(d["act_effective"])))
            add(block, "sumTotal", format(money(d["awarded_amount"]), ".2f"))
            if d.get("additional_info"):
                add(block, "info", d["additional_info"])
            add(block, "currency", "RUB")
    if not d.get("lawsuit_code"):
        raise ValueError("Выберите код иска или требования")
    add(block, "lawsuitCode", d["lawsuit_code"])
    if not isinstance(d.get("right_limited"), bool):
        raise ValueError("Подтвердите признак ограничения права требования")
    add(block, "rightLimitExist_" + str(int(d["right_limited"])))
    return event


def build(cur, org, event_id, row, bureau="nbki"):
    try:
        from .nbki_event23_xml import _validate_xsd, generation_readiness
        from .nbki_delivery import check_delivery
    except ImportError:
        from nbki_event23_xml import _validate_xsd, generation_readiness
        from nbki_delivery import check_delivery
    if bureau == "okb":
        try:
            from .okb_delivery import check_delivery
        except ImportError:
            from okb_delivery import check_delivery
    p, digest = row
    if checksum(p) != digest.strip():
        raise ValueError("Нарушена контрольная сумма судебного события")
    cur.execute(
        "SELECT bki_enabled FROM loans WHERE id=%s AND org_id=%s", (p["loan_id"], org)
    )
    enabled = cur.fetchone()
    if not enabled or enabled[0] is not True:
        raise ValueError("Договор исключен из БКИ")
    now = datetime.now(MSK)
    name = f"{p['source']['source_id']}_{now.strftime('%Y%m%d_%H%M%S')}_{event_id}"
    raw, sha = document_xml(p["source"], [(p["subject"], [court_event(p)])], name, now)
    valid = _validate_xsd(raw)
    check_delivery(cur, org, event_id, raw)
    return {
        "file_name": name + ".xml",
        "content_base64": base64.b64encode(raw).decode(),
        "sha256": sha,
        "xsd_version": "5.1",
        **valid,
        "readiness": generation_readiness(valid),
        "event_id": event_id,
        "uid": p["uid"],
        "contract_no": p["contract_no"],
    }


def register(cur, c, r, body, staff):
    cur.execute(
        "SELECT event_id FROM collection_bki_links WHERE record_id=%s AND record_version=%s",
        (r["id"], r["version"]),
    )
    old = cur.fetchone()
    if old:
        return {"event_id": old[0], "existing": True}
    if not r["data"].get("document_id") or not r["data"].get("basis"):
        raise ValueError("Прикрепите документ-основание и укажите основание события")
    if body.get("confirmed") is not True:
        raise ValueError("Подтвердите соответствие сведений документу")
    if not body.get("known_on"):
        raise ValueError("Укажите дату получения информации")
    at = datetime.fromisoformat(str(body["occurred_at"]).replace("Z", "+00:00"))
    if not at.tzinfo or at > datetime.now(MSK):
        raise ValueError(
            "Нужна фактическая дата и время события с часовым поясом, не в будущем"
        )
    # Same lock used by payment/lifecycle operations; no dependency on bank import.
    cur.execute("SELECT id FROM loans WHERE id=%s FOR UPDATE", (c["loan_id"],))
    cur.execute(
        "SELECT event_payload,id,evidence_sha256 FROM nbki_crm_events WHERE source_type LIKE %s AND loan_id=%s ORDER BY id DESC",
        ("collection_court_v%", c["loan_id"]),
    )
    correction_id = None
    for previous in cur.fetchall():
        old_payload = previous[0]
        if (
            old_payload.get("record_id") == r["id"]
            and old_payload.get("occurred_at") == at.isoformat()
        ):
            if body.get("correct_unsent") is not True:
                raise ValueError(
                    "Событие на этот момент уже создано. Подтвердите исправление неотправленного события либо используйте процедуру корректировки БКИ"
                )
            try:
                from .nbki_delivery import check_delivery
                from .okb_delivery import check_delivery as check_okb
            except ImportError:
                from nbki_delivery import check_delivery
                from okb_delivery import check_delivery as check_okb
            check_delivery(cur, c["org_id"], previous[1])
            if c["org_id"] == 2:
                check_okb(cur, c["org_id"], previous[1])
            cur.execute(
                "SELECT 1 FROM nbki_file_events WHERE crm_event_id=%s LIMIT 1",
                (previous[1],),
            )
            if cur.fetchone():
                raise ValueError(
                    "Для ранее отправленного события нужна процедура корректировки, а не перезапись"
                )
            cur.execute(
                "SELECT 1 FROM okb_package_events WHERE event_id=%s LIMIT 1",
                (previous[1],),
            )
            if cur.fetchone():
                raise ValueError(
                    "Событие уже входило в пакет ОКБ; требуется корректировка"
                )
            correction_id = previous[1]
            prior_payload = previous[0]
            prior_digest = previous[2]
    s = capture(cur, c["loan_id"], at)
    if (s["subject"] or {}).get("member_type") in ("legal", "UL"):
        raise ValueError(
            "Для юридического лица требуется отдельный сериализатор ЮЛ_30; событие не создано"
        )
    if at.date().isoformat() < s["loan"]["start_date"]:
        raise ValueError("Событие предшествует договору")
    if not s["uid"]:
        raise ValueError("В CRM отсутствует подтвержденный УИД договора")
    p = {
        "collection_court": True,
        "event_name": "FL_Event_2_6",
        "loan_id": c["loan_id"],
        "uid": s["uid"],
        "contract_no": s["loan"]["contract_no"],
        "open_date": s["loan"]["start_date"],
        "occurred_at": at.isoformat(),
        "subject": s["subject"],
        "source": dict(s["organization"] or {}, **(s["settings"] or {})),
        "court": r["data"],
        "record_id": r["id"],
        "record_version": r["version"],
        "snapshot": s,
        "known_on": body.get("known_on"),
        "confirmed_by": staff["user_id"],
    }
    p = json.loads(encoded(p))
    # Validate before creating an outgoing event. No partial/invalid event is queued.
    try:
        from .nbki_event23_xml import _validate_xsd
    except ImportError:
        from nbki_event23_xml import _validate_xsd
    raw, _ = document_xml(
        p["source"],
        [(p["subject"], [court_event(p)])],
        "COURT_VALIDATION",
        datetime.now(MSK),
    )
    _validate_xsd(raw)
    if correction_id:
        cur.execute(
            "INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES(%s,%s,%s)",
            (correction_id, Json(prior_payload), prior_digest),
        )
        cur.execute(
            "UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s,subject_uid=%s WHERE id=%s",
            (Json(p), checksum(p), s["uid"], correction_id),
        )
        cur.execute(
            "UPDATE collection_bki_links SET record_version=%s WHERE event_id=%s",
            (r["version"], correction_id),
        )
        return {"event_id": correction_id, "corrected_unsent": True}
    cur.execute(
        """INSERT INTO nbki_crm_events(org_id,loan_id,source_type,source_id,event_kind,event_occurred_at,
        evidence_sha256,event_payload,event_name,subject_uid) VALUES(%s,%s,%s,%s,'court_change',%s,%s,%s,'FL_Event_2_6',%s) RETURNING id""",
        (
            c["org_id"],
            c["loan_id"],
            "collection_court_v" + str(r["version"]),
            r["id"],
            at,
            checksum(p),
            Json(p),
            s["uid"],
        ),
    )
    eid = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO collection_bki_links(record_id,record_version,event_id) VALUES(%s,%s,%s)",
        (r["id"], r["version"], eid),
    )
    return {"event_id": eid}
