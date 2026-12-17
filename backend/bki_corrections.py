"""Explicit versioned 3.2 corrections; old accounting/events/receipts remain intact."""
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
import base64,copy
import xml.etree.ElementTree as ET

# Both queues suppress obsolete source versions, while the correction itself
# keeps independent per-bureau delivery states. No accepted flag is fabricated.
SUPERSEDED = """EXISTS (SELECT 1 FROM nbki_crm_events correction
    WHERE correction.org_id=e.org_id AND correction.loan_id=e.loan_id
      AND correction.event_kind='correction' AND correction.status!='excluded'
      AND correction.event_payload->'correction_32'->'target_ids' @> jsonb_build_array(e.id))"""


def correction_node(payload,bureau):
    if __package__:
        from .nbki_lifecycle import obligation_event,facts_from_snapshot
        from .nbki_debt_changes import evidence_state
    else:
        from nbki_lifecycle import obligation_event,facts_from_snapshot
        from nbki_debt_changes import evidence_state
    info=payload['correction_32'];entries=info['entries']
    if not entries or len({e['event_id'] for e in entries})!=len(entries):
        raise ValueError('Неполная или повторяющаяся история корректировки')
    if set(info['target_ids'])!={e['event_id'] for e in entries}:
        raise ValueError('Список исправляемых событий не совпадает с историей')
    at=datetime.fromisoformat(payload['facts']['event_occurred_at'])
    start=datetime.fromisoformat(info['start_at'])
    node=ET.Element('FL_Event_3_2',orderNum='1',operationCode='C.1',changeReason='1',
                    eventDateTime=at.isoformat(timespec='seconds'),startDateTime=start.isoformat(timespec='seconds'))
    previous=None
    for order,entry in enumerate(entries,1):
        frozen=entry['payload'];facts,principal=facts_from_snapshot(frozen['snapshot'])
        when=datetime.fromisoformat(facts['event_occurred_at'])
        if facts!=frozen['facts'] or facts['uid']!=payload['facts']['uid'] or facts['loan_id']!=info['loan_id']:
            raise ValueError('Исторический снимок не соответствует корректируемому договору')
        if when<start or when>at or (previous and when<previous):
            raise ValueError('Нарушена хронология корректировки')
        state=evidence_state(frozen['debt_evidence'])
        from decimal import Decimal
        if Decimal(state['term_principal'])+Decimal(state['overdue_principal'])!=principal:
            raise ValueError('Основной долг корректировки не совпадает с журналом')
        child=obligation_event(frozen,bureau=bureau);child.set('orderNum',str(order))
        if order==1:node.append(copy.deepcopy(child.find('FL_17_DealUid')))
        node.append(child);previous=when
    return node


def build(cur,org,event_id,row,*,bureau='nbki'):
    if __package__:
        from .nbki_lifecycle import checksum
        from .nbki_xml_builder import document_xml
        from .nbki_event23_xml import _validate_xsd,generation_readiness
    else:
        from nbki_lifecycle import checksum
        from nbki_xml_builder import document_xml
        from nbki_event23_xml import _validate_xsd,generation_readiness
    payload,sha=row
    if checksum(payload)!=sha.strip():raise ValueError('Контрольная сумма корректировки не совпала')
    cur.execute('SELECT bki_enabled FROM loans WHERE id=%s AND org_id=%s',(payload['correction_32']['loan_id'],org))
    participation=cur.fetchone()
    if not participation or participation[0] is not True:raise ValueError('Договор отключён от выгрузки БКИ')
    event=correction_node(payload,bureau)
    facts=payload['facts'];created=datetime.now(timezone.utc)
    reg=f"{facts['source']['source_id']}_{created.astimezone(ZoneInfo('Europe/Moscow')).strftime('%Y%m%d_%H%M%S')}"
    raw,digest=document_xml(facts['source'],[(facts['subject'],[event])],reg,created)
    validation=_validate_xsd(raw)
    if bureau=='okb':
        if __package__:from .okb_delivery import check_delivery
        else:from okb_delivery import check_delivery
    else:
        if __package__:from .nbki_delivery import check_delivery
        else:from nbki_delivery import check_delivery
    check_delivery(cur,org,event_id,raw)
    return dict(file_name=reg+'.xml',content_base64=base64.b64encode(raw).decode(),sha256=digest,
                uid=facts['uid'],contract_no=facts['contract_no'],event_id=event_id,
                readiness=generation_readiness(validation),**validation)
