"""CRM GUTDF 5.1 payment serializer and shared lifecycle/batch dispatch."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo
import base64
import hashlib
import copy
import xml.etree.ElementTree as ET

try:
    from lxml import etree
except ImportError:  # pragma: no cover - deployment dependency is declared
    etree = None

try:
    from nbki_crm_export_facts import payment_event_facts
    from nbki_crm_debt import (split_latest_crm_debt, estimate_current_interest,
                               estimate_posting_snapshot_interest)
    from nbki_debt_preview import preview_debt
    from nbki_smp import preview_smp, preview_smp_from_posting_snapshot
    from nbki_xml_builder import document_xml, format_document_bytes
except ImportError:
    from backend.nbki_crm_export_facts import payment_event_facts
    from backend.nbki_crm_debt import (split_latest_crm_debt, estimate_current_interest,
                                        estimate_posting_snapshot_interest)
    from backend.nbki_debt_preview import preview_debt
    from backend.nbki_smp import preview_smp, preview_smp_from_posting_snapshot
    from backend.nbki_xml_builder import document_xml, format_document_bytes


XSD_DIR = Path(__file__).resolve().parent / 'nbki_xsd' / '5.1'
CENT = Decimal('0.01')
MSK = ZoneInfo('Europe/Moscow')


def _money(value) -> str:
    return str(Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP))


def _add(parent, tag, value=None):
    node = ET.SubElement(parent, tag)
    if value is not None:
        node.text = str(value)
    return node


def _exists(parent, stem, value):
    _add(parent, f'{stem}_{1 if value else 0}')


class XsdValidationError(ValueError):
    def __init__(self, message, errors):
        super().__init__(message)
        self.errors = errors


def _validate_xsd(raw: bytes) -> dict:
    if etree is None:
        raise ValueError('На сервере не установлен lxml для проверки XSD 5.1')
    schema_doc = etree.parse(str(XSD_DIR / 'Main.xsd'), etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False))
    schema = etree.XMLSchema(schema_doc)
    document = etree.fromstring(raw, etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False))
    if schema.validate(document):
        return {'xsd_valid': True, 'xsd_status': 'valid', 'xsd_errors': []}
    error = schema.error_log[0]
    raise XsdValidationError(
        f'Не удалось проверить XML по XSD 5.1: строка {error.line}: {error.message}',
        [item.message for item in schema.error_log])


def _loan_terms(cur, facts):
    terms = facts['loan'].get('terms')
    if not terms or any(terms.get(k) in (None, '') for k in ('deal_code', 'kind_code', 'purpose_code')):
        raise ValueError('В CRM нет кодов типа, вида и цели займа для даты платежа')
    cur.execute("""SELECT psk_percent,psk_amount,calculated_on,verification_status
        FROM loan_psk_calculations WHERE loan_id=%s""", (facts['loan_id'],))
    return terms, cur.fetchone()


def validate_payment_totals(payment):
    """Check the exact rounded FL28 values, for payments and frozen lifecycle events."""
    for label,group in [('Последний платёж (ФЛ_28.2)',payment),
                        ('Накопленные платежи (ФЛ_28.6)',payment.get('cumulative',{}))]:
        try:
            values={k:Decimal(str(group[k])) for k in ('amount','principal','interest','penalty')}
            if any(not v.is_finite() or v<0 for v in values.values()):raise ValueError()
            amounts={k:Decimal(_money(v)) for k,v in values.items()}
        except (KeyError,TypeError,ValueError,ArithmeticError) as exc:
            raise ValueError(f'{label}: некорректные суммы в снимке CRM') from exc
        components=sum(amounts[k] for k in ('principal','interest','penalty'))
        if amounts['amount']!=components:
            raise ValueError(f"{label}: сумма {amounts['amount']:.2f} не равна составляющим {components:.2f}; требуется исправление исторического снимка")


def _event(cur, facts, accounting, debt, debt_preview, interest, smp, *, bureau="nbki"):
    loan, payment, terms = facts['loan'], facts['payment'], facts['loan']['terms']
    validate_payment_totals(payment)
    event_at = datetime.fromisoformat(facts['event_occurred_at'])
    event = ET.Element('FL_Event_2_3', {
        'operationCode': 'B', 'orderNum': '1',
        'eventDateTime': event_at.isoformat(timespec='seconds'),
    })
    uid_block = _add(event, 'FL_17_DealUid')
    _add(uid_block, 'uid', facts['uid'])
    _add(uid_block, 'num', facts['contract_no'])
    _add(uid_block, 'openDate', loan['start_date'])

    deal = _add(event, 'FL_18_Deal')
    for key, val in (('role', '1'), ('code', terms['deal_code']),
                     ('kindCode', terms['kind_code'])):
        _add(deal, key, val)
    purpose = terms['purpose_code']
    for code in purpose if isinstance(purpose, (list, tuple)) else str(purpose).split(','):
        _add(deal, 'purposeCode', str(code).strip())
    _exists(deal, 'consumerExist', True)
    _exists(deal, 'cardExist', False)
    _exists(deal, 'novationExist', False)
    _exists(deal, 'monetarySourceExist', True)
    _exists(deal, 'monetarySubjectExist', True)
    _add(deal, 'endDate', loan.get('end_date') or '-')
    _add(deal, 'creditorCode', facts['source']['source_code'])
    _exists(deal, 'partialExist', False)
    _exists(deal, 'creditLineExist', False)
    _exists(deal, 'floatRateExist', False)
    _exists(deal, 'partialTransferExist', False)
    _add(deal, 'startDate', loan['start_date'])
    _exists(deal, 'repaymentFact', True)
    _exists(deal, 'transferFact', False)
    _exists(deal, 'partnerFinancingFact', False)

    amount = _add(event, 'FL_19_Amount')
    _add(amount, 'sum', _money(loan['original_principal']))
    _add(amount, 'currency', 'RUB')
    _add(amount, 'calcDate', payment['date'])
    security = _add(event, 'FL_19_1_AmountInfo')
    _add(security, 'securityFact_0')

    # Event 2.3 is generated after the payment was posted on payment['date'].
    # The installment due on that same date is part of the just-processed
    # obligation, not the next payment term to report.
    cur.execute("""SELECT payment_date,principal_amount,interest_amount,payment_amount,
        COALESCE(paid_amount,0),status FROM loan_schedule
        WHERE loan_id=%s AND payment_date>%s AND status NOT IN ('holiday','holiday_pending')
        ORDER BY payment_date,id LIMIT 1""", (facts['loan_id'], payment['date']))
    next_row = cur.fetchone()
    payterms = _add(event, 'FL_21_PaymentTerms')
    _add(payterms, 'mainPaySum', _money(next_row[1]) if next_row else '-')
    if next_row and Decimal(str(next_row[1])) > 0:
        _add(payterms, 'mainPayDate', next_row[0].isoformat())
    _add(payterms, 'percentPaySum', _money(next_row[2]) if next_row else '-')
    if next_row and Decimal(str(next_row[2])) > 0:
        _add(payterms, 'percentPayDate', next_row[0].isoformat())
    _add(payterms, 'freqCode', '3')

    # FL_22 presence follows this loan's own historical precedent (across 623
    # real events, always included or always omitted per deal UID, never
    # mixed) rather than a blanket rule; see nbki_seed_report_block_flags.py.
    report_blocks = loan.get('report_blocks')
    psk = loan.get('psk')
    # OKB business control: consumerExist_1 and openDate >= 2014-07-01.
    # The serializer above emits consumerExist_1; NBKI archive flags cannot
    # waive OKB's mandatory cost block (EFK receipts v5.0, section 6).
    required_cost = bureau == 'okb' and date.fromisoformat(loan['start_date']) >= date(2014, 7, 1)
    if required_cost or (report_blocks and report_blocks.get('include_total_cost')):
        if not psk or psk.get('status') != 'cross_checked':
            raise ValueError('Обязательный блок ФЛ_22: ПСК отсутствует или не прошла сверку CRM')
        cost = _add(event, 'FL_22_TotalCost')
        for key, value in (('minPercentCost', psk['percent']), ('minCost', psk['amount']),
                           ('calcDate', psk['calculated_on']), ('maxPercentCost', psk['percent']),
                           ('maxCost', psk['amount']), ('maxPercentCash', psk['percent']),
                           ('maxPercentCashless', psk['percent'])):
            _add(cost, key, value)

    group = _add(event, 'FL_25_26_27_28_Group')
    _add(group, 'lastPayExist_0')
    calc_date = payment['date']
    _add(group, 'calcDate', calc_date)
    due_main = Decimal(debt['term_principal'])
    due_interest = Decimal(interest['remaining_interest_candidate'])
    overdue_main = Decimal(debt['overdue_principal'])
    overdue_interest = Decimal(debt['overdue_interest'])
    penalty = Decimal(debt['penalty_candidate']['remaining'])
    overdue_other = (penalty if debt['penalty_candidate'].get('due_classification') ==
                     'overdue_after_contract_maturity' else Decimal('0.00'))
    term_other = penalty - overdue_other
    total = due_main + due_interest + penalty + overdue_main + overdue_interest
    _add(group, 'exist_1' if total else 'exist_0')
    if total:
        d = _add(group, 'FL_25_Debt')
        for key, value in (('debtSum', total), ('debtMainSum', due_main + overdue_main),
                           ('debtPercentSum', due_interest + overdue_interest),
                           ('debtOtherSum', penalty)):
            _add(d, key, _money(value))
        # Present in 100% of 435 real FL_25_Debt blocks observed; this CRM has
        # no concept of an unconfirmed grace period to report otherwise.
        _add(d, 'graceUnconfExist_0')
        _add(d, 'currency', 'RUB')
    if due_main + due_interest + term_other:
        d = _add(group, 'FL_26_DebtDue')
        _add(d, 'debtDueExist_1')
        _add(d, 'debtDueStartDate', loan['start_date'])
        for key, value in (('debtDueSum', due_main + due_interest + term_other),
                           ('debtDueMainSum', due_main), ('debtDuePercentSum', due_interest),
                           ('debtDueOtherSum', term_other)):
            _add(d, key, _money(value))
    elif total:
        _add(_add(group, 'FL_26_DebtDue'), 'debtDueExist_0')
    overdue = _add(group, 'FL_27_DebtOverdue')
    overdue_days = 0
    if overdue_main + overdue_interest + overdue_other:
        _add(overdue, 'missFact_1')
        overdue_dates = [date.fromisoformat(row['due']) for row in debt.get('rows', [])
                         if Decimal(row.get('overdue_principal', '0')) +
                         Decimal(row.get('overdue_interest', '0')) > 0]
        if overdue_other > 0:
            overdue_dates.append(date.fromisoformat(debt['penalty_candidate']['due_at']))
        first_overdue = debt.get('first_overdue_date') or (min(overdue_dates).isoformat() if overdue_dates else '-')
        overdue_days = ((date.fromisoformat(payment['date']) - date.fromisoformat(first_overdue)).days
                        if first_overdue != '-' else '-')
        missed = {}
        for component, tag, amount in (('overdue_principal', 'mainMissDate', overdue_main),
                                        ('overdue_interest', 'percentMissDate', overdue_interest)):
            if amount > 0:
                dates = [date.fromisoformat(row['due']) for row in debt.get('rows', [])
                         if Decimal(row.get(component, '0')) > 0
                         and date.fromisoformat(row['due']) < date.fromisoformat(payment['date'])]
                if not dates:
                    raise ValueError(f'Нет подтверждённой даты пропущенного платежа: {tag}')
                missed[tag] = max(dates).isoformat()
        for key, value in (('debtOverdueSum', overdue_main + overdue_interest + overdue_other),
                           ('debtOverdueMainSum', overdue_main),
                           ('debtOverduePercentSum', overdue_interest),
                           ('debtOverdueOtherSum', overdue_other), ('debtOverdueStartDate', first_overdue),
                           *missed.items(), ('missDuration', overdue_days), ('repaidMissDuration', 0)):
            _add(overdue, key, _money(value) if key in {
                'debtOverdueSum', 'debtOverdueMainSum', 'debtOverduePercentSum',
                'debtOverdueOtherSum'} else value)
    else:
        _add(overdue, 'missFact_0')
    p = _add(group, 'FL_28_Payment')
    # CBR technical requirements 5.1 §3.3: required empty indicators use '-'.
    # FL_28.10/28.11 information is not supplied under letter ИН-018-44/6;
    # the published XSD still requires both elements and permits emptyValueType.
    for key, value in (('paymentSum', payment['amount']), ('paymentMainSum', payment['principal']),
                       ('paymentPercentSum', payment['interest']), ('paymentOtherSum', payment['penalty']),
                       ('totalSum', payment['cumulative']['amount']),
                       ('totalMainSum', payment['cumulative']['principal']),
                       ('totalPercentSum', payment['cumulative']['interest']),
                       ('totalOtherSum', payment['cumulative']['penalty']), ('date', payment['date']),
                       ('sizeCode', '-'), ('scheduleCode', '-'), ('payCurrency', 'RUB')):
        _add(p, key, value if key in ('payCurrency', 'date', 'sizeCode', 'scheduleCode') else _money(value))

    if smp and smp.get('value_without_penalty_uncapped') is not None:
        monthly = _add(event, 'FL_29_MonthlyPayment')
        _add(monthly, 'sum', smp['value_without_penalty_uncapped'])
        _add(monthly, 'calcDate', calc_date)
        _add(monthly, 'sumTotal', smp['remaining_schedule_payments'])
    _add(event, 'FL_20_JointDebtors').append(ET.Element('exist_0'))
    _add(event, 'FL_36_1_ProvisionPaymentOffset').append(ET.Element('exist_0'))
    accounting_block = _add(event, 'FL_54_Accounting')
    _add(accounting_block, 'exist_1')
    _add(accounting_block, 'minInterest', _money(loan['rate']))
    _add(accounting_block, 'maxInterest', _money(loan['rate']))
    _add(accounting_block, 'supportExist_0')
    _add(accounting_block, 'calcDate', calc_date)
    _add(accounting_block, 'unaccountedSum', '0.00')
    # FL_55 presence follows this loan's own historical precedent too; its
    # static application fields are reused from the organization's
    # last confirmed-accepted report for this UID, since CRM has no concept
    # of the original loan-application process. Stage is event-specific:
    # NBKI requires C55.11 = 5 for event 2.3 even if the historical block
    # still carries approval stage 2. Preserve the source evidence and dates.
    if report_blocks and report_blocks.get('include_application'):
        block = report_blocks.get('application_block') or {}
        if not block:
            raise ValueError('Исторический признак требует блок ФЛ_55, но нет сохранённых данных заявки')
        if block.get('stageDate') and block['stageDate'] > loan['start_date']:
            raise ValueError('ФЛ_55.12: дата стадии обращения позже даты договора; подтвердите даты по договору')
        if (block.get('applicationDate') and block.get('stageDate')
                and block['applicationDate'] > block['stageDate']):
            raise ValueError('ФЛ_55.5: дата обращения позже даты перехода в стадию; подтвердите дату обращения')
        application = _add(event, 'FL_55_Application')
        for key in ('role','sum','currency','uid','applicationDate','sourceCode','wayCode',
                    'approvalEndDate','stageEndDate','purposeCode','stageCode','stageDate',
                    'applicationCode','num','loanSum','loanCurrency','platformExist_0','platformExist_1'):
            if key == 'stageCode':
                _add(application, key, '5')
            elif key in block:
                _add(application, key, block[key])

    participation = _add(event, 'FL_56_Participation')
    _add(participation, 'role', '1')
    _add(participation, 'kindCode', terms['kind_code'])
    _add(participation, 'uid', facts['uid'])
    _add(participation, 'fundDate', loan['start_date'])
    # FL_56.5 means arrears over 90 days at the event date, not the loan's
    # current CRM status. Use the same duration as FL_27.11.
    _exists(participation, 'overdueExist', isinstance(overdue_days, int) and overdue_days > 90)
    _add(participation, 'stopExist_0')
    return event


def build_event23_xml(cur, org_id: int, event_id: int, *, _include_related=True, bureau="nbki") -> dict:
    """Build a one-event file from CRM facts and validate it against XSD 5.1."""
    if _include_related and cur is not None:
        if __package__:
            from .nbki_reporting_policy import paired_ids
        else:
            from nbki_reporting_policy import paired_ids
        related=paired_ids(cur,org_id,[event_id],bureau=bureau)
        if related and related!=[event_id]:
            return build_event23_batch_xml(cur,org_id,related,bureau=bureau)

    if __package__:
        from .nbki_delivery import check_delivery
    else:
        from nbki_delivery import check_delivery
    if bureau == 'okb':
        if __package__: from .okb_delivery import check_delivery
        else: from okb_delivery import check_delivery
    elif bureau != 'nbki': raise ValueError('Неизвестное бюро')
    check_delivery(cur, org_id, event_id)
    if __package__:from .bki_corrections import SUPERSEDED
    else:from bki_corrections import SUPERSEDED
    cur.execute('SELECT event_payload,evidence_sha256,'+SUPERSEDED+' FROM nbki_crm_events e WHERE e.id=%s AND e.org_id=%s', (event_id,org_id))
    lifecycle = cur.fetchone()
    if lifecycle and len(lifecycle)>2:
        if lifecycle[2]:raise ValueError('Для события подготовлена отдельная корректировка 3.2; отправьте её вместо прежней версии')
        lifecycle=lifecycle[:2]
    if lifecycle and lifecycle[0] and lifecycle[0].get('correction_32'):
        if __package__:from .bki_corrections import build as build_correction
        else:from bki_corrections import build as build_correction
        return build_correction(cur,org_id,event_id,lifecycle,bureau=bureau)
    if lifecycle and lifecycle[0] and lifecycle[0].get('collection_court'):
        if __package__:
            from .collection_bki import build as build_court
        else:
            from collection_bki import build as build_court
        return build_court(cur, org_id, event_id, lifecycle, bureau=bureau)
    if lifecycle and lifecycle[0] is not None:
        if __package__:
            from .nbki_lifecycle import build_lifecycle_xml
        else:
            from nbki_lifecycle import build_lifecycle_xml
        return build_lifecycle_xml(cur,org_id,event_id,lifecycle,bureau=bureau)
    facts = payment_event_facts(cur, org_id, event_id)
    payment_id = facts['payment_id']
    # The event facts identify the loan through the event table; keep this query CRM-only.
    cur.execute('SELECT loan_id FROM nbki_crm_events WHERE id=%s AND org_id=%s', (event_id, org_id))
    row = cur.fetchone()
    if not row:
        raise ValueError('Событие не найдено')
    loan_id = row[0]
    accounting = facts['accounting']
    if accounting.get('status') != 'checked':
        raise ValueError('Платёж и остаток основного долга не прошли сверку CRM')
    event_date = date.fromisoformat(facts['payment']['date'])
    cur.execute("""SELECT evidence_sha256,evidence FROM nbki_payment_posting_snapshots
        WHERE payment_id=%s AND loan_id=%s""", (payment_id, loan_id))
    frozen = cur.fetchone()
    crm_debt = facts.get('debt_at_posting')
    if not frozen:
        crm_debt = split_latest_crm_debt(cur, loan_id, payment_id, event_date,
                                         accounting['principal_after'])
    if frozen and crm_debt.get('status') == 'calculated_from_posting_snapshot':
        interest = estimate_posting_snapshot_interest(
            cur, frozen[1], frozen[0].strip(), loan_id, payment_id, event_date)
        history_gap = any('нет неизменяемого снимка CRM' in issue
                          for issue in interest.get('issues', []))
        if history_gap:
            cur.execute("""SELECT NOT EXISTS (SELECT 1 FROM loan_payments
                WHERE loan_id=%s AND (payment_date>%s OR (payment_date=%s AND id>%s)))""",
                (loan_id, event_date, event_date, payment_id))
            latest_payment = bool(cur.fetchone()[0])
            if latest_payment:
                fallback = estimate_current_interest(
                    cur, loan_id, payment_id, event_date, latest_payment=True,
                    principal_checked=True)
                if fallback.get('status') == 'candidate_from_crm_formula':
                    interest = fallback
    else:
        cur.execute("""SELECT NOT EXISTS (SELECT 1 FROM loan_payments
            WHERE loan_id=%s AND (payment_date>%s OR (payment_date=%s AND id>%s)))""",
            (loan_id, event_date, event_date, payment_id))
        latest_payment = bool(cur.fetchone()[0])
        interest = estimate_current_interest(cur, loan_id, payment_id, event_date,
            latest_payment=latest_payment, principal_checked=True)
    debt_preview = preview_debt(accounting, crm_debt, interest)
    smp = (preview_smp_from_posting_snapshot(
        frozen[1], frozen[0].strip(), loan_id, payment_id, event_date, crm_debt)
        if frozen and crm_debt.get('status') == 'calculated_from_posting_snapshot'
        else preview_smp(cur, loan_id, event_date, crm_debt))
    if smp.get('status') not in ('candidate_from_posting_snapshot_schedule', 'candidate_from_crm_schedule'):
        issues = list(dict.fromkeys((crm_debt or {}).get('issues', []) + smp.get('issues', [])))
        raise ValueError('Не удалось рассчитать среднемесячный платёж по данным графика CRM: ' + '; '.join(issues))
    if debt_preview.get('status') != 'candidate_from_crm_components':
        raise ValueError('Не удалось получить согласованный срез долга CRM: ' + '; '.join(dict.fromkeys(debt_preview['issues'] + interest.get('issues', []))))
    if not facts['event_occurred_at']:
        raise ValueError('У события CRM отсутствуют дата и время наступления')
    if not facts['loan'].get('terms'):
        raise ValueError('Для события не найдены действовавшие коды сделки CRM')
    ev = _event(cur, facts, accounting, crm_debt, debt_preview, interest, smp, bureau=bureau)
    created = datetime.now(timezone.utc)
    reg_number = f"{facts['source']['source_id']}_{created.astimezone(MSK).strftime('%Y%m%d_%H%M%S')}"
    raw, digest = document_xml(facts['source'], [(facts['subject'], [ev])], reg_number, created)
    validation = _validate_xsd(raw)
    check_delivery(cur, org_id, event_id, raw)
    return {'file_name': f'{reg_number}.xml',
            'content_base64': base64.b64encode(raw).decode('ascii'),
            'sha256': digest, 'xsd_version': '5.1', **validation,
            'readiness': generation_readiness(validation),
            'business_status': 'candidate_requires_regulatory_review',
            'event_id': event_id, 'contract_no': facts['contract_no'], 'uid': facts['uid'],
            'debt': debt_preview, 'interest': interest, 'smp': smp,
            'psk_status': (facts['loan'].get('psk') or {}).get('status')}


def blocked_event_labels(cur, org_id, ids):
    """Resolve both a payment and its accrual companion to an operator-facing label."""
    if cur is None or not ids:
        return {}
    cur.execute('''SELECT e.id,l.contract_no,p.payment_date,p.amount
        FROM nbki_crm_events e JOIN loans l ON l.id=e.loan_id
        LEFT JOIN nbki_debt_reporting_triggers t ON t.event_id=e.id
        LEFT JOIN nbki_crm_events following ON following.id=t.following_event_id
        LEFT JOIN loan_payments p ON p.loan_id=e.loan_id AND p.id=CASE
            WHEN e.source_type='loan_payment' THEN e.source_id
            WHEN following.source_type='loan_payment' THEN following.source_id END
        WHERE e.org_id=%s AND e.id=ANY(%s)''', (org_id, ids))
    return {eid: (f'Договор {contract} · платёж от {day.strftime("%d.%m.%Y")} · '
                  f"{format(Decimal(amount), ',.2f').replace(',', ' ').replace('.', ',')} ₽"
                  if day is not None and amount is not None else f'Договор {contract}')
            for eid, contract, day, amount in cur.fetchall()}


def build_event23_batch_xml(cur, org_id: int, event_ids: list[int], *, bureau="nbki") -> dict:
    """Build one XSD-validated document from individually eligible CRM events.

    Events that cannot be generated are reported and excluded; the caller gets
    a file only when at least one event is fully generated and validated.
    """
    ids = list(dict.fromkeys(int(value) for value in event_ids))
    if not ids or len(ids) > 100 or any(value <= 0 for value in ids):
        raise ValueError('Укажите от 1 до 100 корректных ID событий')

    deferred = []
    if cur is not None:
        if __package__:
            from .nbki_reporting_policy import paired_ids, limit_paired_ids
        else:
            from nbki_reporting_policy import paired_ids, limit_paired_ids
        ids=paired_ids(cur,org_id,ids,bureau=bureau)
        ids, deferred = limit_paired_ids(cur, org_id, ids)

    nodes_by_id = {}
    first_root = None
    grouped = {}
    exported = []
    excluded = []
    for event_id in ids:
        try:
            result = (build_event23_xml(cur, org_id, event_id, _include_related=False, bureau=bureau)
                      if bureau != "nbki" else build_event23_xml(cur, org_id, event_id, _include_related=False))
            root = ET.fromstring(base64.b64decode(result['content_base64']))
            subject_node = root.find('./Data/Subject_FL')
            event_node = subject_node.find('./Events/*') if subject_node is not None else None
            title_node = subject_node.find('./Title') if subject_node is not None else None
            if subject_node is None or event_node is None or title_node is None:
                raise ValueError('Не удалось прочитать сформированное событие')
            if root.find('./Source') is None:
                raise ValueError('В документе отсутствует источник кредитной информации')
            if first_root is None:
                first_root = root

            uid = result['uid']
            existing = grouped.get(uid)
            if existing and ET.tostring(existing['title'], encoding='utf-8') != ET.tostring(title_node, encoding='utf-8'):
                raise ValueError('Для одного УИД CRM содержит разные идентификационные данные заёмщика')
            if not existing:
                grouped[uid] = {'title': copy.deepcopy(title_node), 'events': []}
            node=copy.deepcopy(event_node)
            grouped[uid]['events'].append(node)
            nodes_by_id[event_id]=(uid,node)
            exported.append({'event_id': event_id, 'contract_no': result['contract_no'], 'uid': uid})
        except (ValueError, TypeError) as exc:
            excluded.append({'event_id': event_id, 'reason': str(exc)[:240]})

    if cur is not None and excluded:
        if __package__:
            from .nbki_reporting_policy import reporting_pairs
        else:
            from nbki_reporting_policy import reporting_pairs
        failed={r['event_id'] for r in excluded}
        for before,after in reporting_pairs(cur,org_id,ids):
            if before in failed or after in failed:
                for eid in (before,after):
                    if eid in nodes_by_id:
                        uid,node=nodes_by_id.pop(eid)
                        grouped[uid]['events'].remove(node)
                        exported=[r for r in exported if r['event_id']!=eid]
                        excluded.append({'event_id':eid,'reason':'Связанное событие начисления/платежа не готово; исправьте его перед общей выгрузкой'})
        grouped={uid:g for uid,g in grouped.items() if g['events']}

    if not exported or first_root is None:
        labels = blocked_event_labels(cur, org_id, [item['event_id'] for item in excluded[:5]])
        reasons = '; '.join(f"{labels.get(item['event_id'], 'Событие')}: {item['reason']}" for item in excluded[:5])
        raise ValueError('Нет готовых CRM-событий для XML' + (': ' + reasons if reasons else ''))

    data = first_root.find('./Data')
    for child in list(data):
        data.remove(child)
    total_events = 0
    for group in grouped.values():
        subject_node = ET.SubElement(data, 'Subject_FL')
        subject_node.append(group['title'])
        events_node = ET.SubElement(subject_node, 'Events')
        for event in sorted(group['events'], key=lambda item: datetime.fromisoformat(
                item.get('eventDateTime', '')).timestamp()):
            total_events += 1
            event.set('orderNum', str(total_events))
            events_node.append(event)
    first_root.set('subjectsCount', str(len(grouped)))
    first_root.set('groupBlocksCount', str(total_events))
    for item in exported:
        item['order_num'] = int(nodes_by_id[item['event_id']][1].get('orderNum'))
    raw = format_document_bytes(first_root)
    validation = _validate_xsd(raw)
    return {'file_name': f"{first_root.get('regNumberDoc')}.xml",
            'content_base64': base64.b64encode(raw).decode('ascii'),
            'sha256': hashlib.sha256(raw).hexdigest(), 'xsd_version': '5.1',
            **validation, 'readiness': generation_readiness(validation), 'business_status': 'candidate_requires_regulatory_review',
            'events': exported, 'excluded': excluded, 'deferred_event_ids': deferred}


def generation_readiness(validation: dict) -> dict:
    """Generation and strict schema validity are separate from dispatch approval."""
    return {'can_generate_xml': True, 'xml_ready': True, 'blockers': [],
            **validation, 'ready_to_send': False,
            'business_status': 'candidate_requires_regulatory_review'}


def assess_event_generation(cur, org_id: int, event_id: int) -> dict:
    """Run exactly the exporter checks without storing or sending the document."""
    try:
        return build_event23_xml(cur, org_id, event_id)['readiness']
    except (ValueError, TypeError) as exc:
        return {'can_generate_xml': False, 'xml_ready': False,
                'blockers': [str(exc)], 'xsd_valid': False,
                'xsd_status': 'invalid' if isinstance(exc, XsdValidationError) else 'not_validated',
                'xsd_errors': exc.errors if isinstance(exc, XsdValidationError) else [],
                'ready_to_send': False, 'business_status': 'blocked'}


def event_readiness_report(cur, org_id: int) -> dict:
    """All eligible CRM events, without a historical-import cutoff or page cap."""
    cur.execute("""SELECT e.id,e.loan_id,l.contract_no,e.source_id
        FROM nbki_crm_events e JOIN loans l ON l.id=e.loan_id
        WHERE e.org_id=%s AND l.bki_enabled IS TRUE
          AND l.status IN ('active','overdue','holiday','closed') ORDER BY e.id""", (org_id,))
    events = cur.fetchall()
    rows = [dict(event_id=eid, loan_id=lid, contract_no=contract,
                 payment_id=pid, **assess_event_generation(cur, org_id, eid))
            for eid, lid, contract, pid in events]
    return {'org_id': org_id, 'candidate_count': len(rows),
            'can_generate_count': sum(r['can_generate_xml'] for r in rows),
            'rows': rows}
