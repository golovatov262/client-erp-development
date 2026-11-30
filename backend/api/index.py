try:
    from sms_config import get_smsaero_credentials
except ImportError:
    from backend.sms_config import get_smsaero_credentials

import json
import os
import re
import psycopg2
from datetime import datetime, date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import calendar
import base64
import binascii
import hashlib
import secrets
import ssl
import zlib
import tempfile
from io import BytesIO
import urllib.request
import urllib.parse
import urllib.error
import boto3
import bcrypt
try:
    from loan_payment_engine import post_loan_payment, resolve_edited_event_time
except ImportError:
    from backend.loan_payment_engine import post_loan_payment, resolve_edited_event_time
try:
    from nbki_import import import_payloads, resolve_source_org_id
except ImportError:
    from backend.nbki_import import import_payloads, resolve_source_org_id
try:
    from nbki_mxl_import import import_mxl
except ImportError:
    from backend.nbki_mxl_import import import_mxl
try:
    from nbki_excel import make_registry_xlsx, make_missing_uid_xlsx, make_readiness_xlsx, make_1c_reconciliation_xlsx
except ImportError:
    from backend.nbki_excel import make_registry_xlsx, make_missing_uid_xlsx, make_readiness_xlsx, make_1c_reconciliation_xlsx
try:
    from nbki_outbox import inspect_loan, create_draft, create_all_drafts, list_drafts, list_change_candidates, readiness_report, historical_context
except ImportError:
    from backend.nbki_outbox import inspect_loan, create_draft, create_all_drafts, list_drafts, list_change_candidates, readiness_report, historical_context
try:
    from nbki_1c_facts import get_loan_facts, sync_1c_facts
except ImportError:
    from backend.nbki_1c_facts import get_loan_facts, sync_1c_facts
try:
    from nbki_1c_reconciliation import reconciliation_report
except ImportError:
    from backend.nbki_1c_reconciliation import reconciliation_report
try:
    from nbki_payment_candidates import list_payment_candidates
except ImportError:
    from backend.nbki_payment_candidates import list_payment_candidates
try:
    from nbki_crm_events import list_crm_events
except ImportError:
    from backend.nbki_crm_events import list_crm_events
try:
    from nbki_collateral_readiness import collateral_readiness
except ImportError:
    from backend.nbki_collateral_readiness import collateral_readiness
try:
    from nbki_crm_export_facts import payment_event_facts
except ImportError:
    from backend.nbki_crm_export_facts import payment_event_facts
try:
    from nbki_uid import authoritative_borrower_uid
except ImportError:
    from backend.nbki_uid import authoritative_borrower_uid
try:
    from nbki_event23_xml import build_event23_xml, build_event23_batch_xml
except ImportError:
    from backend.nbki_event23_xml import build_event23_xml, build_event23_batch_xml
try:
    from fias_api import resolve_okato as fias_resolve_okato
except ImportError:
    from backend.fias_api import resolve_okato as fias_resolve_okato

INTEGRATION_SECRET_KEYS = {'SMSAERO_EMAIL','SMSAERO_API_KEY','TELEGRAM_BOT_TOKEN','MAX_BOT_TOKEN','VAPID_PRIVATE_KEY','VAPID_PUBLIC_KEY','VAPID_EMAIL','DADATA_API_KEY','CREDIT_CHECK_API_KEY','KVELL_API_KEY','KVELL_SECRET_KEY','FSSP_API_TOKEN','FIAS_MASTER_TOKEN','RFM_API_KEY','ANTHROPIC_API_KEY','BANK_IMAP_HOST','BANK_IMAP_PORT','BANK_IMAP_USER','BANK_IMAP_PASSWORD','SBER_CLIENT_ID_ORG2','SBER_CLIENT_SECRET_ORG2','SBER_CLIENT_ID_ORG3','SBER_CLIENT_SECRET_ORG3','S3_ENDPOINT_URL','S3_BUCKET','AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY'}

def get_conn():
    return psycopg2.connect(os.environ['DATABASE_URL'])

def handle_integration_secrets(method, body, staff, cur, conn):
    if not staff or staff.get('role') != 'admin':
        return {'error': 'Доступ разрешён только администратору', '_status': 403}
    encryption_key = os.environ.get('APP_ENCRYPTION_KEY', '')
    if not encryption_key:
        return {'error': 'На сервере не настроен APP_ENCRYPTION_KEY', '_status': 503}
    if method == 'GET':
        cur.execute("SELECT key, updated_at FROM integration_secrets ORDER BY key")
        saved = {r[0]: r[1].isoformat() if r[1] else None for r in cur.fetchall()}
        return [{'key': k, 'configured': k in saved, 'updated_at': saved.get(k)} for k in sorted(INTEGRATION_SECRET_KEYS)]
    if method == 'PUT':
        values = body.get('values') or {}
        invalid = set(values) - INTEGRATION_SECRET_KEYS
        if invalid:
            return {'error': 'Неизвестные поля: %s' % ', '.join(sorted(invalid))}
        changed = []
        for key, value in values.items():
            value = str(value or '').strip()
            if not value:
                continue
            cur.execute("INSERT INTO integration_secrets(key,encrypted_value,updated_at,updated_by) VALUES(%s,pgp_sym_encrypt(%s,%s),NOW(),%s) ON CONFLICT(key) DO UPDATE SET encrypted_value=EXCLUDED.encrypted_value,updated_at=NOW(),updated_by=EXCLUDED.updated_by", (key,value,encryption_key,staff.get('id')))
            changed.append(key)
        conn.commit()
        return {'success': True, 'changed': changed}
    if method == 'DELETE':
        key = str(body.get('key') or '')
        if key not in INTEGRATION_SECRET_KEYS:
            return {'error': 'Неизвестное поле'}
        cur.execute("DELETE FROM integration_secrets WHERE key=%s", (key,))
        conn.commit()
        return {'success': True}
    return {'error': 'Метод не поддерживается'}

def humanize_db_error(e):
    """Переводит технические ошибки БД/кода в понятные пользователю сообщения."""
    err = str(e)
    low = err.lower()
    # Ошибки, которые мы сами бросаем через ValueError с понятным текстом — оставляем как есть
    if isinstance(e, (ValueError, KeyError)) and err and 'traceback' not in low:
        txt = err.strip("'\"")
        if 'not specified' not in low and len(txt) < 200 and '\n' not in txt:
            if isinstance(e, KeyError):
                return 'Не заполнено обязательное поле: %s' % txt
            return txt
    if 'value too long' in low:
        return 'Слишком длинное значение в одном из полей. Сократите текст и попробуйте снова'
    if 'unique' in low and 'constraint' in low:
        return 'Запись с такими данными уже существует'
    if 'duplicate key' in low:
        return 'Запись с такими данными уже существует'
    if 'check' in low and 'constraint' in low:
        return 'Некорректные данные. Проверьте заполнение полей'
    if 'foreign key' in low:
        return 'Невозможно выполнить: связанные данные не найдены'
    if 'not-null' in low or 'null value' in low:
        return 'Не заполнены обязательные поля'
    if ('numeric' in low or 'out of range' in low) and ('overflow' in low or 'out of range' in low):
        return 'Слишком большое число. Проверьте суммы и ставки'
    if 'invalid input syntax' in low or 'invalid input value' in low:
        return 'Введены некорректные данные. Проверьте формат заполнения полей'
    if 'division by zero' in low:
        return 'Ошибка вычисления: деление на ноль. Проверьте параметры'
    if 'date' in low and ('format' in low or 'invalid' in low or 'field value out of range' in low):
        return 'Некорректная дата. Проверьте введённые даты'
    if 'could not connect' in low or 'connection' in low and 'refused' in low:
        return 'Временная проблема со связью с базой. Попробуйте ещё раз через минуту'
    if 'timeout' in low or 'timed out' in low:
        return 'Операция заняла слишком много времени. Попробуйте ещё раз'
    if 'permission denied' in low or 'access denied' in low:
        return 'Недостаточно прав для выполнения операции'
    if 'deadlock' in low:
        return 'Данные сейчас редактируются другим пользователем. Попробуйте ещё раз'
    # Прочее — не показываем «сырой» технический текст
    return 'Не удалось выполнить операцию. Проверьте данные и попробуйте ещё раз'

def safe_float(v, field_name='значение'):
    if v is None:
        raise ValueError('Не указано: %s' % field_name)
    return float(str(v).replace(',', '.'))

def safe_int(v, field_name='значение'):
    if v is None:
        raise ValueError('Не указано: %s' % field_name)
    return int(float(str(v).replace(',', '.')))

def last_day_of_month(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])

def add_months(d, months):
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)

def serialize(val):
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    return val

def query_rows(cur, sql):
    cur.execute(sql)
    cols = [d[0] for d in cur.description]
    return [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]

def query_one(cur, sql):
    cur.execute(sql)
    if cur.rowcount == 0:
        return None
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return {cols[i]: serialize(row[i]) for i in range(len(cols))}

def calc_payment_dates(start_date, term):
    dates = []
    for i in range(1, term + 1):
        if i == term:
            dates.append(add_months(start_date, term))
        else:
            dates.append(last_day_of_month(add_months(start_date, i)))
    return dates

def calc_daily_interest(balance, annual_rate, days):
    """Расчёт процентов за фактическое количество дней."""
    if days <= 0 or balance <= 0:
        return Decimal('0')
    daily_rate = Decimal(str(annual_rate)) / Decimal('100') / Decimal('365')
    return (Decimal(str(balance)) * daily_rate * Decimal(str(days))).quantize(Decimal('0.01'))

def calc_annuity_schedule(amount, rate, term, start_date):
    monthly_rate = Decimal(str(rate)) / Decimal('100') / Decimal('12')
    amt = Decimal(str(amount))
    if monthly_rate > 0:
        annuity = amt * monthly_rate * (1 + monthly_rate) ** term / ((1 + monthly_rate) ** term - 1)
    else:
        annuity = amt / term
    annuity = annuity.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    schedule = []
    balance = amt
    pay_dates = calc_payment_dates(start_date, term)
    for i in range(1, term + 1):
        payment_date = pay_dates[i - 1]
        interest = (balance * monthly_rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if i == term:
            principal = balance
            payment = principal + interest
        else:
            principal = annuity - interest
            if principal < 0:
                principal = Decimal('0')
            payment = annuity
        balance = balance - principal
        if balance < 0:
            balance = Decimal('0')
        schedule.append({
            'payment_no': i, 'payment_date': payment_date.isoformat(),
            'payment_amount': float(payment), 'principal_amount': float(principal),
            'interest_amount': float(interest), 'balance_after': float(balance),
        })
    return schedule, float(annuity)

def calc_end_of_term_schedule(amount, rate, term, start_date):
    amt = Decimal(str(amount))
    schedule = []
    balance = amt
    pay_dates = calc_payment_dates(start_date, term)
    for i in range(1, term + 1):
        payment_date = pay_dates[i - 1]
        prev_date = pay_dates[i - 2] if i > 1 else start_date
        days_in_period = (payment_date - prev_date).days
        interest = (balance * Decimal(str(rate)) / Decimal('100') * Decimal(str(days_in_period)) / Decimal('360')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if i == term:
            principal = balance
            payment = principal + interest
            balance = Decimal('0')
        else:
            principal = Decimal('0')
            payment = interest
        schedule.append({
            'payment_no': i, 'payment_date': payment_date.isoformat(),
            'payment_amount': float(payment), 'principal_amount': float(principal),
            'interest_amount': float(interest), 'balance_after': float(balance),
        })
    return schedule, float(schedule[0]['payment_amount']) if schedule else 0

def build_savings_boundaries(start_date, term):
    close_date = add_months(start_date, term)
    boundaries = [start_date]
    eom = last_day_of_month(start_date)
    while eom < close_date:
        if eom > start_date:
            boundaries.append(eom)
        eom = last_day_of_month(eom + timedelta(days=1))
    if boundaries[-1] != close_date:
        boundaries.append(close_date)
    return boundaries, close_date

def calc_savings_schedule(amount, rate, term, start_date, payout_type):
    amt = Decimal(str(amount))
    schedule = []
    cumulative = Decimal('0')
    boundaries, close_date = build_savings_boundaries(start_date, term)
    for i in range(len(boundaries) - 1):
        period_start = boundaries[i]
        period_end = boundaries[i + 1]
        actual_days = (period_end - period_start).days
        interest = (amt * Decimal(str(rate)) / Decimal('100') * Decimal(str(actual_days)) / Decimal('365')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        cumulative += interest
        balance_after = float(amt + cumulative) if payout_type == 'end_of_term' else float(amt)
        schedule.append({
            'period_no': i + 1, 'period_start': period_start.isoformat(),
            'period_end': period_end.isoformat(), 'interest_amount': float(interest),
            'cumulative_interest': float(cumulative), 'balance_after': balance_after,
        })
    return schedule

def refresh_loan_overdue_status(cur, lid):
    cur.execute("SELECT status FROM loans WHERE id=%s" % lid)
    row = cur.fetchone()
    if not row or row[0] == 'closed':
        return
    
    cur.execute("""
        SELECT COUNT(*) FROM loan_schedule
        WHERE loan_id=%s AND status IN ('pending', 'overdue', 'partial')
          AND payment_date < CURRENT_DATE
    """ % lid)
    has_overdue = cur.fetchone()[0] > 0
    
    if has_overdue:
        cur.execute("UPDATE loans SET status='overdue', updated_at=NOW() WHERE id=%s AND status='active'" % lid)
        cur.execute("""
            UPDATE loan_schedule SET status='overdue', overdue_days=(CURRENT_DATE - payment_date)
            WHERE loan_id=%s AND status IN ('pending', 'partial') AND payment_date < CURRENT_DATE
        """ % lid)
    else:
        cur.execute("UPDATE loans SET status='active', updated_at=NOW() WHERE id=%s AND status='overdue'" % lid)
        cur.execute("UPDATE loan_schedule SET overdue_days=0 WHERE loan_id=%s AND status='overdue'" % lid)
        cur.execute("UPDATE loan_schedule SET status='pending' WHERE loan_id=%s AND status='overdue'" % lid)

PENALTY_DAILY_RATE = Decimal('0.000547')

def accrue_loan_penalties_until(cur, lid, target_date):
    """Доначисляет пени по всем просроченным периодам займа до указанной даты (включительно).
    Использует те же правила что cron-accrue: 0.0547% в день от непогашенного ОД периода.
    Не уменьшает существующее значение penalty_amount — только увеличивает.
    Учитывает кредитные каникулы (пропускает периоды и дни внутри каникул)."""
    cur.execute("SELECT status, holiday_start, holiday_end FROM loans WHERE id=%s" % lid)
    lrow = cur.fetchone()
    if not lrow:
        return Decimal('0')
    l_status = lrow[0]
    if l_status == 'closed':
        return Decimal('0')
    hol_start = lrow[1]
    hol_end = lrow[2]
    tgt = target_date if hasattr(target_date, 'isoformat') else date.fromisoformat(str(target_date))
    if hol_start and hol_end:
        hs = hol_start if hasattr(hol_start, 'isoformat') else date.fromisoformat(str(hol_start))
        he = hol_end if hasattr(hol_end, 'isoformat') else date.fromisoformat(str(hol_end))
        if hs <= tgt < he:
            return Decimal('0')

    cur.execute("""
        SELECT id, payment_date, principal_amount, interest_amount, COALESCE(paid_amount,0), COALESCE(penalty_amount,0), status
        FROM loan_schedule
        WHERE loan_id=%s
          AND payment_date < '%s'
          AND status IN ('pending','partial','overdue')
    """ % (lid, tgt.isoformat()))
    rows = cur.fetchall()
    total_added = Decimal('0')
    for r in rows:
        sid = r[0]
        sch_date = r[1] if hasattr(r[1], 'isoformat') else date.fromisoformat(str(r[1]))
        principal = Decimal(str(r[2]))
        interest = Decimal(str(r[3]))
        paid = Decimal(str(r[4]))
        cur_pen = Decimal(str(r[5]))
        # Пеня не входит в состав "оплаченного" по промежуточным периодам (требуется
        # к уплате только вместе с последним платежом графика) — считаем реально
        # погашенный ОД как paid минус проценты, без учёта cur_pen.
        paid_principal = max(Decimal('0'), paid - interest)
        overdue_principal = principal - min(paid_principal, principal)
        if overdue_principal <= 0:
            continue
        days = (tgt - sch_date).days
        if hol_start and hol_end:
            hs = hol_start if hasattr(hol_start, 'isoformat') else date.fromisoformat(str(hol_start))
            he = hol_end if hasattr(hol_end, 'isoformat') else date.fromisoformat(str(hol_end))
            ov_start = max(sch_date, hs)
            ov_end = min(tgt, he)
            if ov_end > ov_start:
                days -= (ov_end - ov_start).days
        if days <= 0:
            continue
        expected_pen = (overdue_principal * PENALTY_DAILY_RATE * Decimal(days)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if expected_pen > cur_pen:
            diff = expected_pen - cur_pen
            cur.execute("UPDATE loan_schedule SET penalty_amount=%s WHERE id=%s" % (float(expected_pen), sid))
            total_added += diff
    return total_added

def recalc_loan_schedule_statuses(cur, lid):
    # Сбрасываем paid_amount у всех periodов + сбрасываем накопленные пени
    # (будем доначислять их хронологически перед каждым платежом)
    cur.execute("UPDATE loan_schedule SET paid_amount=0, paid_date=NULL, status='pending', payment_id=NULL, penalty_amount=0 WHERE loan_id=%s AND status NOT IN ('holiday', 'holiday_pending')" % lid)
    cur.execute("SELECT MAX(payment_no) FROM loan_schedule WHERE loan_id=%s AND status NOT IN ('holiday', 'holiday_pending')" % lid)
    last_no_row = cur.fetchone()
    last_period_no = last_no_row[0] if last_no_row and last_no_row[0] is not None else None
    cur.execute("SELECT id, payment_date, amount, manual_distribution, principal_part, interest_part, penalty_part FROM loan_payments WHERE loan_id=%s ORDER BY payment_date, id" % lid)
    payments = cur.fetchall()
    for pay in payments:
        pay_id = pay[0]
        pay_date = str(pay[1])
        remaining = Decimal(str(pay[2]))
        is_manual = bool(pay[3])
        manual_pp = Decimal(str(pay[4]))
        manual_ip = Decimal(str(pay[5]))
        manual_pnp = Decimal(str(pay[6]))
        # Доначисляем пени по всем просроченным периодам до даты этого платежа
        try:
            pd_dt = date.fromisoformat(pay_date) if isinstance(pay_date, str) else pay_date
            accrue_loan_penalties_until(cur, lid, pd_dt)
        except Exception:
            pass

        # Пеня требуется к оплате ТОЛЬКО в составе последнего платежа по графику
        # (после окончания срока займа). Промежуточные периоды закрываются статусом
        # 'paid' по факту погашения тела долга и процентов, без учёта пени.
        cur.execute("SELECT COALESCE(SUM(penalty_amount),0) FROM loan_schedule WHERE loan_id=%s AND status NOT IN ('holiday', 'holiday_pending')" % lid)
        loan_total_penalty = Decimal(str(cur.fetchone()[0]))

        if is_manual:
            pay_pp = manual_pp
            pay_ip = manual_ip
            pay_pnp = manual_pnp
            total_manual = pay_pp + pay_ip + pay_pnp
            cur.execute("""
                SELECT id, payment_no, principal_amount, interest_amount, penalty_amount, paid_amount, payment_date
                FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial')
                AND status NOT IN ('holiday', 'holiday_pending')
                ORDER BY payment_no, id
            """ % lid)
            unpaid_rows = cur.fetchall()
            dist_remaining = total_manual
            covered_one_future = False
            pay_ym_manual = pay_date[:7]
            for row in unpaid_rows:
                if dist_remaining <= Decimal('0.005'):
                    break
                sid = row[0]
                row_no = row[1]
                sp = Decimal(str(row[2]))
                si = Decimal(str(row[3]))
                spa = Decimal(str(row[5]))
                sch_date = str(row[6])
                is_future = sch_date > pay_date
                # Период того же календарного месяца, что и платёж (даже если формальный
                # срок периода ещё не наступил — напр. срок 31.12, а платёж 26.12) — это
                # обычный текущий период, а не «будущий», иначе платёж, чуть-чуть не
                # дотянувший до полной суммы периода (напр. из-за банковской комиссии),
                # полностью отбрасывается вместо частичного зачёта.
                is_current_month_manual = sch_date[:7] == pay_ym_manual
                if is_future and not is_current_month_manual:
                    break
                if is_future and is_current_month_manual and covered_one_future:
                    break
                is_last_period = (last_period_no is not None and row_no == last_period_no)
                eff_penalty = loan_total_penalty if is_last_period else Decimal('0')
                need_total_for_row = sp + si + eff_penalty - spa
                if need_total_for_row <= Decimal('0.005'):
                    if is_future:
                        covered_one_future = True
                    continue
                # Будущий период (другого месяца) закрываем только при полном покрытии,
                # иначе остаток идёт на основной долг текущего периода, а не «зависает».
                # Период ТЕКУЩЕГО месяца принимаем частично, даже если денег не хватает.
                if is_future and not is_current_month_manual and dist_remaining < need_total_for_row - Decimal('0.005'):
                    break
                take_total = min(dist_remaining, need_total_for_row)
                dist_remaining -= take_total
                total_item = sp + si + eff_penalty
                new_paid = spa + take_total
                ns = 'paid' if new_paid >= total_item else 'partial'
                cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='%s', payment_id=%s WHERE id=%s" % (float(new_paid), pay_date, ns, pay_id, sid))
                if is_future:
                    covered_one_future = True

            # Если после разнесения по периодам остались неразнесённые деньги (например,
            # ручной платёж перекрыл все текущие/просроченные периоды с запасом) — остаток
            # уходит в счёт основного долга, а не «теряется» безучётно.
            if dist_remaining > Decimal('0.005'):
                pay_pp += dist_remaining
                dist_remaining = Decimal('0')
        else:
            pay_pp = Decimal('0')
            pay_ip = Decimal('0')
            pay_pnp = Decimal('0')
            cur.execute("""
                SELECT id, payment_no, principal_amount, interest_amount, penalty_amount, paid_amount, payment_date
                FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial')
                AND status NOT IN ('holiday', 'holiday_pending')
                ORDER BY payment_no, id
            """ % lid)
            unpaid_rows = cur.fetchall()

            pay_date_str = str(pay_date)
            pay_ym = pay_date_str[:7]

            # Пока по займу есть просроченный (незакрытый на дату этого платежа) период,
            # платёж по БУДУЩИМ периодам уходит ТОЛЬКО на проценты. Считаем ДИНАМИЧЕСКИ:
            # если просроченные периоды закрываются в рамках этого же платежа, блокировка
            # снимается для последующих периодов того же платежа.
            unresolved_overdue_count = sum(1 for r in unpaid_rows if str(r[6]) < pay_date_str)

            covered_one_future_recalc = False
            for row in unpaid_rows:
                if remaining <= Decimal('0.005'):
                    break
                sid = row[0]
                row_no = row[1]
                sp = Decimal(str(row[2]))
                si = Decimal(str(row[3]))
                spa = Decimal(str(row[5]))
                sch_date = str(row[6])

                is_future = sch_date > pay_date_str
                is_current_month = sch_date[:7] == pay_ym
                # Период того же месяца доступен для закрытия переплатой только если на
                # данный момент (после уже обработанных в этом цикле периодов) НЕТ
                # непогашенной просрочки — проверяем ДИНАМИЧЕСКИ.
                if is_future and (not is_current_month or unresolved_overdue_count > 0):
                    break
                if is_future and covered_one_future_recalc:
                    break

                is_last_period = (last_period_no is not None and row_no == last_period_no)
                eff_penalty = loan_total_penalty if is_last_period else Decimal('0')

                already_i = min(spa, si)
                already_pn = min(spa - si, eff_penalty) if spa > si else Decimal('0')
                already_pp = spa - already_i - already_pn if spa > already_i + already_pn else Decimal('0')

                need_i = si - already_i
                need_pn = eff_penalty - already_pn
                # Блокируем погашение ОД только для БУДУЩИХ периодов, пока остаются
                # непогашенные просроченные периоды. Сам просроченный/текущий период,
                # который сейчас закрываем, должен гасить ОД как обычно.
                is_overdue_period = sch_date < pay_date_str
                need_pp = Decimal('0') if (is_future and unresolved_overdue_count > 0) else (sp - already_pp)
                need_total = need_i + need_pn + need_pp

                if need_total <= Decimal('0.005'):
                    if is_future:
                        covered_one_future_recalc = True
                    if is_overdue_period:
                        unresolved_overdue_count -= 1
                    continue

                # Будущий период (другого календарного месяца), который платёж не может
                # покрыть ПОЛНОСТЬЮ: по ст. 319 ГК РФ деньги должны в первую очередь
                # гасить начисленные проценты (и пеню), а не сразу основной долг.
                # Засчитываем частично — проценты, затем пеня, ОД не трогаем — и на этом
                # периоде останавливаемся. ВАЖНО: период ТЕКУЩЕГО месяца (is_current_month)
                # сюда не подпадает — это не «будущий» в смысле ст.319, а обычный текущий
                # период, который должен гасить ОД как всегда, иначе излишек «зависает»
                # без привязки к периоду и период остаётся просроченным, хотя деньги внесены.
                if is_future and not is_current_month and remaining < need_total - Decimal('0.005'):
                    take_partial = remaining
                    item_i_partial = min(take_partial, need_i)
                    after_i_partial = take_partial - item_i_partial
                    item_pn_partial = min(after_i_partial, need_pn)
                    remaining -= (item_i_partial + item_pn_partial)
                    pay_ip += item_i_partial
                    pay_pnp += item_pn_partial
                    if item_i_partial + item_pn_partial > Decimal('0.005'):
                        new_paid_partial = spa + item_i_partial + item_pn_partial
                        cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='partial', payment_id=%s WHERE id=%s" % (float(new_paid_partial), pay_date, pay_id, sid))
                    break

                take_total = min(remaining, need_total)
                item_i = min(take_total, need_i)
                after_i = take_total - item_i
                item_pn = min(after_i, need_pn)
                item_pp = after_i - item_pn
                remaining -= take_total

                pay_ip += item_i
                pay_pnp += item_pn
                pay_pp += item_pp

                total_item = sp + si + eff_penalty
                new_paid = spa + item_i + item_pn + item_pp
                ns = 'paid' if new_paid >= total_item else 'partial'
                cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='%s', payment_id=%s WHERE id=%s" % (float(new_paid), pay_date, ns, pay_id, sid))

                if is_overdue_period and ns == 'paid':
                    unresolved_overdue_count -= 1

                if is_future:
                    covered_one_future_recalc = True

            if remaining > Decimal('0.005'):
                # Проверяем АКТУАЛЬНОЕ наличие просрочки после разнесения по периодам
                # (просрочка могла быть закрыта в цикле выше), а не по флагу ДО платежа.
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND payment_date < '%s' AND status NOT IN ('paid', 'holiday', 'holiday_pending')" % (lid, pay_date_str))
                still_has_overdue = cur.fetchone()[0] > 0
                if still_has_overdue:
                    pay_ip += remaining
                else:
                    pay_pp += remaining
                remaining = Decimal('0')

            cur.execute("UPDATE loan_payments SET principal_part=%s, interest_part=%s, penalty_part=%s WHERE id=%s" % (
                float(pay_pp), float(pay_ip), float(pay_pnp), pay_id))

    cur.execute("SELECT amount FROM loans WHERE id=%s" % lid)
    orig_amount = Decimal(str(cur.fetchone()[0]))
    cur.execute("SELECT COALESCE(SUM(principal_part),0) FROM loan_payments WHERE loan_id=%s" % lid)
    total_paid_principal = Decimal(str(cur.fetchone()[0]))
    real_balance = orig_amount - total_paid_principal
    if real_balance < 0:
        real_balance = Decimal('0')
    cur.execute("UPDATE loans SET balance=%s, updated_at=NOW() WHERE id=%s" % (float(real_balance), lid))

    refresh_loan_overdue_status(cur, lid)
    try:
        accrue_loan_penalties_until(cur, lid, date.today())
    except Exception:
        pass

def esc(val):
    return str(val).replace("'", "''") if val else ''

def audit_log(cur, staff, action, entity, entity_id=None, entity_label='', details='', ip=''):
    uid = staff.get('user_id') if staff else None
    uname = esc(staff.get('name', '')) if staff else ''
    urole = staff.get('role', '') if staff else ''
    cur.execute("INSERT INTO audit_log (user_id, user_name, user_role, action, entity, entity_id, entity_label, details, ip) VALUES (%s, '%s', '%s', '%s', '%s', %s, '%s', '%s', '%s')" % (
        uid or 'NULL', uname, urole, esc(action), esc(entity),
        entity_id or 'NULL', esc(entity_label), esc(details), esc(ip)
    ))

def handle_members(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        member_id = params.get('id')
        if member_id:
            return query_one(cur, "SELECT * FROM members WHERE id = %s" % member_id)
        return query_rows(cur, """
            SELECT m.id, m.member_no, m.member_type,
                   CASE WHEN m.member_type = 'FL' THEN CONCAT(m.last_name, ' ', m.first_name, ' ', m.middle_name)
                        ELSE m.company_name END as name,
                   m.inn, m.phone, m.email, m.status, m.created_at,
                   (SELECT COUNT(*) FROM loans l WHERE l.member_id = m.id AND l.status != 'closed') as active_loans,
                   (SELECT COUNT(*) FROM savings s WHERE s.member_id = m.id AND s.status = 'active') as active_savings
            FROM members m WHERE m.status != 'deleted' ORDER BY m.created_at DESC
        """)

    elif method == 'POST':
        mt = body.get('member_type', 'FL')
        cur.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM members")
        next_id = cur.fetchone()[0]
        member_no = 'П-%06d' % next_id

        if mt == 'FL':
            cur.execute("""
                INSERT INTO members (member_no, member_type, last_name, first_name, middle_name,
                    birth_date, birth_place, inn, passport_series, passport_number,
                    passport_dept_code, passport_issue_date, passport_issued_by,
                    registration_address, phone, email, telegram, bank_bik, bank_account,
                    marital_status, spouse_fio, spouse_phone, extra_phone, extra_contact_fio)
                VALUES ('%s', 'FL', '%s', '%s', '%s', %s, '%s', '%s', '%s', '%s', '%s', %s, '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s')
                RETURNING id, member_no
            """ % (
                member_no, esc(body.get('last_name')), esc(body.get('first_name')), esc(body.get('middle_name')),
                ("'%s'" % body['birth_date']) if body.get('birth_date') else 'NULL',
                esc(body.get('birth_place')), esc(body.get('inn')),
                esc(body.get('passport_series')), esc(body.get('passport_number')),
                esc(body.get('passport_dept_code')),
                ("'%s'" % body['passport_issue_date']) if body.get('passport_issue_date') else 'NULL',
                esc(body.get('passport_issued_by')), esc(body.get('registration_address')),
                esc(body.get('phone')), esc(body.get('email')), esc(body.get('telegram')),
                esc(body.get('bank_bik')), esc(body.get('bank_account')),
                esc(body.get('marital_status')), esc(body.get('spouse_fio')),
                esc(body.get('spouse_phone')), esc(body.get('extra_phone')), esc(body.get('extra_contact_fio')),
            ))
        else:
            cur.execute("""
                INSERT INTO members (member_no, member_type, inn, company_name, director_fio,
                    director_phone, contact_person_fio, contact_person_phone, bank_bik, bank_account)
                VALUES ('%s', 'UL', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s')
                RETURNING id, member_no
            """ % (
                member_no, esc(body.get('inn')), esc(body.get('company_name')),
                esc(body.get('director_fio')), esc(body.get('director_phone')),
                esc(body.get('contact_person_fio')), esc(body.get('contact_person_phone')),
                esc(body.get('bank_bik')), esc(body.get('bank_account')),
            ))
        result = cur.fetchone()
        label = body.get('last_name', body.get('company_name', ''))
        audit_log(cur, staff, 'create', 'member', result[0], '%s %s' % (result[1], label), '', ip)
        conn.commit()
        return {'id': result[0], 'member_no': result[1]}

    elif method == 'PUT':
        member_id = body.get('id')
        updates = []
        for f in ['last_name','first_name','middle_name','birth_place','inn','passport_series','passport_number',
                   'passport_dept_code','passport_issued_by','registration_address','phone','email','telegram',
                   'bank_bik','bank_account','marital_status','spouse_fio','spouse_phone','extra_phone',
                   'extra_contact_fio','company_name','director_fio','director_phone','contact_person_fio',
                   'contact_person_phone','status']:
            if f in body:
                updates.append("%s = '%s'" % (f, esc(body[f])))
        for f in ['birth_date','passport_issue_date']:
            if f in body and body[f]:
                updates.append("%s = '%s'" % (f, body[f]))
        if updates:
            updates.append("updated_at = NOW()")
            cur.execute("UPDATE members SET %s WHERE id = %s" % (', '.join(updates), member_id))
            changed = [f for f in body if f not in ('id', 'entity')]
            audit_log(cur, staff, 'update', 'member', member_id, '', ', '.join(changed), ip)
            conn.commit()
        return {'success': True}

    elif method == 'DELETE':
        member_id = params.get('id')
        cur.execute("SELECT member_no, CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',middle_name) ELSE company_name END as name FROM members WHERE id=%s" % member_id)
        mem = cur.fetchone()
        if not mem:
            return {'error': 'Пайщик не найден'}
        member_no, member_name = mem[0], mem[1]
        cur.execute("SELECT COUNT(*) FROM loans WHERE member_id=%s AND status='active'" % member_id)
        if cur.fetchone()[0] > 0:
            return {'error': 'Нельзя удалить пайщика с активными займами'}
        cur.execute("SELECT COUNT(*) FROM savings WHERE member_id=%s AND status='active'" % member_id)
        if cur.fetchone()[0] > 0:
            return {'error': 'Нельзя удалить пайщика с активными сбережениями'}
        cur.execute("SELECT COUNT(*) FROM share_accounts WHERE member_id=%s AND status='active'" % member_id)
        if cur.fetchone()[0] > 0:
            return {'error': 'Нельзя удалить пайщика с активными паевыми счетами'}
        cur.execute("DELETE FROM users WHERE member_id=%s" % member_id)
        cur.execute("DELETE FROM members WHERE id=%s" % member_id)
        audit_log(cur, staff, 'delete', 'member', member_id, member_no, member_name, ip)
        conn.commit()
        return {'success': True}

def preview_early_repayment(cur, loan_id, payment_date, repayment_type, amount=None):
    """Run the real payment engine, read its result, then undo every write."""
    if repayment_type not in ('reduce_payment', 'reduce_term'):
        raise ValueError('Выберите: уменьшить платёж или сократить срок')
    payment_date = date.fromisoformat(str(payment_date))
    cur.execute("SELECT balance,rate,start_date,monthly_payment,end_date,term_months,status FROM loans WHERE id=%s FOR UPDATE", (loan_id,))
    loan = cur.fetchone()
    if not loan:
        raise ValueError('Договор займа не найден')
    balance, rate, start_date, old_monthly, old_end, old_term, status = loan
    if status == 'closed' or Decimal(str(balance)) <= 0:
        raise ValueError('Договор займа закрыт')
    cur.execute("SELECT COALESCE(SUM(GREATEST(interest_amount-COALESCE(paid_amount,0),0)),0) FROM loan_schedule WHERE loan_id=%s AND status NOT IN ('paid','holiday','holiday_pending')", (loan_id,))
    unpaid_interest = Decimal(str(cur.fetchone()[0]))
    full_repayment = amount is None
    interest_basis = 'actual_days' if full_repayment else 'schedule'
    cur.execute("SAVEPOINT early_repayment_preview")
    try:
        if amount is None:
            days = max(0, (payment_date - start_date).days)
            ceiling = (Decimal(str(balance)) + unpaid_interest +
                       Decimal(str(balance)) * Decimal(str(rate)) / 100 * Decimal(days + 365) / 365 + 1)
            probe = post_loan_payment(cur, loan_id, ceiling, payment_date,
                                      early_strategy=repayment_type, interest_basis=interest_basis)
            if probe['new_balance'] > 0.005:
                raise ValueError('Не удалось определить сумму полного погашения')
            amount = (ceiling - Decimal(str(probe['unapplied']))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            cur.execute("ROLLBACK TO SAVEPOINT early_repayment_preview")
        amount = Decimal(str(amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if amount <= 0:
            raise ValueError('Сумма платежа должна быть больше нуля')
        result = post_loan_payment(cur, loan_id, amount, payment_date,
                                   early_strategy=repayment_type, interest_basis=interest_basis)
        if result['unapplied'] > 0.005:
            raise ValueError('Сумма досрочного погашения превышает общую задолженность')
        cur.execute("SELECT monthly_payment,end_date,term_months FROM loans WHERE id=%s", (loan_id,))
        new_monthly, new_end, new_term = cur.fetchone()
        cur.execute("""SELECT payment_date,payment_amount FROM loan_schedule
            WHERE loan_id=%s AND payment_date>%s AND status IN ('pending','partial','overdue')
            ORDER BY payment_no,id LIMIT 1""", (loan_id, payment_date))
        next_row = cur.fetchone()
        return {
            'amount': float(amount), 'payment_date': payment_date.isoformat(),
            'repayment_type': repayment_type, 'is_full': result['new_balance'] <= 0.005,
            'principal_part': result['principal_part'], 'interest_part': result['interest_part'],
            'penalty_part': result['penalty_part'], 'new_balance': result['new_balance'],
            'old_monthly': float(old_monthly), 'new_monthly': float(new_monthly),
            'old_end_date': old_end.isoformat(), 'new_end_date': new_end.isoformat(),
            'old_term': old_term, 'new_term': new_term,
            'next_payment_date': next_row[0].isoformat() if next_row else None,
            'next_payment_amount': float(next_row[1]) if next_row else None,
        }
    finally:
        cur.execute("ROLLBACK TO SAVEPOINT early_repayment_preview")
        cur.execute("RELEASE SAVEPOINT early_repayment_preview")


def handle_loans(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        action = params.get('action', 'list')
        if action in ('check_status', 'reconciliation_report'):
            return {'error': 'Эта служебная функция удалена', '_status': 410}
        if action == 'detail':
            loan = query_one(cur, "SELECT * FROM loans WHERE id = %s" % params['id'])
            if not loan:
                return None
            cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % loan['member_id'])
            nr = cur.fetchone()
            loan['member_name'] = nr[0] if nr else ''
            if staff and staff.get('role') in ('admin', 'manager'):
                cur.execute("SELECT registration_address FROM members WHERE id=%s", (loan['member_id'],))
                address_row = cur.fetchone()
                loan['member_registration_address'] = address_row[0] if address_row else None
            if loan.get('org_id'):
                org_row = query_one(cur, "SELECT name, short_name FROM organizations WHERE id=%s" % loan['org_id'])
                loan['org_name'] = org_row['name'] if org_row else ''
                loan['org_short_name'] = org_row['short_name'] if org_row else ''
            cur.execute("SELECT loan_uid FROM loan_bki_fields WHERE loan_id=%s AND org_id=%s",
                        (loan['id'], loan.get('org_id')))
            manual_row = cur.fetchone()
            uid, uid_basis = authoritative_borrower_uid(
                cur, loan.get('org_id'), loan['id'], loan.get('contract_no'),
                manual_row[0] if manual_row else None)
            loan['nbki_uid'] = uid
            loan['nbki_acceptance_basis'] = 'nbki_file_uid' if uid_basis == 'nbki_file' else (
                'manual_entry' if uid_basis == 'crm_manual' else 'no_uid')
            cur.execute("""SELECT psk_percent,psk_amount,calculated_on,principal,annual_rate,
                term_months,schedule_type,verification_status,verification_note,calculated_at
                FROM loan_psk_calculations WHERE loan_id=%s""", (loan['id'],))
            psk_row = cur.fetchone()
            loan['psk_calculation'] = (dict(zip(('percent','amount','calculated_on','principal',
                'annual_rate','term_months','schedule_type','status','note','calculated_at'),
                (serialize(value) for value in psk_row))) if psk_row else None)
            cur.execute("""SELECT purpose,basis,note,confirmed_at FROM nbki_loan_purpose_confirmations
                WHERE loan_id=%s AND org_id=%s""", (loan['id'], loan.get('org_id')))
            purpose_row = cur.fetchone()
            loan['nbki_purpose_confirmation'] = (dict(zip(('purpose','basis','note','confirmed_at'),
                (serialize(value) for value in purpose_row))) if purpose_row else None)
            cur.execute("""SELECT deal_code,kind_code,purpose_code,valid_from,basis
                FROM nbki_loan_terms_versions WHERE loan_id=%s
                  AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())
                ORDER BY valid_from DESC,id DESC LIMIT 1""", (loan['id'],))
            nbki_terms_row = cur.fetchone()
            loan['nbki_terms'] = (dict(zip(('deal_code','kind_code','purpose_code',
                'valid_from','basis'), (serialize(value) for value in nbki_terms_row)))
                if nbki_terms_row else None)
            if staff and staff.get('role') in ('admin', 'manager'):
                loan['nbki_1c_facts'] = get_loan_facts(cur, loan['id'], loan.get('org_id'))
            loan['schedule'] = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % params['id'])
            loan['payments'] = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s ORDER BY payment_date" % params['id'])
            return loan
        elif action == 'check_status':
            loan_number = params.get('loan_number')
            if not loan_number:
                return {'error': 'Не указан номер договора'}
            cur.execute("SELECT id FROM loans WHERE contract_no = '%s'" % esc(loan_number))
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            lid = lr[0]
            
            cur.execute("SELECT payment_no, payment_date, principal_amount, interest_amount, penalty_amount, COALESCE(paid_amount,0) as paid_amount, status, paid_date FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % lid)
            schedule = [{'payment_no': r[0], 'payment_date': str(r[1]), 'principal': float(r[2]), 'interest': float(r[3]), 'penalty': float(r[4]), 'paid_amount': float(r[5]), 'status': r[6], 'paid_date': str(r[7]) if r[7] else None} for r in cur.fetchall()]
            
            cur.execute("SELECT payment_date, amount, principal_part, interest_part, penalty_part FROM loan_payments WHERE loan_id=%s ORDER BY payment_date" % lid)
            payments = [{'payment_date': str(r[0]), 'amount': float(r[1]), 'principal': float(r[2]), 'interest': float(r[3]), 'penalty': float(r[4])} for r in cur.fetchall()]
            
            total_paid_from_schedule = sum(s['paid_amount'] for s in schedule)
            total_paid_from_payments = sum(p['amount'] for p in payments)
            
            last_paid = [s for s in schedule if s['status'] == 'paid']
            last_paid_period = last_paid[-1]['payment_date'] if last_paid else None
            
            return {
                'loan_id': lid,
                'loan_number': loan_number,
                'schedule': schedule,
                'payments': payments,
                'total_paid_from_schedule': total_paid_from_schedule,
                'total_paid_from_payments': total_paid_from_payments,
                'last_paid_period': last_paid_period,
                'stats': {
                    'paid': len([s for s in schedule if s['status'] == 'paid']),
                    'partial': len([s for s in schedule if s['status'] == 'partial']),
                    'pending': len([s for s in schedule if s['status'] == 'pending']),
                    'overdue': len([s for s in schedule if s['status'] == 'overdue'])
                }
            }
        elif action == 'reconciliation_report':
            lid = params.get('id')
            if not lid:
                return {'error': 'Не указан id договора'}
            loan = query_one(cur, "SELECT * FROM loans WHERE id=%s" % lid)
            if not loan:
                return {'error': 'Договор не найден'}
            cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % loan['member_id'])
            nr = cur.fetchone()
            loan['member_name'] = nr[0] if nr else ''

            # Отчёт читает данные напрямую из БД без собственных расчётов.
            # Каждый период получает платёж через payment_id (проставляется при внесении платежа и recalc).
            cur.execute("""
                SELECT ls.id, ls.payment_no, ls.payment_date, ls.payment_amount,
                       ls.principal_amount, ls.interest_amount,
                       COALESCE(ls.penalty_amount,0) as penalty_amount,
                       COALESCE(ls.paid_amount,0) as paid_amount,
                       ls.status, ls.paid_date, ls.payment_id,
                       lp.amount as pay_amount,
                       lp.principal_part, lp.interest_part,
                       COALESCE(lp.penalty_part,0) as penalty_part,
                       lp.payment_type, lp.payment_date as pay_fact_date
                FROM loan_schedule ls
                LEFT JOIN loan_payments lp ON lp.id = ls.payment_id
                WHERE ls.loan_id=%s
                ORDER BY ls.payment_no, ls.id
            """ % lid)
            schedule_rows = cur.fetchall()

            cur.execute("SELECT COALESCE(SUM(amount),0) FROM loan_payments WHERE loan_id=%s" % lid)
            total_paid_row = cur.fetchone()

            schedule_list = []
            for r in schedule_rows:
                (sch_id, pno, pdate, pamt, princ, inter, penal, paid, status, paid_date,
                 pay_id, pay_amt, pay_pp, pay_ip, pay_pnp, pay_type, pay_fact_date) = r
                plan_total = float(Decimal(str(princ)) + Decimal(str(inter)) + Decimal(str(penal)))
                payments = []
                if pay_id and paid > 0:
                    payments.append({
                        'payment_id': pay_id,
                        'fact_date': str(pay_fact_date) if pay_fact_date else str(paid_date),
                        'amount': float(paid),
                        'fact_amount': float(pay_amt) if pay_amt else float(paid),
                        'principal': float(pay_pp) if pay_pp else 0.0,
                        'interest': float(pay_ip) if pay_ip else 0.0,
                        'penalty': float(pay_pnp) if pay_pnp else 0.0,
                        'payment_type': pay_type or 'regular',
                    })
                schedule_list.append({
                    'id': sch_id,
                    'payment_no': pno,
                    'plan_date': str(pdate),
                    'plan_amount': float(pamt),
                    'plan_principal': float(princ),
                    'plan_interest': float(inter),
                    'plan_penalty': float(penal),
                    'plan_total': round(plan_total, 2),
                    'paid_amount': float(paid),
                    'status': status,
                    'paid_date': str(paid_date) if paid_date else None,
                    'payments': payments,
                })

            total_plan = sum(s['plan_total'] for s in schedule_list)
            total_paid = float(total_paid_row[0]) if total_paid_row else 0.0
            total_overdue = sum(s['plan_total'] - s['paid_amount'] for s in schedule_list if s['status'] in ('overdue', 'partial') and s['plan_date'] < date.today().isoformat())

            return {
                'loan': {
                    'id': loan['id'],
                    'contract_no': loan['contract_no'],
                    'member_name': loan['member_name'],
                    'amount': float(loan['amount']),
                    'rate': float(loan['rate']),
                    'term_months': loan['term_months'],
                    'start_date': str(loan['start_date']),
                    'end_date': str(loan['end_date']),
                    'status': loan['status'],
                    'balance': float(loan['balance']),
                },
                'schedule': schedule_list,
                'summary': {
                    'total_plan': round(total_plan, 2),
                    'total_paid': round(total_paid, 2),
                    'total_diff': round(total_plan - total_paid, 2),
                    'total_overdue': round(total_overdue, 2),
                    'periods_total': len(schedule_list),
                    'periods_paid': len([s for s in schedule_list if s['status'] == 'paid']),
                    'periods_partial': len([s for s in schedule_list if s['status'] == 'partial']),
                    'periods_overdue': len([s for s in schedule_list if s['status'] == 'overdue']),
                    'periods_pending': len([s for s in schedule_list if s['status'] == 'pending']),
                }
            }
        elif action == 'schedule':
            a, r, t = safe_float(params['amount'], 'сумма'), safe_float(params['rate'], 'ставка'), safe_int(params['term'], 'срок')
            st = params.get('schedule_type', 'annuity')
            sd = date.fromisoformat(params.get('start_date', date.today().isoformat()))
            fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
            schedule, monthly = fn(a, r, t, sd)
            return {'schedule': schedule, 'monthly_payment': monthly}
        else:
            return query_rows(cur, """
                SELECT l.id, l.contract_no, l.amount, l.rate, l.term_months, l.schedule_type,
                       l.start_date, l.end_date, l.monthly_payment, l.balance, l.status,
                       l.org_id, l.holiday_start, l.holiday_months, l.holiday_end,
                       l.bki_enabled,
                       CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                            ELSE m.company_name END as member_name, m.id as member_id,
                       o.name as org_name, o.short_name as org_short_name,
                       lc.collateral_types, lc.pledger_names, lc.descriptions, lc.identifiers,
                       lc.collateral_value_total, lc.collateral_count
                FROM loans l JOIN members m ON m.id=l.member_id
                LEFT JOIN organizations o ON o.id=l.org_id
                LEFT JOIN (
                    SELECT loan_id,
                           STRING_AGG(DISTINCT collateral_type, ', ') as collateral_types,
                           STRING_AGG(pledger_name, '; ') FILTER (WHERE pledger_name IS NOT NULL AND pledger_name != '') as pledger_names,
                           STRING_AGG(description, '; ') FILTER (WHERE description IS NOT NULL AND description != '') as descriptions,
                           STRING_AGG(identifier, ', ') FILTER (WHERE identifier IS NOT NULL AND identifier != '') as identifiers,
                           SUM(collateral_value) as collateral_value_total,
                           COUNT(*) as collateral_count
                    FROM loan_collateral
                    GROUP BY loan_id
                ) lc ON lc.loan_id = l.id
                ORDER BY l.created_at DESC
            """)

    elif method == 'POST':
        action = body.get('action', 'create')
        if action in ('nbki_operation', 'nbki_operation_references', 'nbki_refresh_event'):
            if not staff or staff.get('role') not in ('admin', 'manager'):
                return {'error': 'Недостаточно прав', '_status': 403}
            from nbki_lifecycle import record_operation, references, refresh_event_metadata
            if action == 'nbki_operation_references':
                return references()
            try:
                if action == 'nbki_refresh_event':
                    cur.execute('SELECT org_id FROM nbki_crm_events WHERE id=%s', (int(body['event_id']),))
                    owner = cur.fetchone()
                    if not owner: raise ValueError('Событие не найдено')
                    result = refresh_event_metadata(cur, owner[0], int(body['event_id']))
                    conn.commit()
                    return result
                cur.execute('SELECT org_id FROM loans WHERE id=%s', (int(body['loan_id']),))
                owner = cur.fetchone()
                if not owner: raise ValueError('Договор не найден')
                result = record_operation(cur, owner[0], int(body['loan_id']), body)
                audit_log(cur, staff, 'create', 'nbki_lifecycle', result['operation_id'], '', str(body.get('basis', '')), ip)
                conn.commit()
                return result
            except (ValueError, KeyError, TypeError) as exc:
                conn.rollback()
                return {'error': str(exc), '_status': 400}
        if action == 'set_bki_enabled':
            if not staff or staff.get('role') not in ('admin', 'manager'):
                return {'error': 'Недостаточно прав', '_status': 403}
            loan_id = body.get('loan_id')
            enabled = body.get('enabled')
            if not loan_id or not isinstance(enabled, bool):
                return {'error': 'Укажите договор и состояние переключателя БКИ', '_status': 400}
            try:
                cur.execute('SELECT org_id FROM loans WHERE id=%s', (loan_id,))
                owner = cur.fetchone()
                if not owner: raise ValueError('Договор не найден')
                org_id = owner[0]
            except ValueError as exc:
                return {'error': str(exc), '_status': 409}
            cur.execute("""UPDATE loans SET bki_enabled=%s,updated_at=NOW()
                WHERE id=%s AND org_id=%s RETURNING contract_no""", (enabled,loan_id,org_id))
            row = cur.fetchone()
            if not row:
                return {'error': 'Договор не найден', '_status': 404}
            if not enabled:
                cur.execute("UPDATE nbki_outbox_drafts SET status='excluded' WHERE loan_id=%s AND org_id=%s AND status<>'excluded'", (loan_id,org_id))
            audit_log(cur, staff, 'update', 'loan_bki_participation', loan_id,
                      row[0], 'Участие в выгрузках БКИ: %s' % ('включено' if enabled else 'отключено'), ip)
            conn.commit()
            return {'success': True, 'enabled': enabled}
        removed_actions = {
            'modify', 'update_loan', 'delete_payment',
            'delete_contract', 'delete_all_payments', 'reapply_payments',
            'fix_schedule', 'recalc_statuses', 'rebuild_schedule',
            'set_holiday', 'cancel_holiday', 'end_holiday_early',
        }
        if action in removed_actions:
            return {'error': 'Это действие удалено. Для договора доступны только внесение платежа и досрочное погашение', '_status': 410}
        if action == 'create':
            cn = body['contract_no']
            mid = int(body['member_id'])
            a, r, t = safe_float(body['amount'], 'сумма'), safe_float(body['rate'], 'ставка'), safe_int(body['term_months'], 'срок')
            st = body.get('schedule_type', 'annuity')
            sd = date.fromisoformat(body.get('start_date', date.today().isoformat()))
            ed = add_months(sd, t)
            fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
            schedule, monthly = fn(a, r, t, sd)
            org_id = body.get('org_id')

            cur.execute("""
                INSERT INTO loans (contract_no, member_id, amount, rate, term_months, schedule_type,
                    start_date, end_date, monthly_payment, balance, status, org_id)
                VALUES ('%s', %s, %s, %s, %s, '%s', '%s', '%s', %s, %s, 'active', %s) RETURNING id
            """ % (esc(cn), mid, a, r, t, st, sd.isoformat(), ed.isoformat(), monthly, a, org_id if org_id else 'NULL'))
            lid = cur.fetchone()[0]
            for item in schedule:
                cur.execute("""
                    INSERT INTO loan_schedule (loan_id, payment_no, payment_date, payment_amount,
                        principal_amount, interest_amount, balance_after)
                    VALUES (%s, %s, '%s', %s, %s, %s, %s)
                """ % (lid, item['payment_no'], item['payment_date'], item['payment_amount'],
                       item['principal_amount'], item['interest_amount'], item['balance_after']))
            audit_log(cur, staff, 'create', 'loan', lid, cn, 'Сумма: %s, ставка: %s%%, срок: %s мес.' % (a, r, t), ip)
            conn.commit()
            return {'id': lid, 'schedule': schedule, 'monthly_payment': monthly}

        elif action == 'payment':
            lid = int(body['loan_id'])
            pd = body['payment_date']
            amt = Decimal(str(safe_float(body['amount'], 'сумма')))
            overpay_strategy = body.get('overpay_strategy', '')

            # С 07.10.2026 все новые платежи идут через единый движок. Историю до
            # точки сверки с 1С не переигрываем.
            if date.fromisoformat(str(pd)) >= date(2026, 10, 7):
                forced = body.get('forced_distribution')
                result = post_loan_payment(
                    cur, lid, amt, pd, body.get('description', 'Ручной платёж'),
                    source='manual', forced=forced,
                    event_time_msk=body.get('event_time_msk'))
                audit_log(cur, staff, 'payment', 'loan', lid, str(lid),
                          'Платёж %s; единый движок v2' % amt, ip)
                conn.commit()
                return result

            try:
                accrue_loan_penalties_until(cur, lid, date.fromisoformat(pd) if isinstance(pd, str) else pd)
            except Exception:
                pass

            cur.execute("SELECT balance, rate, schedule_type, term_months, monthly_payment, start_date FROM loans WHERE id = %s" % lid)
            loan_row = cur.fetchone()
            loan_bal = Decimal(str(loan_row[0]))
            l_rate, l_stype = float(loan_row[1]), loan_row[2]
            old_monthly = Decimal(str(loan_row[4]))
            loan_start = loan_row[5]

            cur.execute("""
                SELECT id, principal_amount, interest_amount, penalty_amount, paid_amount, payment_date, payment_no
                FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')
                ORDER BY payment_no, id LIMIT 1
            """ % lid)
            first_row = cur.fetchone()
            
            cur.execute("""
                SELECT COALESCE(SUM(principal_amount + interest_amount + penalty_amount - COALESCE(paid_amount, 0)), 0)
                FROM loan_schedule WHERE loan_id=%s AND status IN ('overdue', 'partial')
            """ % lid)
            total_overdue = Decimal(str(cur.fetchone()[0]))
            
            if first_row:
                f_sid = first_row[0]
                f_sp = Decimal(str(first_row[1]))
                f_si = Decimal(str(first_row[2]))
                f_spn = Decimal(str(first_row[3]))
                f_spa = Decimal(str(first_row[4]))
                f_pay_date = first_row[5]
                f_pay_no = first_row[6]
                first_payment_owed = f_sp + f_si + f_spn - f_spa
                current_owed = max(total_overdue, first_payment_owed)
            else:
                current_owed = loan_bal
                f_pay_date = date.fromisoformat(pd)
                f_pay_no = 0

            overpay_amount = amt - current_owed if amt > current_owed else Decimal('0')
            overpay_threshold = old_monthly * Decimal('0.5')
            is_significant_overpay = overpay_amount > overpay_threshold and amt < loan_bal and total_overdue == 0

            if is_significant_overpay and not overpay_strategy:
                need_i = f_si - min(f_spa, f_si)
                need_pn = f_spn - (min(f_spa - f_si, f_spn) if f_spa > f_si else Decimal('0'))
                total_principal = amt - need_i - need_pn
                if total_principal < 0:
                    total_principal = Decimal('0')
                new_bal_est = loan_bal - total_principal
                if new_bal_est < 0:
                    new_bal_est = Decimal('0')
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')" % lid)
                remaining_periods = cur.fetchone()[0]
                remaining_after = remaining_periods - 1
                f_pay_date_parsed = date.fromisoformat(str(f_pay_date)) if isinstance(f_pay_date, str) else f_pay_date
                options = {}
                if remaining_after >= 1 and float(new_bal_est) > 0:
                    fn = calc_annuity_schedule if l_stype == 'annuity' else calc_end_of_term_schedule
                    sched_rp, monthly_rp = fn(float(new_bal_est), l_rate, remaining_after, f_pay_date_parsed)
                    options['reduce_payment'] = {'new_monthly': monthly_rp, 'new_term': remaining_after, 'description': 'Уменьшить ежемесячный платёж, срок останется прежним'}
                    best_term = remaining_after
                    for t in range(1, remaining_after + 1):
                        _, m = fn(float(new_bal_est), l_rate, t, f_pay_date_parsed)
                        if m <= float(old_monthly) * 1.1:
                            best_term = t
                            break
                    if best_term >= remaining_after:
                        best_term = max(remaining_after - 1, 1)
                    sched_rt, monthly_rt = fn(float(new_bal_est), l_rate, max(best_term, 1), f_pay_date_parsed)
                    options['reduce_term'] = {'new_monthly': monthly_rt, 'new_term': best_term, 'description': 'Сократить срок, платёж останется примерно прежним'}
                return {
                    'needs_choice': True,
                    'overpay_amount': float(overpay_amount),
                    'current_payment': float(current_owed),
                    'total_amount': float(amt),
                    'options': options,
                }

            pp = i_p = pnp = Decimal('0')
            remaining_amt = amt

            is_full_early_repayment = amt >= loan_bal and first_row

            if is_full_early_repayment:
                cur.execute("""
                    SELECT payment_date FROM loan_schedule
                    WHERE loan_id=%s AND status = 'paid'
                    ORDER BY payment_no DESC LIMIT 1
                """ % lid)
                last_paid_row = cur.fetchone()
                if last_paid_row:
                    prev_date = last_paid_row[0]
                    if isinstance(prev_date, str):
                        prev_date = date.fromisoformat(prev_date)
                else:
                    prev_date = loan_start if isinstance(loan_start, date) else date.fromisoformat(str(loan_start))

                pd_date = date.fromisoformat(pd) if isinstance(pd, str) else pd
                days_used = (pd_date - prev_date).days
                if days_used < 0:
                    days_used = 0

                actual_interest = calc_daily_interest(loan_bal, l_rate, days_used)

                spn_first = Decimal(str(first_row[3]))
                spa_first = Decimal(str(first_row[4]))
                if spn_first > 0:
                    need_pn = spn_first - min(spa_first, spn_first)
                    if need_pn > 0 and remaining_amt > 0:
                        take_pn = min(remaining_amt, need_pn)
                        pnp += take_pn
                        remaining_amt -= take_pn

                if remaining_amt > 0 and actual_interest > 0:
                    take_i = min(remaining_amt, actual_interest)
                    i_p += take_i
                    remaining_amt -= take_i

                if remaining_amt > Decimal('0.005'):
                    pp += min(remaining_amt, loan_bal)
                    remaining_amt = Decimal('0')

                sid_first = first_row[0]
                sp_first = Decimal(str(first_row[1]))
                si_first = Decimal(str(first_row[2]))
                total_item = sp_first + si_first + spn_first
                new_paid = spa_first + pp + i_p + pnp
                ns = 'paid' if pp >= loan_bal else 'partial'
                cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='%s' WHERE id=%s" % (
                    float(new_paid), pd, ns, sid_first))

            elif first_row:
                cur.execute("SELECT MAX(payment_no) FROM loan_schedule WHERE loan_id=%s AND status NOT IN ('holiday', 'holiday_pending')" % lid)
                last_no_row = cur.fetchone()
                last_period_no = last_no_row[0] if last_no_row and last_no_row[0] is not None else None
                cur.execute("SELECT COALESCE(SUM(penalty_amount),0) FROM loan_schedule WHERE loan_id=%s AND status NOT IN ('holiday', 'holiday_pending')" % lid)
                loan_total_penalty = Decimal(str(cur.fetchone()[0]))

                cur.execute("""
                    SELECT id, payment_no, principal_amount, interest_amount, penalty_amount, paid_amount, payment_date
                    FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')
                    ORDER BY payment_no, id
                """ % lid)
                unpaid_rows = cur.fetchall()

                # Остаток ОД на момент разнесения (для расчёта процентов от факт. остатка)
                running_bal = loan_bal

                # Пока по займу есть просроченный период — платёж по БУДУЩИМ периодам уходит
                # ТОЛЬКО на проценты, ОД не уменьшается до наверстания графика. Считаем
                # ДИНАМИЧЕСКИ: если все просроченные периоды уже закрыты в рамках ЭТОГО ЖЕ
                # платежа (обрабатываются раньше по порядку), блокировка снимается и для
                # последующих периодов того же платежа.
                unresolved_overdue_count = sum(1 for r in unpaid_rows if str(r[6]) < pd)

                covered_one_future = False
                pd_ym = pd[:7]
                for row in unpaid_rows:
                    if remaining_amt <= Decimal('0.005'):
                        break
                    sid = row[0]
                    row_no = row[1]
                    sp = Decimal(str(row[2]))
                    si = Decimal(str(row[3]))
                    spa = Decimal(str(row[5]))
                    sch_date = str(row[6])

                    is_future = sch_date > pd
                    is_current_month = sch_date[:7] == pd_ym
                    # Период того же месяца доступен для закрытия ПЕРЕПЛАТОЙ только если на
                    # данный момент (после уже обработанных в этом цикле периодов) НЕТ
                    # непогашенной просрочки. Проверяем ДИНАМИЧЕСКИ (unresolved_overdue_count
                    # мог уменьшиться до нуля внутри этого же цикла, например если этим же
                    # платежом только что закрылся просроченный период) — иначе платёж,
                    # полностью гасящий и просрочку, и следующий период, ошибочно уходил бы
                    # весь в досрочное погашение ОД, минуя оплату процентов за период.
                    if is_future and (not is_current_month or unresolved_overdue_count > 0):
                        break
                    if is_future and covered_one_future:
                        break

                    # Пеня требуется к оплате только вместе с последним платежом по графику
                    is_last_period = (last_period_no is not None and row_no == last_period_no)
                    eff_penalty = loan_total_penalty if is_last_period else Decimal('0')

                    # Проценты периода считаем от ФАКТИЧЕСКОГО остатка ОД по месячной ставке
                    # (ставка/12), как построен плановый график. Берём плановый interest_amount
                    # только если остаток ОД совпадает с плановым (клиент платит по графику).
                    cur_sched_date = date.fromisoformat(sch_date) if isinstance(sch_date, str) else sch_date
                    actual_period_interest = (running_bal * Decimal(str(l_rate)) / Decimal('100') / Decimal('12')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

                    already_i = min(spa, actual_period_interest)
                    already_pn = min(spa - actual_period_interest, eff_penalty) if spa > actual_period_interest else Decimal('0')
                    already_pp = spa - already_i - already_pn if spa > already_i + already_pn else Decimal('0')

                    need_i = actual_period_interest - already_i
                    need_pn = eff_penalty - already_pn
                    # Блокируем погашение ОД только для БУДУЩИХ периодов, пока остаются
                    # непогашенные просроченные периоды (чтобы платёж не «убегал» вперёд по
                    # графику). Сам просроченный/текущий период, который сейчас закрываем,
                    # должен гасить ОД как обычно — иначе просрочка никогда не сможет
                    # закрыться, даже при полной оплате. Счётчик unresolved_overdue_count
                    # уменьшается по ходу цикла, как только просроченный период закрывается.
                    is_overdue_period = sch_date < pd
                    need_pp = Decimal('0') if (is_future and unresolved_overdue_count > 0) else (sp - already_pp)
                    need_total = need_i + need_pn + need_pp

                    if need_total <= Decimal('0.005'):
                        if is_future:
                            covered_one_future = True
                        if is_overdue_period:
                            unresolved_overdue_count -= 1
                        continue

                    # Будущий период (другого календарного месяца), который платёж не может
                    # покрыть ПОЛНОСТЬЮ: по ст. 319 ГК РФ деньги должны в первую очередь
                    # гасить начисленные проценты (и пеню), а не «прыгать» сразу в основной
                    # долг. Засчитываем частично — сначала проценты, затем пеня, ОД периода
                    # не трогаем — и на этом периоде останавливаемся. Период ТЕКУЩЕГО месяца
                    # (is_current_month) сюда не подпадает — иначе излишек «зависает» без
                    # привязки к периоду, и период остаётся просроченным, хотя деньги внесены.
                    if is_future and not is_current_month and remaining_amt < need_total - Decimal('0.005'):
                        take_partial = remaining_amt
                        item_i_partial = min(take_partial, need_i)
                        after_i_partial = take_partial - item_i_partial
                        item_pn_partial = min(after_i_partial, need_pn)
                        remaining_amt -= (item_i_partial + item_pn_partial)
                        i_p += item_i_partial
                        pnp += item_pn_partial
                        if item_i_partial + item_pn_partial > Decimal('0.005'):
                            new_paid_partial = spa + item_i_partial + item_pn_partial
                            cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='partial' WHERE id=%s" % (float(new_paid_partial), pd, sid))
                        break

                    take_total = min(remaining_amt, need_total)
                    item_i = min(take_total, need_i)
                    after_i = take_total - item_i
                    item_pn = min(after_i, need_pn)
                    item_pp = after_i - item_pn
                    remaining_amt -= take_total
                    
                    i_p += item_i
                    pnp += item_pn
                    pp += item_pp
                    
                    total_item = sp + actual_period_interest + eff_penalty
                    new_paid = spa + item_i + item_pn + item_pp
                    ns = 'paid' if new_paid >= total_item else 'partial'
                    cur.execute("UPDATE loan_schedule SET paid_amount=%s, paid_date='%s', status='%s' WHERE id=%s" % (float(new_paid), pd, ns, sid))

                    # Уменьшаем остаток ОД на фактически погашенную в этом периоде часть
                    running_bal -= item_pp
                    if running_bal < 0:
                        running_bal = Decimal('0')

                    if is_overdue_period and ns == 'paid':
                        unresolved_overdue_count -= 1

                    if is_future:
                        covered_one_future = True

                if remaining_amt > Decimal('0.005'):
                    # Проверяем АКТУАЛЬНОЕ наличие просрочки после разнесения по периодам
                    # (просрочка могла быть закрыта в цикле выше), а не по флагу ДО платежа.
                    cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND payment_date < '%s' AND status NOT IN ('paid', 'holiday', 'holiday_pending')" % (lid, pd))
                    still_has_overdue = cur.fetchone()[0] > 0
                    if still_has_overdue:
                        i_p += remaining_amt
                    else:
                        pp += remaining_amt
                    remaining_amt = Decimal('0')
            else:
                pp = min(amt, loan_bal)

            cur.execute("""
                INSERT INTO loan_payments (loan_id, payment_date, amount, principal_part, interest_part, penalty_part, payment_type)
                VALUES (%s, '%s', %s, %s, %s, %s, 'regular') RETURNING id
            """ % (lid, pd, float(amt), float(pp), float(i_p), float(pnp)))
            new_pay_id = cur.fetchone()[0]
            # Проставляем payment_id во все периоды, закрытые этим платежом
            cur.execute("UPDATE loan_schedule SET payment_id=%s WHERE loan_id=%s AND paid_date='%s' AND payment_id IS NULL AND status IN ('paid','partial')" % (new_pay_id, lid, pd))

            nb = loan_bal - pp
            if nb < 0: nb = Decimal('0')
            cur.execute("UPDATE loans SET balance=%s, updated_at=NOW() WHERE id=%s" % (float(nb), lid))
            if nb == 0:
                cur.execute("UPDATE loans SET status='closed', updated_at=NOW() WHERE id=%s" % lid)

            recalc_schedule = None
            auto_recalculated = False

            # Пересчёт нужен если была значимая переплата (больше 1 рубля — порог погрешности округления)
            # Мелкие округления (копейки) не должны вызывать пересчёт графика
            # ВАЖНО: f_spa — это ВСЯ сумма, оплаченная по первому периоду (проценты+пеня+ОД),
            # а f_sp — только его основной долг. Нельзя вычитать их напрямую (разные категории),
            # иначе при частично оплаченном периоде (обычная ситуация — проценты обычно больше
            # ОД) результат уходит в минус и любая, даже маленькая, доплата ошибочно
            # распознаётся как крупная переплата. Считаем остаток ОД по периоду корректно:
            # сначала вычитаем из уплаченного проценты и пеню периода, остаток — это уже
            # погашенная часть ОД.
            if first_row:
                f_principal_paid = max(Decimal('0'), f_spa - f_si - f_spn)
                f_principal_owed = f_sp - f_principal_paid
                actual_overpay = pp - f_principal_owed
            else:
                actual_overpay = Decimal('0')
            if actual_overpay < 0:
                actual_overpay = Decimal('0')
            should_recalc = nb > 0 and (overpay_amount > Decimal('1.00') or actual_overpay > Decimal('1.00'))  # fix: порог 1 руб.

            if should_recalc:
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')" % lid)
                remaining_periods = cur.fetchone()[0]
                # Защита от «усыхания» графика: количество оставшихся периодов не может
                # быть меньше (исходный срок минус фактически оплаченные периоды). Иначе
                # при пересчёте график незаметно теряет периоды (напр. если статусы разошлись
                # с реальностью), срок сокращается, а платёж резко вырастает без причины.
                cur.execute("SELECT term_months FROM loans WHERE id=%s" % lid)
                orig_term_row = cur.fetchone()
                orig_term = orig_term_row[0] if orig_term_row and orig_term_row[0] else 0
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status='paid'" % lid)
                paid_count_check = cur.fetchone()[0]
                min_remaining = max(orig_term - paid_count_check, 0)
                if min_remaining > remaining_periods:
                    remaining_periods = min_remaining
                if remaining_periods > 0:
                    # Берём дату последнего оплаченного периода как базу для пересчёта
                    cur.execute("""
                        SELECT payment_date FROM loan_schedule
                        WHERE loan_id=%s AND status='paid'
                        ORDER BY payment_no DESC LIMIT 1
                    """ % lid)
                    last_paid_row = cur.fetchone()
                    if last_paid_row:
                        last_paid_date = last_paid_row[0] if isinstance(last_paid_row[0], date) else date.fromisoformat(str(last_paid_row[0]))
                    else:
                        last_paid_date = date.fromisoformat(pd)
                    cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')" % lid)
                    fn = calc_annuity_schedule if l_stype == 'annuity' else calc_end_of_term_schedule

                    if is_significant_overpay and overpay_strategy == 'reduce_term':
                        best_term = remaining_periods
                        for t in range(1, remaining_periods + 1):
                            _, m = fn(float(nb), l_rate, t, last_paid_date)
                            if m <= float(old_monthly) * 1.1:
                                best_term = t
                                break
                        if best_term >= remaining_periods:
                            best_term = max(remaining_periods - 1, 1)
                        new_sched, new_monthly = fn(float(nb), l_rate, max(best_term, 1), last_paid_date)
                    else:
                        new_sched, new_monthly = fn(float(nb), l_rate, remaining_periods, last_paid_date)
                        if not is_significant_overpay:
                            auto_recalculated = True

                    cur.execute("SELECT MAX(payment_no) FROM loan_schedule WHERE loan_id=%s" % lid)
                    max_no_row = cur.fetchone()
                    max_no = max_no_row[0] if max_no_row and max_no_row[0] else 0
                    for item in new_sched:
                        cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, max_no + item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))
                    ne = date.fromisoformat(new_sched[-1]['payment_date'])
                    new_term = max_no + len(new_sched)
                    cur.execute("UPDATE loans SET monthly_payment=%s, end_date='%s', term_months=%s, updated_at=NOW() WHERE id=%s" % (new_monthly, ne.isoformat(), new_term, lid))
                    recalc_schedule = new_sched

            if nb > 0:
                refresh_loan_overdue_status(cur, lid)

            pay_detail = 'Сумма: %s, ОД: %s, %%: %s' % (float(amt), float(pp), float(i_p))
            if recalc_schedule:
                pay_detail += ', график пересчитан (%s)' % (overpay_strategy if overpay_strategy else 'авто')
            audit_log(cur, staff, 'payment', 'loan', lid, '', pay_detail, ip)
            conn.commit()
            result = {'success': True, 'new_balance': float(nb), 'principal_part': float(pp), 'interest_part': float(i_p), 'penalty_part': float(pnp)}
            if recalc_schedule:
                result['schedule_recalculated'] = True
                result['new_monthly'] = new_monthly
            if auto_recalculated:
                result['auto_recalculated'] = True
            return result

        elif action == 'early_repayment_preview':
            lid = int(body['loan_id'])
            pd = body.get('payment_date', date.today().isoformat())
            rt = body.get('repayment_type', 'reduce_term')
            mode = body.get('mode', 'partial')
            if mode not in ('partial', 'full'):
                raise ValueError('Выберите вид досрочного погашения')
            amount = None if mode == 'full' else Decimal(str(safe_float(body['amount'], 'сумма')))
            return preview_early_repayment(cur, lid, pd, rt, amount)

        elif action == 'early_repayment':
            lid = int(body['loan_id'])
            amt = Decimal(str(safe_float(body['amount'], 'сумма')))
            rt = body.get('repayment_type', 'reduce_term')
            pd = body.get('payment_date', date.today().isoformat())
            if rt not in ('reduce_payment', 'reduce_term'):
                return {'error': 'Выберите: уменьшить платёж или сократить срок'}
            full_repayment = body.get('full_repayment') is True
            if full_repayment:
                current_quote = preview_early_repayment(cur, lid, pd, rt)
                if amt != Decimal(str(current_quote['amount'])):
                    raise ValueError('Сумма полного погашения изменилась. Рассчитайте её повторно')
            expected = body.get('expected_preview')
            if expected:
                current = current_quote if full_repayment else preview_early_repayment(cur, lid, pd, rt, amt)
                fields = ('new_balance', 'principal_part', 'interest_part', 'new_monthly')
                if (any(Decimal(str(current[field])).quantize(Decimal('0.01')) !=
                        Decimal(str(expected[field])).quantize(Decimal('0.01')) for field in fields)
                        or current['new_end_date'] != expected.get('new_end_date')):
                    raise ValueError('Данные займа изменились. Рассчитайте погашение повторно')
            result = post_loan_payment(
                cur, lid, amt, pd, 'Досрочное погашение',
                source='manual', early_strategy=rt,
                interest_basis='actual_days' if full_repayment else 'schedule',
                event_time_msk=body.get('event_time_msk'))
            if result.get('unapplied', 0) > 0.01:
                raise ValueError('Сумма досрочного погашения превышает общую задолженность')
            refresh_loan_overdue_status(cur, lid)
            audit_log(cur, staff, 'early_repayment', 'loan', lid, '',
                      'Сумма: %s; v2; вариант: %s; ОД: %s; %%: %s' %
                      (amt, rt, result['principal_part'], result['interest_part']), ip)
            conn.commit()
            return result

        elif action == 'update_payment':
            pid = int(body['payment_id'])
            cur.execute("SELECT id FROM loans WHERE id=(SELECT loan_id FROM loan_payments WHERE id=%s) FOR UPDATE", (pid,))
            cur.execute("SELECT loan_id, amount, principal_part, interest_part, penalty_part, payment_date, engine_version, nbki_event_occurred_at, nbki_event_time_basis FROM loan_payments WHERE id=%s FOR UPDATE", (pid,))
            old = cur.fetchone()
            if not old:
                return {'error': 'Платёж не найден'}
            lid = old[0]
            cur.execute("SELECT 1 FROM nbki_lifecycle_operations WHERE loan_id=%s AND kind='close'",(lid,))
            if cur.fetchone():
                return {'error':'Прекращение обязательств уже зарегистрировано; изменение платежа требует отдельной процедуры исправления истории', '_status':409}
            old_principal = Decimal(str(old[2]))
            new_date = body.get('payment_date', str(old[5]))
            new_amount = Decimal(str(body.get('amount', float(old[1]))))
            new_pp = Decimal(str(body.get('principal_part', float(old[2]))))
            new_ip = Decimal(str(body.get('interest_part', float(old[3]))))
            new_pnp = Decimal(str(body.get('penalty_part', float(old[4]))))
            manual = bool(body.get('manual_distribution', False))
            try:
                new_date = date.fromisoformat(str(new_date)).isoformat()
                event_at, time_basis = resolve_edited_event_time(old[5], new_date, old[7], old[8], body)
            except (ValueError, TypeError) as exc:
                return {'error': str(exc)}
            accounting_changed = (new_date != str(old[5]) or
                (new_amount, new_pp, new_ip, new_pnp) != tuple(Decimal(str(v)) for v in old[1:5]))
            if new_amount <= 0 or min(new_pp, new_ip, new_pnp) < 0:
                return {'error': 'Сумма и части платежа должны быть неотрицательными'}
            if abs(new_amount - new_pp - new_ip - new_pnp) > Decimal('0.01'):
                return {'error': 'Сумма платежа должна совпадать с суммой основного долга, процентов и штрафов'}
            if old[6] == 'v2' and accounting_changed:
                cur.execute("SELECT balance,status FROM loans WHERE id=%s FOR UPDATE", (lid,))
                loan_balance, loan_status = cur.fetchone()
                new_balance = Decimal(str(loan_balance)) + old_principal - new_pp
                if new_balance < 0:
                    return {'error': 'Основной долг платежа превышает остаток задолженности'}
                cur.execute("""SELECT schedule_id,COALESCE(SUM(amount),0) FROM loan_payment_allocations
                    WHERE payment_id=%s AND schedule_id IS NOT NULL AND component IN ('interest','principal') GROUP BY schedule_id""", (pid,))
                for schedule_id, allocated in cur.fetchall():
                    cur.execute("UPDATE loan_schedule SET paid_amount=GREATEST(0,COALESCE(paid_amount,0)-%s) WHERE id=%s", (allocated, schedule_id))
                cur.execute("DELETE FROM loan_payment_allocations WHERE payment_id=%s", (pid,))

                month_end = (date.fromisoformat(str(new_date)).replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
                cur.execute("""SELECT id,payment_date,principal_amount,interest_amount,COALESCE(paid_amount,0)
                    FROM loan_schedule WHERE loan_id=%s AND payment_date<=%s
                      AND status NOT IN ('holiday','holiday_pending') ORDER BY payment_no,id FOR UPDATE""", (lid, month_end))
                schedule_rows = cur.fetchall()
                touched = set()
                for component, requested, col in (('interest', new_ip, 3), ('principal', new_pp, 2)):
                    left = requested
                    for row in schedule_rows:
                        if left <= Decimal('0.005'):
                            break
                        cur.execute("""SELECT COALESCE(SUM(amount) FILTER (WHERE component='interest'),0),
                            COALESCE(SUM(amount) FILTER (WHERE component='principal'),0),COALESCE(SUM(amount),0)
                            FROM loan_payment_allocations WHERE schedule_id=%s""", (row[0],))
                        alloc_i, alloc_p, alloc_total = map(Decimal, map(str, cur.fetchone()))
                        legacy_paid = max(Decimal('0'), Decimal(str(row[4])) - alloc_total)
                        covered = min(legacy_paid, Decimal(str(row[3]))) + alloc_i if component == 'interest' else min(max(legacy_paid - Decimal(str(row[3])), Decimal('0')), Decimal(str(row[2]))) + alloc_p
                        capacity = max(Decimal('0'), Decimal(str(row[col])) - covered)
                        take = min(left, capacity)
                        if take > 0:
                            cur.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(%s,%s,%s,%s,'manual')", (pid, row[0], component, take))
                            cur.execute("UPDATE loan_schedule SET paid_amount=COALESCE(paid_amount,0)+%s,paid_date=%s,payment_id=%s WHERE id=%s", (take, new_date, pid, row[0]))
                            touched.add(row[0]); left -= take
                    if left > Decimal('0.005'):
                        extra_component = 'early_principal' if component == 'principal' else 'interest'
                        cur.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(%s,NULL,%s,%s,'manual')", (pid, extra_component, left))
                if new_pnp > 0:
                    cur.execute("""INSERT INTO loan_payment_allocations
                        (payment_id,schedule_id,component,amount,allocation_mode)
                        VALUES (%s,NULL,'penalty',%s,'manual')""", (pid, new_pnp))
                cur.execute("""UPDATE loan_schedule SET status=CASE
                    WHEN COALESCE(paid_amount,0)>=principal_amount+interest_amount-0.005 THEN 'paid'
                    WHEN COALESCE(paid_amount,0)>0 AND payment_date<%s THEN 'overdue'
                    WHEN COALESCE(paid_amount,0)>0 THEN 'partial'
                    WHEN payment_date<%s THEN 'overdue' ELSE 'pending' END
                    WHERE loan_id=%s AND status NOT IN ('holiday','holiday_pending')""", (new_date, new_date, lid))
                cur.execute("UPDATE loans SET balance=%s,status=%s,updated_at=NOW() WHERE id=%s", (new_balance, 'closed' if new_balance <= 0 else ('active' if loan_status == 'closed' else loan_status), lid))
            cur.execute("""UPDATE loan_payments SET payment_date=%s, amount=%s,
                principal_part=%s, interest_part=%s, penalty_part=%s, manual_distribution=%s,
                nbki_event_occurred_at=%s, nbki_event_time_basis=%s WHERE id=%s""",
                (new_date, new_amount, new_pp, new_ip, new_pnp, manual, event_at, time_basis, pid))
            cur.execute("""UPDATE nbki_crm_events SET event_occurred_at=%s
                WHERE source_type='loan_payment' AND source_id=%s AND loan_id=%s""", (event_at, pid, lid))
            try:
                from nbki_reporting_policy import bind_payment_time
            except ImportError:
                from backend.nbki_reporting_policy import bind_payment_time
            bind_payment_time(cur,pid,event_at,new_date)
            if old[6] != 'v2' and accounting_changed:
                recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'update_payment', 'loan', lid, '', 'Платёж #%s: сумма %s, ОД %s, %%: %s, штраф: %s%s' % (pid, float(new_amount), float(new_pp), float(new_ip), float(new_pnp), (' (ручное)' if manual else '') + '; дата: ' + new_date + '; время события: ' + str(event_at)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_payment':
            pid = int(body['payment_id'])
            cur.execute("SELECT loan_id, principal_part, engine_version FROM loan_payments WHERE id=%s" % pid)
            old = cur.fetchone()
            if not old:
                return {'error': 'Платёж не найден'}
            if old[2] == 'v2':
                return {'error': 'Новый платёж нельзя удалять с пересчётом истории. Внесите корректирующую операцию.'}
            lid, old_pp = old[0], Decimal(str(old[1]))
            cur.execute("DELETE FROM loan_payments WHERE id=%s" % pid)
            if old_pp > 0:
                cur.execute("UPDATE loans SET balance=balance+%s, updated_at=NOW() WHERE id=%s" % (float(old_pp), lid))
            recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'delete_payment', 'loan', lid, '', 'Удалён платёж #%s (ОД: %s)' % (pid, float(old_pp)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_contract':
            lid = int(body['loan_id'])
            cur.execute("SELECT contract_no FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            cur.execute("DELETE FROM loan_payments WHERE loan_id=%s" % lid)
            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s" % lid)
            cur.execute("DELETE FROM loan_collateral WHERE loan_id=%s" % lid)
            cur.execute("DELETE FROM loans WHERE id=%s" % lid)
            audit_log(cur, staff, 'delete_contract', 'loan', lid, lr[0], '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'reapply_payments':
            lid = int(body['loan_id'])
            cur.execute("SELECT contract_no FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'reapply_payments', 'loan', lid, lr[0], 'Платежи пересчитаны заново по текущему графику', ip)
            conn.commit()
            return {'success': True, 'contract_no': lr[0]}

        elif action == 'delete_all_payments':
            lid = int(body['loan_id'])
            cur.execute("SELECT amount, rate, term_months, start_date, schedule_type FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            orig_amount = float(lr[0])
            r = float(lr[1])
            orig_term = int(lr[2])
            sd = date.fromisoformat(str(lr[3]))
            st = lr[4]
            cur.execute("DELETE FROM loan_payments WHERE loan_id=%s" % lid)
            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s" % lid)
            fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
            ns, m = fn(orig_amount, r, orig_term, sd)
            for item in ns:
                cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))
            ne = date.fromisoformat(ns[-1]['payment_date'])
            cur.execute("UPDATE loans SET balance=%s, monthly_payment=%s, term_months=%s, end_date='%s', status='active', updated_at=NOW() WHERE id=%s" % (orig_amount, m, orig_term, ne.isoformat(), lid))
            audit_log(cur, staff, 'delete_all_payments', 'loan', lid, '', '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'fix_schedule':
            lid = int(body['loan_id'])
            cur.execute("SELECT amount, balance, rate, term_months, start_date, schedule_type FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            orig_amount, bal = float(lr[0]), Decimal(str(lr[1]))
            r, orig_term = float(lr[2]), int(lr[3])
            sd, st = date.fromisoformat(str(lr[4])), lr[5]

            cur.execute("""
                SELECT payment_no, COUNT(*) as cnt FROM loan_schedule 
                WHERE loan_id=%s GROUP BY payment_no HAVING COUNT(*) > 1
            """ % lid)
            dups = cur.fetchall()
            removed = 0
            for dup in dups:
                pno = dup[0]
                cur.execute("""
                    SELECT id FROM loan_schedule 
                    WHERE loan_id=%s AND payment_no=%s 
                    ORDER BY id
                """ % (lid, pno))
                ids = [row[0] for row in cur.fetchall()]
                cur.execute("""
                    SELECT id FROM loan_schedule 
                    WHERE loan_id=%s AND payment_no=%s AND status='paid'
                    ORDER BY id DESC LIMIT 1
                """ % (lid, pno))
                paid_row = cur.fetchone()
                keep_id = paid_row[0] if paid_row else ids[-1]
                for sid in ids:
                    if sid != keep_id:
                        cur.execute("DELETE FROM loan_schedule WHERE id=%s" % sid)
                        removed += 1

            recalc_loan_schedule_statuses(cur, lid)

            cur.execute("SELECT COALESCE(SUM(principal_part),0) FROM loan_payments WHERE loan_id=%s" % lid)
            total_paid_principal = Decimal(str(cur.fetchone()[0]))
            real_balance = Decimal(str(orig_amount)) - total_paid_principal
            if real_balance < 0:
                real_balance = Decimal('0')
            cur.execute("UPDATE loans SET balance=%s, updated_at=NOW() WHERE id=%s" % (float(real_balance), lid))

            if real_balance == 0:
                cur.execute("UPDATE loans SET status='closed', updated_at=NOW() WHERE id=%s" % lid)
            else:
                # Пересоздаём pending-строки графика от правильного баланса
                # Берём последний оплаченный период как точку отсчёта
                cur.execute("""
                    SELECT payment_date, payment_no FROM loan_schedule
                    WHERE loan_id=%s AND status='paid'
                    ORDER BY payment_no DESC LIMIT 1
                """ % lid)
                last_paid = cur.fetchone()

                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue')" % lid)
                pending_count = cur.fetchone()[0]

                if last_paid and pending_count > 0 and real_balance > 0:
                    last_paid_date = last_paid[0] if isinstance(last_paid[0], date) else date.fromisoformat(str(last_paid[0]))
                    last_paid_no = last_paid[1]

                    cur.execute("UPDATE loan_schedule SET status='deleted_fix' WHERE loan_id=%s AND status IN ('pending','partial','overdue')" % lid)

                    fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
                    new_sched, new_monthly = fn(float(real_balance), r, pending_count, last_paid_date)

                    for item in new_sched:
                        cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (
                            lid, last_paid_no + item['payment_no'], item['payment_date'],
                            item['payment_amount'], item['principal_amount'],
                            item['interest_amount'], item['balance_after']))

                    ne = date.fromisoformat(new_sched[-1]['payment_date'])
                    new_term = last_paid_no + len(new_sched)
                    cur.execute("UPDATE loans SET monthly_payment=%s, end_date='%s', term_months=%s, updated_at=NOW() WHERE id=%s" % (
                        new_monthly, ne.isoformat(), new_term, lid))
                    removed += pending_count

                refresh_loan_overdue_status(cur, lid)

            audit_log(cur, staff, 'fix_schedule', 'loan', lid, '', 'Удалено дублей: %s, пересчитан баланс: %s' % (removed, float(real_balance)), ip)
            conn.commit()
            return {'success': True, 'removed_duplicates': removed, 'new_balance': float(real_balance)}

        elif action == 'recalc_statuses':
            lid = int(body['loan_id'])
            recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'recalc_statuses', 'loan', lid, '', 'Пересчёт статусов платежей', ip)
            conn.commit()
            return {'success': True}

        elif action == 'rebuild_schedule':
            """Пересоздаёт график с оригинальной даты начала, сохраняя платежи"""
            lid = int(body['loan_id'])
            cur.execute("SELECT amount, rate, term_months, start_date, schedule_type FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            orig_amount = float(lr[0])
            r = safe_float(body['rate'], 'ставка') if body.get('rate') else float(lr[1])
            orig_term = safe_int(body['term_months'], 'срок') if body.get('term_months') else int(lr[2])
            sd, st = date.fromisoformat(str(lr[3])), lr[4]
            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s" % lid)
            fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
            ns, m = fn(orig_amount, r, orig_term, sd)
            for item in ns:
                cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))
            ne = date.fromisoformat(ns[-1]['payment_date'])
            cur.execute("UPDATE loans SET rate=%s, term_months=%s, monthly_payment=%s, end_date='%s', updated_at=NOW() WHERE id=%s" % (r, orig_term, m, ne.isoformat(), lid))
            recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'rebuild_schedule', 'loan', lid, '', 'Пересоздан график с %s, %s периодов' % (sd.isoformat(), orig_term), ip)
            conn.commit()
            return {'success': True, 'periods': len(ns), 'monthly_payment': m, 'end_date': ne.isoformat()}

        elif action == 'modify':
            """Изменение условий займа: ставка, срок, сумма (доп. транш) с привязкой к дате"""
            lid = int(body['loan_id'])
            cur.execute("SELECT balance, rate, term_months, start_date, schedule_type, amount FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            bal = float(lr[0])
            old_rate = float(lr[1])
            old_term = int(lr[2])
            st = lr[4]
            old_amount = float(lr[5])

            r = safe_float(body['new_rate'], 'ставка') if body.get('new_rate') else old_rate
            t = safe_int(body['new_term'], 'срок') if body.get('new_term') else None
            effective = date.fromisoformat(body['effective_date']) if body.get('effective_date') else date.today()

            new_amount = safe_float(body['new_amount'], 'сумма') if body.get('new_amount') else None
            extra = 0
            if new_amount is not None:
                if new_amount <= old_amount:
                    return {'statusCode': 400, 'headers': cors, 'body': json.dumps({'error': 'Новая сумма должна быть больше текущей (%s)' % old_amount})}
                extra = new_amount - old_amount
                bal = bal + extra

            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue') AND payment_date >= '%s'" % (lid, effective.isoformat()))
            cur.execute("SELECT MAX(payment_no) FROM loan_schedule WHERE loan_id=%s" % lid)
            max_no_row = cur.fetchone()
            max_no = max_no_row[0] if max_no_row and max_no_row[0] else 0

            remaining_term = t if t else None
            if remaining_term is None:
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status IN ('pending','partial','overdue') AND payment_date < '%s'" % (lid, effective.isoformat()))
                kept_pending = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status='paid'" % lid)
                paid_count = cur.fetchone()[0]
                remaining_term = max(old_term - paid_count - kept_pending, 1)

            fn = calc_annuity_schedule if st == 'annuity' else calc_end_of_term_schedule
            ns, m = fn(bal, r, remaining_term, effective)
            for item in ns:
                cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, max_no + item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))

            ne = date.fromisoformat(ns[-1]['payment_date'])
            total_term = max_no + len(ns)

            upd_parts = ["rate=%s" % r, "term_months=%s" % total_term, "monthly_payment=%s" % m, "end_date='%s'" % ne.isoformat(), "balance=%s" % bal, "updated_at=NOW()"]
            if new_amount is not None:
                upd_parts.append("amount=%s" % new_amount)
            cur.execute("UPDATE loans SET %s WHERE id=%s" % (', '.join(upd_parts), lid))

            recalc_loan_schedule_statuses(cur, lid)

            changes = []
            if new_amount is not None:
                changes.append('сумма: %s→%s (транш +%s)' % (old_amount, new_amount, extra))
            if r != old_rate:
                changes.append('ставка: %s%%→%s%%' % (old_rate, r))
            if t and t != old_term:
                changes.append('срок: %s→%s мес.' % (old_term, t))
            changes.append('дата изменений: %s' % effective.isoformat())
            audit_log(cur, staff, 'modify', 'loan', lid, '', 'Изменение условий: %s' % ', '.join(changes), ip)
            conn.commit()
            return {'success': True, 'new_schedule': ns, 'monthly_payment': m, 'new_balance': bal}

        elif action == 'update_loan':
            """Редактирование всех параметров договора займа с полным пересчётом графика"""
            lid = int(body['loan_id'])
            cur.execute("SELECT id, contract_no, member_id, amount, rate, term_months, schedule_type, start_date, balance, status, org_id FROM loans WHERE id=%s" % lid)
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            old_cn = lr[1]
            old_mid = int(lr[2])
            old_amount = float(lr[3])
            old_rate = float(lr[4])
            old_term = int(lr[5])
            old_st = lr[6]
            old_sd = date.fromisoformat(str(lr[7]))
            old_balance = float(lr[8])
            old_org = lr[10]

            cn = body.get('contract_no', old_cn).strip()
            if cn != old_cn:
                cur.execute("SELECT id FROM loans WHERE contract_no='%s' AND id!=%s" % (esc(cn), lid))
                if cur.fetchone():
                    return {'error': 'Договор с номером %s уже существует' % cn}
            new_mid = int(body['member_id']) if 'member_id' in body else old_mid
            new_amount = safe_float(body['amount'], 'сумма') if 'amount' in body else old_amount
            new_rate = safe_float(body['rate'], 'ставка') if 'rate' in body else old_rate
            new_term = safe_int(body['term_months'], 'срок') if 'term_months' in body else old_term
            new_st = body.get('schedule_type', old_st)
            new_sd = date.fromisoformat(body['start_date']) if 'start_date' in body else old_sd
            new_org = body.get('org_id', old_org)
            new_ed = add_months(new_sd, new_term)

            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s" % lid)

            fn = calc_annuity_schedule if new_st == 'annuity' else calc_end_of_term_schedule
            ns, m = fn(new_amount, new_rate, new_term, new_sd)
            for item in ns:
                cur.execute("INSERT INTO loan_schedule (loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))

            cur.execute("UPDATE loans SET contract_no='%s', member_id=%s, amount=%s, rate=%s, term_months=%s, schedule_type='%s', start_date='%s', end_date='%s', monthly_payment=%s, balance=%s, org_id=%s, updated_at=NOW() WHERE id=%s" % (esc(cn), new_mid, new_amount, new_rate, new_term, new_st, new_sd.isoformat(), new_ed.isoformat(), m, new_amount, new_org if new_org else 'NULL', lid))

            recalc_loan_schedule_statuses(cur, lid)

            changes = []
            if cn != old_cn:
                changes.append('номер: %s→%s' % (old_cn, cn))
            if new_amount != old_amount:
                changes.append('сумма: %s→%s' % (old_amount, new_amount))
            if new_rate != old_rate:
                changes.append('ставка: %s%%→%s%%' % (old_rate, new_rate))
            if new_term != old_term:
                changes.append('срок: %s→%s мес.' % (old_term, new_term))
            if new_st != old_st:
                changes.append('тип: %s→%s' % (old_st, new_st))
            if new_sd != old_sd:
                changes.append('дата: %s→%s' % (old_sd.isoformat(), new_sd.isoformat()))
            audit_log(cur, staff, 'update_loan', 'loan', lid, cn, 'Изменение договора: %s' % ', '.join(changes) if changes else 'Пересчёт графика', ip)

            cur.execute("SELECT balance FROM loans WHERE id=%s" % lid)
            final_balance = float(cur.fetchone()[0])

            conn.commit()
            return {'success': True, 'schedule': ns, 'monthly_payment': m, 'new_end_date': new_ed.isoformat(), 'new_balance': final_balance}

        elif action == 'set_holiday':
            lid = int(body['loan_id'])
            holiday_start_str = body.get('holiday_start', '')
            holiday_months = int(body.get('holiday_months', 0))

            cur.execute(
                "SELECT id, contract_no, amount, rate, term_months, schedule_type, start_date, end_date, balance, status FROM loans WHERE id=%s",
                (lid,)
            )
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            loan_id, contract_no, amount, rate, term_months, schedule_type, start_date, end_date, balance, status = lr
            start_date = date.fromisoformat(str(start_date))
            end_date = date.fromisoformat(str(end_date))

            if status == 'closed':
                return {'error': 'Нельзя установить каникулы для закрытого договора'}

            if holiday_months == 0:
                cur.execute(
                    "UPDATE loans SET holiday_start=NULL, holiday_months=0, holiday_end=NULL, status=CASE WHEN status='holiday' THEN 'active' ELSE status END, updated_at=NOW() WHERE id=%s",
                    (lid,)
                )
                cur.execute("SELECT id, payment_date FROM loan_schedule WHERE loan_id=%s AND status='holiday' ORDER BY payment_no", (lid,))
                holiday_rows = cur.fetchall()
                cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s AND status='holiday'", (lid,))
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s", (lid,))
                existing_count = cur.fetchone()[0]
                cur.execute("UPDATE loan_schedule SET status='pending' WHERE loan_id=%s AND status='holiday_pending'", (lid,))
                recalc_loan_schedule_statuses(cur, lid)
                audit_log(cur, staff, 'cancel_holiday', 'loan', lid, contract_no, 'Кредитные каникулы отменены', ip)
                conn.commit()
                return {'success': True, 'message': 'Кредитные каникулы отменены'}

            if not holiday_start_str:
                return {'error': 'Укажите дату начала каникул'}
            if holiday_months < 1 or holiday_months > 12:
                return {'error': 'Количество месяцев каникул: от 1 до 12'}

            holiday_start = date.fromisoformat(holiday_start_str)
            holiday_end = add_months(holiday_start, holiday_months)

            if holiday_start < start_date:
                return {'error': 'Дата начала каникул не может быть раньше даты выдачи займа'}

            cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s AND status IN ('holiday', 'holiday_pending')", (lid,))

            cur.execute(
                "SELECT id, payment_no, payment_date, payment_amount, principal_amount, interest_amount, balance_after, status, paid_amount FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no",
                (lid,)
            )
            all_rows = cur.fetchall()

            holiday_payment_nos = []
            for row in all_rows:
                s_id, pay_no, pay_date, pay_amount, principal, interest, balance_after, s_status, paid_amount = row
                pay_date = date.fromisoformat(str(pay_date))
                if holiday_start <= pay_date < holiday_end and s_status in ('pending', 'overdue'):
                    holiday_payment_nos.append(pay_no)
                    cur.execute("UPDATE loan_schedule SET status='holiday' WHERE id=%s", (s_id,))

            balance_before_holiday = None
            for row in all_rows:
                s_id, pay_no, pay_date, pay_amount, principal, interest, balance_after, s_status, paid_amount = row
                pay_date_d = date.fromisoformat(str(pay_date))
                if pay_date_d < holiday_start and s_status in ('paid', 'partial'):
                    balance_before_holiday = float(row[6])

            if balance_before_holiday is None:
                balance_before_holiday = float(balance)

            cur.execute(
                "SELECT MAX(payment_no) FROM loan_schedule WHERE loan_id=%s",
                (lid,)
            )
            max_no_row = cur.fetchone()
            max_pay_no = int(max_no_row[0]) if max_no_row and max_no_row[0] else 0

            new_end_date = add_months(end_date, holiday_months)

            fn = calc_annuity_schedule if schedule_type == 'annuity' else calc_end_of_term_schedule
            extended_schedule, new_monthly = fn(balance_before_holiday, float(rate), holiday_months, holiday_end)

            for i, item in enumerate(extended_schedule):
                cur.execute(
                    "INSERT INTO loan_schedule (loan_id, payment_no, payment_date, payment_amount, principal_amount, interest_amount, balance_after, status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')",
                    (lid, max_pay_no + i + 1, item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after'])
                )

            cur.execute(
                "UPDATE loans SET holiday_start=%s, holiday_months=%s, holiday_end=%s, end_date=%s, term_months=%s, status='holiday', updated_at=NOW() WHERE id=%s",
                (holiday_start.isoformat(), holiday_months, holiday_end.isoformat(), new_end_date.isoformat(), term_months + holiday_months, lid)
            )

            recalc_loan_schedule_statuses(cur, lid)

            audit_log(cur, staff, 'set_holiday', 'loan', lid, contract_no,
                'Кредитные каникулы: %s мес. с %s по %s. Срок продлён до %s' % (
                    holiday_months, holiday_start.isoformat(), holiday_end.isoformat(), new_end_date.isoformat()
                ), ip)
            conn.commit()
            return {
                'success': True,
                'holiday_start': holiday_start.isoformat(),
                'holiday_end': holiday_end.isoformat(),
                'new_end_date': new_end_date.isoformat(),
                'holiday_months': holiday_months,
                'extended_schedule': extended_schedule,
            }

        elif action == 'end_holiday_early':
            lid = int(body['loan_id'])
            cur.execute(
                "SELECT id, contract_no, term_months, start_date, end_date, status, holiday_start, holiday_end, holiday_months FROM loans WHERE id=%s",
                (lid,)
            )
            lr = cur.fetchone()
            if not lr:
                return {'error': 'Договор не найден'}
            loan_id, contract_no, term_months, start_date, end_date, status, h_start, h_end, h_months = lr
            if not h_start or not h_end or not h_months:
                return {'error': 'У договора нет действующих каникул'}
            h_start = date.fromisoformat(str(h_start))
            h_end = date.fromisoformat(str(h_end))
            end_date = date.fromisoformat(str(end_date))
            today = date.today()
            h_months = int(h_months)

            # Сколько каникулярных месяцев фактически прошло
            if today <= h_start:
                used_months = 0
            elif today >= h_end:
                used_months = h_months
            else:
                used_months = (today.year - h_start.year) * 12 + (today.month - h_start.month)
                if used_months < 0:
                    used_months = 0
                if used_months > h_months:
                    used_months = h_months

            # Если каникулы ещё не начались — полная отмена (как holiday_months=0)
            if used_months == 0:
                cur.execute("SELECT COUNT(*) FROM loan_schedule WHERE loan_id=%s AND status='holiday'", (lid,))
                holiday_count = int(cur.fetchone()[0] or 0)
                cur.execute("DELETE FROM loan_schedule WHERE loan_id=%s AND status='holiday'", (lid,))
                cur.execute("UPDATE loan_schedule SET status='pending' WHERE loan_id=%s AND status='holiday_pending'", (lid,))
                # Удаляем хвостовые сгенерированные платежи на каникулярные месяцы
                if holiday_count > 0:
                    cur.execute(
                        "DELETE FROM loan_schedule WHERE id IN (SELECT id FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no DESC LIMIT %s)",
                        (lid, holiday_count)
                    )
                new_end = add_months(end_date, -h_months)
                cur.execute(
                    "UPDATE loans SET holiday_start=NULL, holiday_months=0, holiday_end=NULL, end_date=%s, term_months=%s, status='active', updated_at=NOW() WHERE id=%s",
                    (new_end.isoformat(), term_months - h_months, lid)
                )
                recalc_loan_schedule_statuses(cur, lid)
                audit_log(cur, staff, 'end_holiday_early', 'loan', lid, contract_no,
                    'Каникулы отменены досрочно (не начались). Срок сокращён до %s' % new_end.isoformat(), ip)
                conn.commit()
                return {'success': True, 'message': 'Кредитные каникулы досрочно прекращены', 'used_months': 0}

            # Каникулы идут — обрываем на сегодня
            # Возвращаем в график платежи, у которых дата >= today и статус 'holiday'
            cur.execute(
                "UPDATE loan_schedule SET status='pending' WHERE loan_id=%s AND status='holiday' AND payment_date >= %s",
                (lid, today.isoformat())
            )
            # Считаем разницу в месяцах для сокращения срока
            diff_months = h_months - used_months
            # Удаляем лишние хвостовые сгенерированные платежи
            if diff_months > 0:
                cur.execute(
                    "DELETE FROM loan_schedule WHERE id IN (SELECT id FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no DESC LIMIT %s)",
                    (lid, diff_months)
                )
            new_end = add_months(end_date, -diff_months)
            new_holiday_end = add_months(h_start, used_months)

            cur.execute(
                "UPDATE loans SET holiday_months=%s, holiday_end=%s, end_date=%s, term_months=%s, status='active', updated_at=NOW() WHERE id=%s",
                (used_months, new_holiday_end.isoformat(), new_end.isoformat(), term_months - diff_months, lid)
            )
            recalc_loan_schedule_statuses(cur, lid)
            audit_log(cur, staff, 'end_holiday_early', 'loan', lid, contract_no,
                'Каникулы досрочно прекращены. Использовано %s из %s мес. Новая дата окончания: %s' % (
                    used_months, h_months, new_end.isoformat()
                ), ip)
            conn.commit()
            return {
                'success': True,
                'message': 'Кредитные каникулы досрочно прекращены',
                'used_months': used_months,
                'holiday_end': new_holiday_end.isoformat(),
                'new_end_date': new_end.isoformat(),
            }

def calc_savings_schedule_with_transactions(initial_amount, rate, term, start_date, payout_type, transactions, rate_changes=None):
    rc_list = []
    if rate_changes:
        for rc in rate_changes:
            rc_date = date.fromisoformat(str(rc[0])) if not isinstance(rc[0], date) else rc[0]
            if len(rc) >= 3:
                rc_list.append((rc_date, Decimal(str(rc[2]))))
            else:
                rc_list.append((rc_date, Decimal(str(rc[1]))))
        rc_list.sort(key=lambda x: x[0])
    if rate_changes and len(rate_changes) > 0 and len(rate_changes[0]) >= 3:
        base_rate = Decimal(str(rate_changes[0][1]))
    else:
        base_rate = Decimal(str(rate))
    schedule = []
    cumulative = Decimal('0')
    bal_changes = []
    bal_changes.append((start_date, Decimal(str(initial_amount))))
    for tx in transactions:
        tx_date = date.fromisoformat(str(tx[0])) if not isinstance(tx[0], date) else tx[0]
        tx_amt = Decimal(str(tx[1]))
        tx_type = tx[2]
        if tx_type == 'deposit':
            bal_changes.append((tx_date, tx_amt))
        elif tx_type in ('withdrawal', 'partial_withdrawal'):
            bal_changes.append((tx_date, -tx_amt))
    bal_changes.sort(key=lambda x: x[0])

    def get_rate_on_date(d):
        r = base_rate
        for rc_d, rc_r in rc_list:
            if rc_d <= d:
                r = rc_r
        return r

    boundaries, close_date = build_savings_boundaries(start_date, term)
    for i in range(len(boundaries) - 1):
        period_start = boundaries[i]
        period_end = boundaries[i + 1]
        running_bal = Decimal('0')
        for bd, ba in bal_changes:
            if bd <= period_start:
                running_bal += ba
        interest = Decimal('0')
        split_dates = set()
        split_dates.add(period_start)
        for bd, ba in bal_changes:
            if period_start < bd <= period_end:
                split_dates.add(bd)
        for rc_d, _ in rc_list:
            if period_start < rc_d <= period_end:
                split_dates.add(rc_d)
        split_dates = sorted(split_dates)
        current_bal = running_bal
        for j, ss in enumerate(split_dates):
            se = split_dates[j + 1] if j + 1 < len(split_dates) else period_end
            days = (se - ss).days
            if j == len(split_dates) - 1:
                days = (period_end - ss).days
            r = get_rate_on_date(ss)
            if days > 0 and current_bal > 0:
                day_interest = (current_bal * r / Decimal('100') * Decimal(str(days)) / Decimal('365')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                interest += day_interest
            if j + 1 < len(split_dates):
                for bd, ba in bal_changes:
                    if bd == split_dates[j + 1]:
                        current_bal += ba
        cumulative += interest
        final_bal = Decimal('0')
        for bd, ba in bal_changes:
            if bd <= period_end:
                final_bal += ba
        current_rate = float(get_rate_on_date(period_end))
        balance_after = float(final_bal + cumulative) if payout_type == 'end_of_term' else float(final_bal)
        schedule.append({
            'period_no': i + 1, 'period_start': period_start.isoformat(),
            'period_end': period_end.isoformat(), 'interest_amount': float(interest),
            'cumulative_interest': float(cumulative), 'balance_after': balance_after,
            'rate': current_rate,
        })
    return schedule

def recalc_savings_schedule(cur, sid, amount, rate, term, start_date, payout_type):
    cur.execute("DELETE FROM savings_schedule WHERE saving_id=%s AND status IN ('pending','accrued')" % sid)
    cur.execute("SELECT transaction_date, amount, transaction_type FROM savings_transactions WHERE saving_id=%s AND transaction_type IN ('deposit','withdrawal','partial_withdrawal') ORDER BY transaction_date, id" % sid)
    transactions = cur.fetchall()
    cur.execute("SELECT amount FROM savings WHERE id=%s" % sid)
    sv_row = cur.fetchone()
    initial_amount = float(sv_row[0])
    for tx in transactions:
        tx_type = tx[2]
        tx_amt = float(tx[1])
        if tx_type == 'deposit':
            initial_amount -= tx_amt
        elif tx_type in ('withdrawal', 'partial_withdrawal'):
            initial_amount += tx_amt
    if initial_amount < 0:
        initial_amount = 0
    cur.execute("SELECT effective_date, old_rate, new_rate FROM savings_rate_changes WHERE saving_id=%s ORDER BY effective_date" % sid)
    rate_changes = cur.fetchall()
    schedule = calc_savings_schedule_with_transactions(initial_amount, rate, term, start_date, payout_type, transactions, rate_changes)
    today = date.today().isoformat()
    for item in schedule:
        cur.execute("SELECT id FROM savings_schedule WHERE saving_id=%s AND period_no=%s AND status='paid'" % (sid, item['period_no']))
        paid_row = cur.fetchone()
        if paid_row:
            cur.execute("UPDATE savings_schedule SET period_start='%s', period_end='%s', interest_amount=%s, cumulative_interest=%s, balance_after=%s WHERE id=%s" % (
                item['period_start'], item['period_end'], item['interest_amount'], item['cumulative_interest'], item['balance_after'], paid_row[0]))
            continue
        new_status = 'accrued' if item['period_end'] <= today else 'pending'
        cur.execute("INSERT INTO savings_schedule (saving_id,period_no,period_start,period_end,interest_amount,cumulative_interest,balance_after,status) VALUES (%s,%s,'%s','%s',%s,%s,%s,'%s')" % (
            sid, item['period_no'], item['period_start'], item['period_end'], item['interest_amount'], item['cumulative_interest'], item['balance_after'], new_status))
    return schedule

def get_accrued_interest_end_of_prev_month(cur, sid):
    today = date.today()
    first_of_month = today.replace(day=1)
    last_of_prev = first_of_month - timedelta(days=1)
    cur.execute("SELECT COALESCE(SUM(daily_amount), 0) FROM savings_daily_accruals WHERE saving_id=%s AND accrual_date <= '%s'" % (sid, last_of_prev.isoformat()))
    total_accrued = Decimal(str(cur.fetchone()[0]))
    cur.execute("SELECT paid_interest FROM savings WHERE id=%s" % sid)
    paid = Decimal(str(cur.fetchone()[0]))
    available = total_accrued - paid
    return max(available, Decimal('0'))

def handle_savings(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        action = params.get('action', 'list')
        if action == 'detail':
            s = query_one(cur, "SELECT * FROM savings WHERE id=%s" % params['id'])
            if not s: return None
            cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % s['member_id'])
            nr = cur.fetchone()
            s['member_name'] = nr[0] if nr else ''
            if s.get('org_id'):
                org_row = query_one(cur, "SELECT name, short_name FROM organizations WHERE id=%s" % s['org_id'])
                s['org_name'] = org_row['name'] if org_row else ''
                s['org_short_name'] = org_row['short_name'] if org_row else ''
            today = date.today().isoformat()
            cur.execute("UPDATE savings_schedule SET status='accrued' WHERE saving_id=%s AND status='pending' AND period_end <= '%s'" % (params['id'], today))
            if cur.rowcount > 0:
                conn.commit()
            s['schedule'] = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY period_no" % params['id'])
            s['transactions'] = query_rows(cur, "SELECT * FROM savings_transactions WHERE saving_id=%s ORDER BY transaction_date" % params['id'])
            s['daily_accruals'] = query_rows(cur, "SELECT id, accrual_date, balance, rate, daily_amount, created_at FROM savings_daily_accruals WHERE saving_id=%s ORDER BY accrual_date" % params['id'])
            s['rate_changes'] = query_rows(cur, "SELECT id, effective_date, old_rate, new_rate, reason, created_at FROM savings_rate_changes WHERE saving_id=%s ORDER BY effective_date" % params['id'])
            cur.execute("SELECT COALESCE(SUM(daily_amount), 0) FROM savings_daily_accruals WHERE saving_id=%s" % params['id'])
            s['total_daily_accrued'] = float(cur.fetchone()[0])
            s['max_payout'] = float(get_accrued_interest_end_of_prev_month(cur, int(params['id'])))
            cur.execute("SELECT MIN(accrual_date), MAX(accrual_date), COUNT(*) FROM savings_daily_accruals WHERE saving_id=%s" % params['id'])
            accrual_info = cur.fetchone()
            s['accrual_first_date'] = str(accrual_info[0]) if accrual_info[0] else None
            s['accrual_last_date'] = str(accrual_info[1]) if accrual_info[1] else None
            s['accrual_days_count'] = accrual_info[2] or 0
            return s
        elif action == 'schedule':
            a, r, t = safe_float(params['amount'], 'сумма'), safe_float(params['rate'], 'ставка'), safe_int(params['term'], 'срок')
            pt = params.get('payout_type', 'monthly')
            sd = date.fromisoformat(params.get('start_date', date.today().isoformat()))
            return {'schedule': calc_savings_schedule(a, r, t, sd, pt)}
        elif action == 'accrual_settings':
            cur.execute("SELECT value FROM system_settings WHERE key='savings_auto_accrual'")
            row = cur.fetchone()
            enabled = not (row and str(row[0]).lower() in ('off', 'false', '0', 'disabled'))
            return {'auto_accrual_enabled': enabled}
        else:
            return query_rows(cur, """
                SELECT s.id, s.contract_no, s.amount, s.rate, s.term_months, s.payout_type,
                       s.start_date, s.end_date, s.accrued_interest, s.paid_interest, s.current_balance, s.status,
                       s.min_balance_pct, s.org_id,
                       CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                            ELSE m.company_name END as member_name, m.id as member_id,
                       o.name as org_name, o.short_name as org_short_name
                FROM savings s JOIN members m ON m.id=s.member_id
                LEFT JOIN organizations o ON o.id=s.org_id
                ORDER BY s.created_at DESC
            """)

    elif method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            cn = body.get('contract_no', '').strip()
            mid = int(body['member_id'])
            a, r, t = safe_float(body['amount'], 'сумма'), safe_float(body['rate'], 'ставка'), safe_int(body['term_months'], 'срок')
            pt = body.get('payout_type', 'monthly')
            sd = date.fromisoformat(body.get('start_date', date.today().isoformat()))
            mbp = safe_float(body.get('min_balance_pct', 0), 'мин. остаток %')
            org_id = body.get('org_id')
            if not cn:
                cur.execute("SELECT MAX(CAST(SUBSTRING(contract_no FROM '^([0-9]+)-') AS BIGINT)) FROM savings WHERE contract_no ~ '^[0-9]+-'")
                max_num = cur.fetchone()[0] or 0
                cn = '%s-%s' % (max_num + 1, sd.strftime('%d%m%Y'))
            else:
                cur.execute("SELECT id FROM savings WHERE contract_no='%s'" % esc(cn))
                if cur.fetchone():
                    return {'statusCode': 400, 'headers': cors, 'body': json.dumps({'error': 'Договор с номером %s уже существует' % cn})}
            schedule = calc_savings_schedule(a, r, t, sd, pt)
            ed = add_months(sd, t)
            cur.execute("INSERT INTO savings (contract_no,member_id,amount,rate,term_months,payout_type,start_date,end_date,current_balance,status,min_balance_pct,org_id) VALUES ('%s',%s,%s,%s,%s,'%s','%s','%s',0,'awaiting_funds',%s,%s) RETURNING id" % (esc(cn), mid, a, r, t, pt, sd.isoformat(), ed.isoformat(), mbp, org_id if org_id else 'NULL'))
            sid = cur.fetchone()[0]
            for item in schedule:
                cur.execute("INSERT INTO savings_schedule (saving_id,period_no,period_start,period_end,interest_amount,cumulative_interest,balance_after) VALUES (%s,%s,'%s','%s',%s,%s,%s)" % (sid, item['period_no'], item['period_start'], item['period_end'], item['interest_amount'], item['cumulative_interest'], item['balance_after']))
            audit_log(cur, staff, 'create', 'saving', sid, cn, 'Сумма: %s, ставка: %s%%, срок: %s мес., несниж.остаток: %s%% (ожидает первый взнос)' % (a, r, t, mbp), ip)
            conn.commit()
            return {'id': sid, 'contract_no': cn, 'schedule': schedule}

        elif action == 'transaction':
            sid = int(body['saving_id'])
            a = safe_float(body['amount'], 'сумма')
            tt = body['transaction_type']
            td = body.get('transaction_date', date.today().isoformat())
            ic = body.get('is_cash', False)
            d = body.get('description', '')
            if tt == 'deposit':
                cur.execute("SELECT status, current_balance, amount, rate, term_months, start_date, payout_type FROM savings WHERE id=%s" % sid)
                sv = cur.fetchone()
                s_status = sv[0]
                s_balance = float(sv[1] or 0)
                s_amount = float(sv[2] or 0)
                is_first = (s_status == 'awaiting_funds') or (s_balance == 0)
                actual_tt = 'opening' if is_first else 'deposit'
                actual_desc = d or ('Первичный взнос' if is_first else 'Довложение')
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,is_cash,description) VALUES (%s,'%s',%s,'%s',%s,'%s')" % (sid, td, a, actual_tt, ic, esc(actual_desc)))
                new_balance = s_balance + a
                new_amount = max(s_amount, new_balance)
                if is_first:
                    cur.execute("UPDATE savings SET current_balance=%s, amount=%s, start_date='%s', status='active', updated_at=NOW() WHERE id=%s" % (new_balance, new_amount, td, sid))
                else:
                    cur.execute("UPDATE savings SET current_balance=%s, amount=%s, updated_at=NOW() WHERE id=%s" % (new_balance, new_amount, sid))
                cur.execute("SELECT amount, rate, term_months, start_date, payout_type FROM savings WHERE id=%s" % sid)
                sv2 = cur.fetchone()
                recalc_savings_schedule(cur, sid, float(sv2[0]), float(sv2[1]), int(sv2[2]), date.fromisoformat(str(sv2[3])), sv2[4])
            else:
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,is_cash,description) VALUES (%s,'%s',%s,'%s',%s,'%s')" % (sid, td, a, tt, ic, esc(d)))
                if tt == 'withdrawal':
                    cur.execute("UPDATE savings SET current_balance=current_balance-%s, updated_at=NOW() WHERE id=%s" % (a, sid))
                elif tt == 'interest_payout':
                    cur.execute("UPDATE savings SET paid_interest=paid_interest+%s, updated_at=NOW() WHERE id=%s" % (a, sid))
            tt_labels = {'deposit': 'Пополнение', 'withdrawal': 'Снятие', 'interest_payout': 'Выплата %'}
            audit_log(cur, staff, 'transaction', 'saving', sid, '', '%s: %s' % (tt_labels.get(tt, tt), a), ip)
            conn.commit()
            return {'success': True}

        elif action == 'interest_payout':
            sid = int(body['saving_id'])
            cur.execute("SELECT payout_type, accrued_interest, paid_interest, current_balance, rate, amount FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден'}
            td = body.get('transaction_date', date.today().isoformat())

            max_payout = get_accrued_interest_end_of_prev_month(cur, sid)
            if max_payout <= 0:
                return {'error': 'Нет начисленных процентов к выплате (по данным на конец предыдущего месяца)'}

            interest = Decimal(str(safe_float(body['amount'], 'сумма'))) if body.get('amount') else max_payout
            if interest > max_payout:
                interest = max_payout

            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'interest_payout','Выплата процентов')" % (sid, td, float(interest)))
            cur.execute("UPDATE savings SET paid_interest=paid_interest+%s, updated_at=NOW() WHERE id=%s" % (float(interest), sid))
            audit_log(cur, staff, 'interest_payout', 'saving', sid, '', 'Выплата %%: %s (макс: %s)' % (float(interest), float(max_payout)), ip)
            conn.commit()
            return {'success': True, 'amount': float(interest), 'max_payout': float(max_payout)}

        elif action == 'daily_accrue':
            if not staff or staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может запускать начисление процентов'}
            cur.execute("SELECT value FROM system_settings WHERE key='savings_auto_accrual'")
            flag_row = cur.fetchone()
            if flag_row and str(flag_row[0]).lower() in ('off', 'false', '0', 'disabled'):
                return {'error': 'Автоматическое начисление процентов по сбережениям отключено'}
            today = date.today()
            accrual_date = body.get('date', today.isoformat())
            cur.execute("SELECT id, current_balance, rate, start_date FROM savings WHERE status='active'")
            savings_rows = cur.fetchall()
            count = 0
            total = Decimal('0')
            for row in savings_rows:
                s_id, s_bal, s_rate, s_start = row[0], Decimal(str(row[1])), Decimal(str(row[2])), str(row[3])
                if s_bal <= 0:
                    continue
                if accrual_date <= s_start:
                    continue
                daily_amount = (s_bal * s_rate / Decimal('100') / Decimal('365')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                if daily_amount <= 0:
                    continue
                cur.execute("SELECT id FROM savings_daily_accruals WHERE saving_id=%s AND accrual_date='%s'" % (s_id, accrual_date))
                if cur.fetchone():
                    continue
                cur.execute("INSERT INTO savings_daily_accruals (saving_id, accrual_date, balance, rate, daily_amount) VALUES (%s, '%s', %s, %s, %s)" % (s_id, accrual_date, float(s_bal), float(s_rate), float(daily_amount)))
                cur.execute("UPDATE savings SET accrued_interest=accrued_interest+%s, updated_at=NOW() WHERE id=%s" % (float(daily_amount), s_id))
                count += 1
                total += daily_amount
            if count > 0:
                conn.commit()
            return {'success': True, 'accrued_count': count, 'total_amount': float(total), 'date': accrual_date}

        elif action == 'backfill_accrue':
            """
            Доначисление процентов по вкладу.
            mode='add_missing' — добавляет только пропущенные дни.
            mode='verify_fix' — проверяет все дни в периоде, исправляет неверную ставку/сумму и добавляет пропущенные.
            """
            sid = int(body['saving_id'])
            date_from = body.get('date_from')
            date_to = body.get('date_to', date.today().isoformat())
            mode = body.get('mode', 'add_missing')
            if not date_from:
                cur.execute("SELECT start_date FROM savings WHERE id=%s" % sid)
                sr = cur.fetchone()
                if not sr:
                    return {'error': 'Вклад не найден'}
                date_from = str(sr[0])

            cur.execute("SELECT id, current_balance, rate, start_date FROM savings WHERE id=%s AND status='active'" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден или не активен'}

            s_rate = Decimal(str(sv[2]))
            s_start = str(sv[3])
            cur.execute("SELECT effective_date, old_rate, new_rate FROM savings_rate_changes WHERE saving_id=%s ORDER BY effective_date" % sid)
            rate_changes_rows = cur.fetchall()
            rate_changes_list = [(date.fromisoformat(str(r[0])), Decimal(str(r[1])), Decimal(str(r[2]))) for r in rate_changes_rows]
            original_rate = rate_changes_list[0][1] if rate_changes_list else s_rate

            s_start_date = date.fromisoformat(s_start)
            d = date.fromisoformat(date_from)
            d_to = date.fromisoformat(date_to)
            if d <= s_start_date:
                d = s_start_date + timedelta(days=1)

            cur.execute("SELECT id, accrual_date, balance, rate, daily_amount FROM savings_daily_accruals WHERE saving_id=%s ORDER BY accrual_date" % sid)
            existing_rows = {str(r[1]): {'id': r[0], 'balance': Decimal(str(r[2])), 'rate': Decimal(str(r[3])), 'daily_amount': Decimal(str(r[4]))} for r in cur.fetchall()}

            cur.execute("SELECT transaction_date, amount, transaction_type FROM savings_transactions WHERE saving_id=%s ORDER BY transaction_date, id" % sid)
            tx_rows = cur.fetchall()
            tx_by_date = {}
            for tr in tx_rows:
                td_str = str(tr[0])
                if td_str not in tx_by_date:
                    tx_by_date[td_str] = []
                tx_by_date[td_str].append((Decimal(str(tr[1])), tr[2]))

            cur.execute("SELECT amount FROM savings WHERE id=%s" % sid)
            current_amount = Decimal(str(cur.fetchone()[0]))

            initial_amount = current_amount
            for td_str in sorted(tx_by_date.keys()):
                for amt, tt in tx_by_date[td_str]:
                    if tt == 'deposit':
                        initial_amount -= amt
                    elif tt in ('withdrawal', 'partial_withdrawal'):
                        initial_amount += amt
            if initial_amount < 0:
                initial_amount = Decimal('0')

            running_bal = initial_amount
            for td_str in sorted(tx_by_date.keys()):
                if td_str < d.isoformat():
                    for amt, tt in tx_by_date[td_str]:
                        if tt == 'deposit':
                            running_bal += amt
                        elif tt in ('withdrawal', 'partial_withdrawal'):
                            running_bal -= amt

            count_added = 0
            count_fixed = 0
            total_added = Decimal('0')
            total_fixed_diff = Decimal('0')

            while d <= d_to:
                ds = d.isoformat()

                effective_rate = original_rate
                for rc_d, rc_old, rc_r in rate_changes_list:
                    if rc_d <= d:
                        effective_rate = rc_r

                if running_bal > 0:
                    correct_amount = (running_bal * effective_rate / Decimal('100') / Decimal('365')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

                    if ds not in existing_rows:
                        if correct_amount > 0:
                            cur.execute("INSERT INTO savings_daily_accruals (saving_id, accrual_date, balance, rate, daily_amount) VALUES (%s, '%s', %s, %s, %s)" % (sid, ds, float(running_bal), float(effective_rate), float(correct_amount)))
                            cur.execute("UPDATE savings SET accrued_interest=accrued_interest+%s, updated_at=NOW() WHERE id=%s" % (float(correct_amount), sid))
                            count_added += 1
                            total_added += correct_amount
                    elif mode == 'verify_fix':
                        ex = existing_rows[ds]
                        old_amount = ex['daily_amount']
                        old_rate_ex = ex['rate']
                        if abs(old_amount - correct_amount) >= Decimal('0.01') or abs(old_rate_ex - effective_rate) >= Decimal('0.001'):
                            diff = correct_amount - old_amount
                            cur.execute("UPDATE savings_daily_accruals SET rate=%s, daily_amount=%s, balance=%s WHERE id=%s" % (float(effective_rate), float(correct_amount), float(running_bal), ex['id']))
                            cur.execute("UPDATE savings SET accrued_interest=accrued_interest+%s, updated_at=NOW() WHERE id=%s" % (float(diff), sid))
                            count_fixed += 1
                            total_fixed_diff += diff

                if ds in tx_by_date:
                    for amt, tt in tx_by_date[ds]:
                        if tt == 'deposit':
                            running_bal += amt
                        elif tt == 'withdrawal':
                            running_bal -= amt

                d += timedelta(days=1)

            desc_parts = []
            if count_added > 0:
                desc_parts.append('добавлено %s дн. на %s' % (count_added, float(total_added)))
            if count_fixed > 0:
                desc_parts.append('исправлено %s дн., корректировка %s' % (count_fixed, float(total_fixed_diff)))
            if desc_parts:
                desc = 'Начисление процентов за %s — %s: %s' % (fmt_date(date_from), fmt_date(date_to), '; '.join(desc_parts))
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'interest_accrual','%s')" % (sid, date_to, float(total_added + total_fixed_diff), esc(desc)))
            audit_log(cur, staff, 'backfill_accrue', 'saving', sid, '', 'Период: %s — %s, mode: %s, добавлено: %s, исправлено: %s' % (date_from, date_to, mode, count_added, count_fixed), ip)
            if count_added > 0 or count_fixed > 0:
                conn.commit()
            return {
                'success': True,
                'days_added': count_added,
                'days_fixed': count_fixed,
                'total_added': float(total_added),
                'total_fixed_diff': float(total_fixed_diff),
                'date_from': date_from,
                'date_to': date_to,
                'mode': mode,
            }

        elif action == 'reset_accruals':
            sid = int(body['saving_id'])
            date_to = body.get('date_to', date.today().isoformat())
            cur.execute("SELECT id, rate, start_date FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден'}
            s_rate = Decimal(str(sv[1]))
            s_start = str(sv[2])
            s_start_date = date.fromisoformat(s_start)
            cur.execute("SELECT effective_date, old_rate, new_rate FROM savings_rate_changes WHERE saving_id=%s ORDER BY effective_date" % sid)
            rate_changes_rows = cur.fetchall()
            rate_changes_list = [(date.fromisoformat(str(r[0])), Decimal(str(r[1])), Decimal(str(r[2]))) for r in rate_changes_rows]
            original_rate = rate_changes_list[0][1] if rate_changes_list else s_rate
            cur.execute("SELECT transaction_date, amount, transaction_type FROM savings_transactions WHERE saving_id=%s ORDER BY transaction_date, id" % sid)
            tx_rows = cur.fetchall()
            tx_by_date = {}
            for tr in tx_rows:
                td_str = str(tr[0])
                if td_str not in tx_by_date:
                    tx_by_date[td_str] = []
                tx_by_date[td_str].append((Decimal(str(tr[1])), tr[2]))
            cur.execute("SELECT amount FROM savings WHERE id=%s" % sid)
            current_amount = Decimal(str(cur.fetchone()[0]))
            initial_amount = current_amount
            for td_str in sorted(tx_by_date.keys()):
                for amt, tt in tx_by_date[td_str]:
                    if tt == 'deposit':
                        initial_amount -= amt
                    elif tt in ('withdrawal', 'partial_withdrawal'):
                        initial_amount += amt
            if initial_amount < 0:
                initial_amount = Decimal('0')
            cur.execute("DELETE FROM savings_daily_accruals WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings_transactions WHERE saving_id=%s AND transaction_type='interest_accrual'" % sid)
            running_bal = initial_amount
            d = s_start_date + timedelta(days=1)
            d_to = date.fromisoformat(date_to)
            total_accrued = Decimal('0')
            count = 0
            while d <= d_to:
                ds = d.isoformat()
                effective_rate = original_rate
                for rc_d, rc_old, rc_r in rate_changes_list:
                    if rc_d <= d:
                        effective_rate = rc_r
                if running_bal > 0:
                    daily = (running_bal * effective_rate / Decimal('100') / Decimal('365')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    if daily > 0:
                        cur.execute("INSERT INTO savings_daily_accruals (saving_id, accrual_date, balance, rate, daily_amount) VALUES (%s, '%s', %s, %s, %s)" % (sid, ds, float(running_bal), float(effective_rate), float(daily)))
                        total_accrued += daily
                        count += 1
                if ds in tx_by_date:
                    for amt, tt in tx_by_date[ds]:
                        if tt == 'deposit':
                            running_bal += amt
                        elif tt in ('withdrawal', 'partial_withdrawal'):
                            running_bal -= amt
                d += timedelta(days=1)
            cur.execute("UPDATE savings SET accrued_interest=%s, updated_at=NOW() WHERE id=%s" % (float(total_accrued), sid))
            desc = 'Пересчёт начислений %s — %s: %s дн., итого %s' % (s_start, date_to, count, float(total_accrued))
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'interest_accrual','%s')" % (sid, date_to, float(total_accrued), esc(desc)))
            audit_log(cur, staff, 'reset_accruals', 'saving', sid, '', desc, ip)
            conn.commit()
            return {'success': True, 'days': count, 'total_accrued': float(total_accrued)}

        elif action == 'partial_withdrawal':
            sid = int(body['saving_id'])
            a = Decimal(str(safe_float(body['amount'], 'сумма')))
            td = body.get('transaction_date', date.today().isoformat())
            cur.execute("SELECT current_balance, amount, min_balance_pct FROM savings WHERE id=%s AND status='active'" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден или не активен'}
            bal = Decimal(str(sv[0]))
            orig_amount = Decimal(str(sv[1]))
            mbp = Decimal(str(sv[2]))
            if mbp <= 0:
                return {'error': 'По данному договору частичное изъятие не предусмотрено'}
            min_bal = (orig_amount * mbp / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            new_bal = bal - a
            if new_bal < min_bal:
                return {'error': 'Нельзя снять больше. Неснижаемый остаток: %s руб. (текущий баланс: %s руб.)' % (float(min_bal), float(bal))}
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'partial_withdrawal','Частичное изъятие')" % (sid, td, float(a)))
            cur.execute("UPDATE savings SET current_balance=current_balance-%s, amount=amount-%s, updated_at=NOW() WHERE id=%s" % (float(a), float(a), sid))
            cur.execute("SELECT amount, rate, term_months, start_date, payout_type FROM savings WHERE id=%s" % sid)
            sv2 = cur.fetchone()
            recalc_savings_schedule(cur, sid, float(sv2[0]), float(sv2[1]), int(sv2[2]), date.fromisoformat(str(sv2[3])), sv2[4])
            audit_log(cur, staff, 'partial_withdrawal', 'saving', sid, '', 'Сумма: %s, остаток: %s' % (float(a), float(new_bal)), ip)
            conn.commit()
            return {'success': True, 'new_balance': float(new_bal), 'min_balance': float(min_bal)}

        elif action == 'modify_term':
            sid = int(body['saving_id'])
            new_term = safe_int(body.get('new_term'), 'срок')
            effective_date = body.get('effective_date', date.today().isoformat())
            cur.execute("SELECT amount, rate, start_date, payout_type, status FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден'}
            cur_status = sv[4]
            if cur_status not in ('active', 'closed'):
                return {'error': 'Срок можно менять только для активных или закрытых по сроку договоров'}
            s_amount, s_rate, s_start, s_pt = float(sv[0]), float(sv[1]), date.fromisoformat(str(sv[2])), sv[3]
            schedule = recalc_savings_schedule(cur, sid, s_amount, s_rate, new_term, s_start, s_pt)
            new_end = add_months(s_start, new_term)
            cur.execute("UPDATE savings SET term_months=%s, end_date='%s', updated_at=NOW() WHERE id=%s" % (new_term, new_end.isoformat(), sid))
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',0,'term_change','Изменение срока: %s мес. с %s, новая дата окончания: %s')" % (sid, effective_date, new_term, fmt_date(effective_date), fmt_date(new_end.isoformat())))
            reactivated = False
            if cur_status == 'closed' and new_end > date.today():
                cur.execute("UPDATE savings SET status='active', updated_at=NOW() WHERE id=%s" % sid)
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',0,'reactivation','Возобновление договора: новая дата окончания %s')" % (sid, date.today().isoformat(), fmt_date(new_end.isoformat())))
                audit_log(cur, staff, 'reactivate', 'saving', sid, '', 'Договор возобновлён (продление срока), новая дата окончания: %s' % new_end.isoformat(), ip)
                reactivated = True
            audit_log(cur, staff, 'modify_term', 'saving', sid, '', 'Новый срок: %s мес. с %s' % (new_term, effective_date), ip)
            conn.commit()
            return {'success': True, 'new_term': new_term, 'new_end_date': new_end.isoformat(), 'schedule': schedule, 'reactivated': reactivated}

        elif action == 'recalc_schedule':
            sid = int(body['saving_id'])
            cur.execute("SELECT amount, rate, term_months, start_date, payout_type FROM savings WHERE id=%s AND status='active'" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден или не активен'}
            s_amount, s_rate, s_term = float(sv[0]), float(sv[1]), int(sv[2])
            s_start, s_pt = date.fromisoformat(str(sv[3])), sv[4]
            schedule = recalc_savings_schedule(cur, sid, s_amount, s_rate, s_term, s_start, s_pt)
            new_end = add_months(s_start, s_term)
            cur.execute("UPDATE savings SET end_date='%s', updated_at=NOW() WHERE id=%s" % (new_end.isoformat(), sid))
            audit_log(cur, staff, 'recalc_schedule', 'saving', sid, '', 'Пересчёт графика', ip)
            conn.commit()
            return {'success': True, 'schedule': schedule, 'new_end_date': new_end.isoformat()}
        
        elif action == 'recalc_all_active':
            cur.execute("SELECT id, amount, rate, term_months, start_date, payout_type, contract_no FROM savings WHERE status='active'")
            active_savings = cur.fetchall()
            recalculated = 0
            errors = []
            for sv in active_savings:
                sid, s_amount, s_rate, s_term, s_start_str, s_pt, cn = sv[0], float(sv[1]), float(sv[2]), int(sv[3]), str(sv[4]), sv[5], sv[6]
                s_start = date.fromisoformat(s_start_str)
                try:
                    recalc_savings_schedule(cur, sid, s_amount, s_rate, s_term, s_start, s_pt)
                    new_end = add_months(s_start, s_term)
                    cur.execute("UPDATE savings SET end_date='%s', updated_at=NOW() WHERE id=%s" % (new_end.isoformat(), sid))
                    audit_log(cur, staff, 'recalc_schedule', 'saving', sid, cn, 'Массовый пересчёт графика', ip)
                    recalculated += 1
                except Exception as e:
                    errors.append({'contract_no': cn, 'error': str(e)})
            conn.commit()
            return {'success': True, 'recalculated': recalculated, 'total': len(active_savings), 'errors': errors}

        elif action == 'update_saving':
            sid = int(body['saving_id'])
            cur.execute("SELECT id, contract_no, member_id, amount, rate, term_months, payout_type, start_date, min_balance_pct, org_id, status FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Договор не найден'}
            old_cn = sv[1]
            old_amount = float(sv[3])
            old_rate = float(sv[4])
            old_term = int(sv[5])
            old_pt = sv[6]
            old_sd = date.fromisoformat(str(sv[7]))
            old_mbp = float(sv[8]) if sv[8] else 0
            old_org = sv[9]
            old_status = sv[10]
            cn = body.get('contract_no', old_cn).strip()
            if cn != old_cn:
                cur.execute("SELECT id FROM savings WHERE contract_no='%s' AND id!=%s" % (esc(cn), sid))
                if cur.fetchone():
                    return {'error': 'Договор с номером %s уже существует' % cn}
            new_amount = safe_float(body['amount'], 'сумма') if 'amount' in body else old_amount
            new_rate = safe_float(body['rate'], 'ставка') if 'rate' in body else old_rate
            new_term = safe_int(body['term_months'], 'срок') if 'term_months' in body else old_term
            new_pt = body.get('payout_type', old_pt)
            new_sd = date.fromisoformat(body['start_date']) if 'start_date' in body else old_sd
            new_mbp = safe_float(body.get('min_balance_pct', old_mbp), 'мин. остаток %')
            new_org = body.get('org_id', old_org)
            new_mid = int(body['member_id']) if 'member_id' in body else int(sv[2])
            new_ed = add_months(new_sd, new_term)
            cur.execute("UPDATE savings SET contract_no='%s', member_id=%s, amount=%s, rate=%s, term_months=%s, payout_type='%s', start_date='%s', end_date='%s', min_balance_pct=%s, org_id=%s, updated_at=NOW() WHERE id=%s" % (esc(cn), new_mid, new_amount, new_rate, new_term, new_pt, new_sd.isoformat(), new_ed.isoformat(), new_mbp, new_org if new_org else 'NULL', sid))
            reactivated = False
            if old_status == 'closed' and new_ed > date.today():
                cur.execute("UPDATE savings SET status='active', updated_at=NOW() WHERE id=%s" % sid)
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',0,'reactivation','Возобновление договора: новая дата окончания %s')" % (sid, date.today().isoformat(), fmt_date(new_ed.isoformat())))
                audit_log(cur, staff, 'reactivate', 'saving', sid, cn, 'Договор возобновлён (продление срока), новая дата окончания: %s' % new_ed.isoformat(), ip)
                reactivated = True
            if new_rate != old_rate:
                cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',0,'rate_change','Изменение ставки: %s%% → %s%%')" % (sid, date.today().isoformat(), old_rate, new_rate))
            if old_status == 'active' or reactivated:
                cur.execute("UPDATE savings SET current_balance=%s WHERE id=%s AND current_balance=%s" % (new_amount, sid, old_amount))
            changes = []
            if cn != old_cn:
                changes.append('номер: %s→%s' % (old_cn, cn))
            if new_amount != old_amount:
                changes.append('сумма: %s→%s' % (fmt_money(old_amount), fmt_money(new_amount)))
            if new_rate != old_rate:
                changes.append('ставка: %s%%→%s%%' % (old_rate, new_rate))
            if new_term != old_term:
                changes.append('срок: %s→%s мес.' % (old_term, new_term))
            if new_pt != old_pt:
                changes.append('выплата: %s→%s' % (old_pt, new_pt))
            if new_sd != old_sd:
                changes.append('дата начала: %s→%s' % (old_sd.isoformat(), new_sd.isoformat()))
            if new_mbp != old_mbp:
                changes.append('несниж.остаток: %s%%→%s%%' % (old_mbp, new_mbp))
            schedule = recalc_savings_schedule(cur, sid, new_amount, new_rate, new_term, new_sd, new_pt)
            audit_log(cur, staff, 'update_saving', 'saving', sid, cn, 'Изменение договора: %s' % ', '.join(changes) if changes else 'Пересчёт графика', ip)
            conn.commit()
            return {'success': True, 'schedule': schedule, 'new_end_date': new_ed.isoformat()}

        elif action == 'change_rate':
            sid = int(body['saving_id'])
            new_rate = safe_float(body.get('new_rate'), 'ставка')
            effective_date = body.get('effective_date', date.today().isoformat())
            reason = body.get('reason', '')
            cur.execute("SELECT rate, amount, term_months, start_date, payout_type FROM savings WHERE id=%s AND status='active'" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Вклад не найден или не активен'}
            old_rate = float(sv[0])
            if new_rate == old_rate:
                return {'error': 'Новая ставка совпадает с текущей'}
            created_by_id = staff.get('user_id') if staff else None
            cur.execute("INSERT INTO savings_rate_changes (saving_id, effective_date, old_rate, new_rate, reason, created_by) VALUES (%s, '%s', %s, %s, '%s', %s)" % (sid, effective_date, old_rate, new_rate, esc(reason), created_by_id or 'NULL'))
            cur.execute("UPDATE savings SET rate=%s, updated_at=NOW() WHERE id=%s" % (new_rate, sid))
            s_amount, s_term = float(sv[1]), int(sv[2])
            s_start, s_pt = date.fromisoformat(str(sv[3])), sv[4]
            schedule = recalc_savings_schedule(cur, sid, s_amount, new_rate, s_term, s_start, s_pt)
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',0,'rate_change','Изменение ставки: %s%% → %s%% с %s. %s')" % (sid, effective_date, old_rate, new_rate, fmt_date(effective_date), esc(reason)))
            audit_log(cur, staff, 'change_rate', 'saving', sid, '', 'Ставка: %s%% → %s%% с %s' % (old_rate, new_rate, effective_date), ip)
            conn.commit()
            return {'success': True, 'old_rate': old_rate, 'new_rate': new_rate, 'schedule': schedule}

        elif action == 'auto_accrue':
            sid = int(body['saving_id'])
            today = date.today()
            cur.execute("SELECT id, period_no, period_end FROM savings_schedule WHERE saving_id=%s AND status='pending' AND period_end <= '%s' ORDER BY period_no" % (sid, today.isoformat()))
            rows = cur.fetchall()
            count = 0
            for r in rows:
                cur.execute("UPDATE savings_schedule SET status='accrued' WHERE id=%s" % r[0])
                count += 1
            if count > 0:
                conn.commit()
            return {'success': True, 'accrued_count': count}

        elif action == 'update_transaction':
            tid = int(body['transaction_id'])
            cur.execute("SELECT saving_id, amount, transaction_type FROM savings_transactions WHERE id=%s" % tid)
            old = cur.fetchone()
            if not old:
                return {'error': 'Операция не найдена'}
            sid, old_amount, old_tt = old[0], Decimal(str(old[1])), old[2]

            new_date = body.get('transaction_date')
            new_amount = Decimal(str(body.get('amount', float(old_amount))))
            new_desc = body.get('description', '')
            delta = new_amount - old_amount

            upd = "amount=%s" % float(new_amount)
            if new_date:
                upd += ", transaction_date='%s'" % new_date
            if new_desc is not None:
                upd += ", description='%s'" % esc(new_desc)
            cur.execute("UPDATE savings_transactions SET %s WHERE id=%s" % (upd, tid))

            if delta != 0:
                if old_tt == 'deposit':
                    cur.execute("UPDATE savings SET current_balance=current_balance+%s, amount=amount+%s, updated_at=NOW() WHERE id=%s" % (float(delta), float(delta), sid))
                elif old_tt == 'withdrawal':
                    cur.execute("UPDATE savings SET current_balance=current_balance-%s, updated_at=NOW() WHERE id=%s" % (float(delta), sid))
                elif old_tt == 'interest_payout':
                    cur.execute("UPDATE savings SET paid_interest=paid_interest+%s, accrued_interest=accrued_interest+%s, updated_at=NOW() WHERE id=%s" % (float(delta), float(delta), sid))
            audit_log(cur, staff, 'update_transaction', 'saving', sid, '', 'Транзакция #%s: %s -> %s' % (tid, float(old_amount), float(new_amount)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_transaction':
            tid = int(body['transaction_id'])
            cur.execute("SELECT saving_id, amount, transaction_type FROM savings_transactions WHERE id=%s" % tid)
            old = cur.fetchone()
            if not old:
                return {'error': 'Операция не найдена'}
            sid, old_amount, old_tt = old[0], Decimal(str(old[1])), old[2]
            cur.execute("DELETE FROM savings_transactions WHERE id=%s" % tid)
            if old_tt == 'deposit':
                cur.execute("UPDATE savings SET current_balance=current_balance-%s, amount=amount-%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), float(old_amount), sid))
            elif old_tt == 'withdrawal':
                cur.execute("UPDATE savings SET current_balance=current_balance+%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), sid))
            elif old_tt == 'interest_payout':
                cur.execute("UPDATE savings SET paid_interest=paid_interest-%s, accrued_interest=accrued_interest-%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), float(old_amount), sid))
            elif old_tt == 'interest_accrual':
                cur.execute("UPDATE savings SET accrued_interest=accrued_interest-%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), sid))
            audit_log(cur, staff, 'delete_transaction', 'saving', sid, '', 'Удалена: %s %s' % (old_tt, float(old_amount)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_accrual':
            accrual_id = int(body['accrual_id'])
            cur.execute("SELECT saving_id, daily_amount FROM savings_daily_accruals WHERE id=%s" % accrual_id)
            row = cur.fetchone()
            if not row:
                return {'error': 'Начисление не найдено'}
            sid, daily_amt = row[0], Decimal(str(row[1]))
            cur.execute("DELETE FROM savings_daily_accruals WHERE id=%s" % accrual_id)
            cur.execute("UPDATE savings SET accrued_interest=GREATEST(0, accrued_interest-%s), updated_at=NOW() WHERE id=%s" % (float(daily_amt), sid))
            audit_log(cur, staff, 'delete_accrual', 'saving', sid, '', 'Удалено начисление %s' % float(daily_amt), ip)
            conn.commit()
            return {'success': True}

        elif action == 'clear_daily_accruals':
            sid = int(body['saving_id'])
            cur.execute("SELECT COALESCE(SUM(daily_amount),0) FROM savings_daily_accruals WHERE saving_id=%s" % sid)
            total_accrued = Decimal(str(cur.fetchone()[0]))
            cur.execute("DELETE FROM savings_daily_accruals WHERE saving_id=%s" % sid)
            cur.execute("UPDATE savings SET accrued_interest=0, updated_at=NOW() WHERE id=%s" % sid)
            audit_log(cur, staff, 'clear_daily_accruals', 'saving', sid, '', 'Удалены все начисления, сумма: %s' % float(total_accrued), ip)
            conn.commit()
            return {'success': True, 'cleared_amount': float(total_accrued)}

        elif action == 'delete_contract':
            sid = int(body['saving_id'])
            cur.execute("SELECT contract_no FROM savings WHERE id=%s" % sid)
            sr = cur.fetchone()
            if not sr:
                return {'error': 'Договор не найден'}
            cur.execute("DELETE FROM savings_transactions WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings_schedule WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings_rate_changes WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings WHERE id=%s" % sid)
            audit_log(cur, staff, 'delete_contract', 'saving', sid, sr[0], '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_all_transactions':
            sid = int(body['saving_id'])
            cur.execute("SELECT amount FROM savings WHERE id=%s" % sid)
            sr = cur.fetchone()
            if not sr:
                return {'error': 'Договор не найден'}
            cur.execute("DELETE FROM savings_transactions WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings_daily_accruals WHERE saving_id=%s" % sid)
            cur.execute("DELETE FROM savings_rate_changes WHERE saving_id=%s" % sid)
            cur.execute("UPDATE savings_schedule SET status='pending', paid_date=NULL, paid_amount=0 WHERE saving_id=%s" % sid)
            orig = float(sr[0])
            cur.execute("UPDATE savings SET current_balance=%s, accrued_interest=0, paid_interest=0, status='active', updated_at=NOW() WHERE id=%s" % (orig, sid))
            audit_log(cur, staff, 'delete_all_transactions', 'saving', sid, '', '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'early_close':
            sid_raw = body.get('saving_id')
            if isinstance(sid_raw, dict):
                sid_raw = sid_raw.get('saving_id') or sid_raw.get('id')
            if sid_raw is None:
                return {'error': 'Не указан saving_id'}
            sid = int(sid_raw)
            cur.execute("SELECT amount, accrued_interest, paid_interest, current_balance FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            oa, paid, bal = Decimal(str(sv[0])), Decimal(str(sv[2])), Decimal(str(sv[3]))
            ei = (oa * Decimal('0.001')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            overpaid = paid - ei
            fa = bal - overpaid if overpaid > 0 else bal
            cur.execute("UPDATE savings SET status='early_closed', current_balance=%s, accrued_interest=%s, updated_at=NOW() WHERE id=%s" % (float(fa), float(ei), sid))
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'early_close','Досрочное закрытие')" % (sid, date.today().isoformat(), float(fa)))
            audit_log(cur, staff, 'early_close', 'saving', sid, '', 'Возврат: %s' % float(fa), ip)
            conn.commit()
            return {'success': True, 'final_amount': float(fa), 'early_interest': float(ei)}

        elif action == 'close_by_term':
            """Закрытие договора сбережений по окончании срока"""
            sid_raw = body.get('saving_id')
            if isinstance(sid_raw, dict):
                sid_raw = sid_raw.get('saving_id') or sid_raw.get('id')
            if sid_raw is None:
                return {'error': 'Не указан saving_id'}
            sid = int(sid_raw)
            cur.execute("SELECT amount, accrued_interest, paid_interest, current_balance, end_date, status FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'statusCode': 404, 'headers': cors, 'body': json.dumps({'error': 'Договор не найден'})}
            if sv[5] != 'active':
                return {'statusCode': 400, 'headers': cors, 'body': json.dumps({'error': 'Договор уже закрыт'})}
            bal = Decimal(str(sv[3]))
            end_date = str(sv[4]) if sv[4] else date.today().isoformat()
            cur.execute("SELECT COALESCE(SUM(daily_amount),0) FROM savings_daily_accruals WHERE saving_id=%s AND accrual_date<='%s'" % (sid, end_date))
            accrued = Decimal(str(cur.fetchone()[0]))
            fa = bal + accrued
            cur.execute("UPDATE savings SET status='closed', current_balance=%s, accrued_interest=0, updated_at=NOW() WHERE id=%s" % (float(fa), sid))
            cur.execute("INSERT INTO savings_transactions (saving_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'closing','Закрытие по окончании срока')" % (sid, date.today().isoformat(), float(fa)))
            audit_log(cur, staff, 'close_by_term', 'saving', sid, '', 'Возврат: %s (тело + %% до %s)' % (float(fa), end_date), ip)
            conn.commit()
            return {'success': True, 'final_amount': float(fa), 'accrued_paid': float(accrued)}

        elif action == 'final_payout':
            """Выплата остатка по уже закрытому/досрочно закрытому договору — обнуление баланса и процентов"""
            sid = int(body['saving_id'])
            payout_date = body.get('payout_date', date.today().isoformat())
            note = body.get('note', '')
            cur.execute("SELECT id, contract_no, current_balance, accrued_interest, status FROM savings WHERE id=%s" % sid)
            sv = cur.fetchone()
            if not sv:
                return {'error': 'Договор не найден'}
            sid, contract_no, balance, accrued, status = sv
            balance = Decimal(str(balance))
            accrued = Decimal(str(accrued or 0))
            total = balance + accrued
            if status not in ('closed', 'early_closed'):
                return {'error': 'Выплата остатка доступна только для закрытых договоров'}
            if total <= 0:
                return {'error': 'Баланс договора уже равен нулю'}
            desc = ('Выплата остатка при закрытии' + ('. ' + note if note else ''))
            cur.execute(
                "INSERT INTO savings_transactions (saving_id, transaction_date, amount, transaction_type, description) VALUES (%s, '%s', %s, 'final_payout', '%s')" % (
                    sid, payout_date, float(total), desc.replace("'", "''")
                )
            )
            cur.execute("UPDATE savings SET current_balance=0, accrued_interest=0, updated_at=NOW() WHERE id=%s" % sid)
            audit_log(cur, staff, 'final_payout', 'saving', sid, contract_no,
                'Выплата остатка %s руб. (баланс: %s + %% %s) (%s)' % (float(total), float(balance), float(accrued), payout_date), ip)
            conn.commit()
            return {'success': True, 'amount': float(total)}

        elif action == 'set_auto_accrual':
            """Включение/выключение автоматического начисления процентов по сбережениям"""
            if staff and staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может менять настройку'}
            enabled = bool(body.get('enabled'))
            val = 'on' if enabled else 'off'
            cur.execute("""
                INSERT INTO system_settings (key, value) VALUES ('savings_auto_accrual', '%s')
                ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()
            """ % val)
            audit_log(cur, staff, 'set_auto_accrual', 'saving', 0, '',
                'Автоначисление процентов по сбережениям: %s' % ('включено' if enabled else 'выключено'), ip)
            conn.commit()
            return {'success': True, 'auto_accrual_enabled': enabled}

        elif action == 'delete_accruals_by_date':
            """Удаление начислений процентов по сбережениям за конкретную дату с откатом accrued_interest"""
            if staff and staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может удалять начисления'}
            acc_date = body.get('accrual_date', '')
            if not acc_date:
                return {'error': 'Не указана дата начисления'}
            cur.execute("SELECT COUNT(*), COALESCE(SUM(daily_amount),0) FROM savings_daily_accruals WHERE accrual_date='%s'" % esc(acc_date))
            cnt_row = cur.fetchone()
            del_count = int(cnt_row[0])
            del_total = float(cnt_row[1])
            cur.execute("""
                UPDATE savings s
                SET accrued_interest = GREATEST(COALESCE(s.accrued_interest, 0) - sub.amt, 0), updated_at = NOW()
                FROM (
                    SELECT saving_id, SUM(daily_amount) AS amt
                    FROM savings_daily_accruals WHERE accrual_date='%s' GROUP BY saving_id
                ) sub
                WHERE s.id = sub.saving_id
            """ % esc(acc_date))
            cur.execute("DELETE FROM savings_daily_accruals WHERE accrual_date='%s'" % esc(acc_date))
            audit_log(cur, staff, 'delete_accruals', 'saving', 0, '',
                'Удалены начисления за %s: %d записей на сумму %s руб.' % (acc_date, del_count, del_total), ip)
            conn.commit()
            return {'success': True, 'deleted': del_count, 'total': del_total, 'date': acc_date}

def handle_shares(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        action = params.get('action', 'list')
        if action == 'detail':
            acc = query_one(cur, "SELECT * FROM share_accounts WHERE id=%s" % params['id'])
            if not acc: return None
            cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % acc['member_id'])
            nr = cur.fetchone()
            acc['member_name'] = nr[0] if nr else ''
            if acc.get('org_id'):
                org_row = query_one(cur, "SELECT name, short_name FROM organizations WHERE id=%s" % acc['org_id'])
                acc['org_name'] = org_row['name'] if org_row else ''
                acc['org_short_name'] = org_row['short_name'] if org_row else ''
            acc['transactions'] = query_rows(cur, "SELECT * FROM share_transactions WHERE account_id=%s ORDER BY transaction_date DESC" % params['id'])
            return acc
        else:
            return query_rows(cur, """
                SELECT sa.id, sa.account_no, sa.balance, sa.total_in, sa.total_out, sa.status, sa.created_at, sa.updated_at,
                       sa.org_id,
                       CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                            ELSE m.company_name END as member_name, m.id as member_id,
                       o.name as org_name, o.short_name as org_short_name
                FROM share_accounts sa JOIN members m ON m.id=sa.member_id
                LEFT JOIN organizations o ON o.id=sa.org_id
                ORDER BY sa.created_at DESC
            """)

    elif method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            mid = int(body['member_id'])
            a = safe_float(body.get('amount', 0), 'сумма')
            org_id = body.get('org_id')
            cur.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM share_accounts")
            ni = cur.fetchone()[0]
            ano = 'ПС-%06d' % ni
            cur.execute("INSERT INTO share_accounts (account_no,member_id,balance,total_in,org_id) VALUES ('%s',%s,%s,%s,%s) RETURNING id, account_no" % (ano, mid, a, a, org_id if org_id else 'NULL'))
            result = cur.fetchone()
            if a > 0:
                cur.execute("INSERT INTO share_transactions (account_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'in','Первоначальный паевой взнос')" % (result[0], date.today().isoformat(), a))
            audit_log(cur, staff, 'create', 'share', result[0], ano, 'Сумма: %s' % a, ip)
            conn.commit()
            return {'id': result[0], 'account_no': result[1]}
        elif action == 'transaction':
            aid = int(body['account_id'])
            a = safe_float(body['amount'], 'сумма')
            tt = body['transaction_type']
            td = body.get('transaction_date', date.today().isoformat())
            d = body.get('description', '')
            if tt == 'in':
                cur.execute("UPDATE share_accounts SET balance=balance+%s, total_in=total_in+%s, updated_at=NOW() WHERE id=%s" % (a, a, aid))
            else:
                cur.execute("SELECT balance FROM share_accounts WHERE id=%s" % aid)
                if float(cur.fetchone()[0]) < a:
                    return {'error': 'Недостаточно средств'}
                cur.execute("UPDATE share_accounts SET balance=balance-%s, total_out=total_out+%s, updated_at=NOW() WHERE id=%s" % (a, a, aid))
            cur.execute("INSERT INTO share_transactions (account_id,transaction_date,amount,transaction_type,description) VALUES (%s,'%s',%s,'%s','%s')" % (aid, td, a, tt, esc(d)))
            tt_label = 'Внесение' if tt == 'in' else 'Выплата'
            audit_log(cur, staff, 'transaction', 'share', aid, '', '%s: %s' % (tt_label, a), ip)
            conn.commit()
            return {'success': True}

        elif action == 'update_transaction':
            tid = int(body['transaction_id'])
            cur.execute("SELECT account_id, amount, transaction_type FROM share_transactions WHERE id=%s" % tid)
            old = cur.fetchone()
            if not old:
                return {'error': 'Операция не найдена'}
            aid, old_amount, old_tt = old[0], Decimal(str(old[1])), old[2]
            new_amount = Decimal(str(body.get('amount', float(old_amount))))
            new_date = body.get('transaction_date')
            new_desc = body.get('description', '')
            delta = new_amount - old_amount
            upd = "amount=%s" % float(new_amount)
            if new_date:
                upd += ", transaction_date='%s'" % new_date
            if new_desc is not None:
                upd += ", description='%s'" % esc(new_desc)
            cur.execute("UPDATE share_transactions SET %s WHERE id=%s" % (upd, tid))
            if delta != 0:
                if old_tt == 'in':
                    cur.execute("UPDATE share_accounts SET balance=balance+%s, total_in=total_in+%s, updated_at=NOW() WHERE id=%s" % (float(delta), float(delta), aid))
                else:
                    cur.execute("UPDATE share_accounts SET balance=balance-%s, total_out=total_out+%s, updated_at=NOW() WHERE id=%s" % (float(delta), float(delta), aid))
            audit_log(cur, staff, 'update_transaction', 'share', aid, '', 'Транзакция #%s: %s -> %s' % (tid, float(old_amount), float(new_amount)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_transaction':
            tid = int(body['transaction_id'])
            cur.execute("SELECT account_id, amount, transaction_type FROM share_transactions WHERE id=%s" % tid)
            old = cur.fetchone()
            if not old:
                return {'error': 'Операция не найдена'}
            aid, old_amount, old_tt = old[0], Decimal(str(old[1])), old[2]
            cur.execute("DELETE FROM share_transactions WHERE id=%s" % tid)
            if old_tt == 'in':
                cur.execute("UPDATE share_accounts SET balance=balance-%s, total_in=total_in-%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), float(old_amount), aid))
            else:
                cur.execute("UPDATE share_accounts SET balance=balance+%s, total_out=total_out-%s, updated_at=NOW() WHERE id=%s" % (float(old_amount), float(old_amount), aid))
            audit_log(cur, staff, 'delete_transaction', 'share', aid, '', 'Удалена: %s %s' % (old_tt, float(old_amount)), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_account':
            aid = int(body['account_id'])
            cur.execute("SELECT account_no FROM share_accounts WHERE id=%s" % aid)
            ar = cur.fetchone()
            if not ar:
                return {'error': 'Счёт не найден'}
            cur.execute("DELETE FROM share_transactions WHERE account_id=%s" % aid)
            cur.execute("DELETE FROM share_accounts WHERE id=%s" % aid)
            audit_log(cur, staff, 'delete_account', 'share', aid, ar[0], '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete_all_transactions':
            aid = int(body['account_id'])
            cur.execute("SELECT id FROM share_accounts WHERE id=%s" % aid)
            if not cur.fetchone():
                return {'error': 'Счёт не найден'}
            cur.execute("DELETE FROM share_transactions WHERE account_id=%s" % aid)
            cur.execute("UPDATE share_accounts SET balance=0, total_in=0, total_out=0, updated_at=NOW() WHERE id=%s" % aid)
            audit_log(cur, staff, 'delete_all_transactions', 'share', aid, '', '', ip)
            conn.commit()
            return {'success': True}

def fmt_date(d):
    if not d:
        return ''
    if isinstance(d, str):
        parts = d.split('-')
        if len(parts) == 3:
            return '%s.%s.%s' % (parts[2], parts[1], parts[0])
        return d
    return d.strftime('%d.%m.%Y')

def fmt_money(n):
    if n is None:
        return '0.00'
    return '{:,.2f}'.format(float(n)).replace(',', ' ')

_font_registered = False

def register_cyrillic_font():
    global _font_registered
    if _font_registered:
        return 'DejaVuSans', 'DejaVuSans-Bold'
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    paths = [
        ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'),
        ('/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf', '/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf'),
    ]
    for reg_path, bold_path in paths:
        if os.path.exists(reg_path):
            pdfmetrics.registerFont(TTFont('DejaVuSans', reg_path))
            pdfmetrics.registerFont(TTFont('DejaVuSans-Bold', bold_path if os.path.exists(bold_path) else reg_path))
            _font_registered = True
            return 'DejaVuSans', 'DejaVuSans-Bold'
    import urllib.request
    for name, fn in [('DejaVuSans', 'DejaVuSans.ttf'), ('DejaVuSans-Bold', 'DejaVuSans-Bold.ttf')]:
        tmp = '/tmp/%s' % fn
        if not os.path.exists(tmp):
            urllib.request.urlretrieve('https://raw.githubusercontent.com/prawnpdf/prawn/master/data/fonts/%s' % fn, tmp)
        pdfmetrics.registerFont(TTFont(name, tmp))
    _font_registered = True
    return 'DejaVuSans', 'DejaVuSans-Bold'

_logo_cache = {}
_DEFAULT_LOGO_URL = 'https://cdn.poehali.dev/projects/e404b5e6-12a9-4922-a20d-e3c26e46e7a6/bucket/39b830d8-2ba0-408a-8ced-fe6a9eaf99e4.jpg'

def get_logo_path(logo_url=None):
    import urllib.request
    url = logo_url or _DEFAULT_LOGO_URL
    if url in _logo_cache and os.path.exists(_logo_cache[url]):
        return _logo_cache[url]
    ext = url.rsplit('.', 1)[-1] if '.' in url.split('/')[-1] else 'jpg'
    h = hashlib.md5(url.encode()).hexdigest()[:10]
    p = '/tmp/logo_%s.%s' % (h, ext)
    if not os.path.exists(p):
        urllib.request.urlretrieve(url, p)
    _logo_cache[url] = p
    return p

_img_cache = {}

def get_image_path(url):
    if not url:
        return None
    if url in _img_cache and os.path.exists(_img_cache[url]):
        return _img_cache[url]
    ext = url.rsplit('.', 1)[-1] if '.' in url.split('/')[-1] else 'png'
    h = hashlib.md5(url.encode()).hexdigest()[:10]
    p = '/tmp/img_%s.%s' % (h, ext)
    if not os.path.exists(p):
        try:
            urllib.request.urlretrieve(url, p)
        except Exception:
            return None
    _img_cache[url] = p
    return p

def build_pdf_signature_block(font_r, font_b, org):
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle, Paragraph, Spacer, Image
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors

    if not org:
        return []
    sig_url = org.get('signature_url') or ''
    stamp_url = org.get('stamp_url') or ''
    director_fio = org.get('director_fio') or ''
    director_position = org.get('director_position') or 'Директор'

    if not sig_url and not stamp_url and not director_fio:
        return []

    elements = []
    elements.append(Spacer(1, 12))

    pos_style = ParagraphStyle('PS', fontName=font_r, fontSize=8, textColor=colors.HexColor('#666666'))
    name_style = ParagraphStyle('NS', fontName=font_b, fontSize=9, textColor=colors.HexColor('#333333'))

    sig_path = get_image_path(sig_url) if sig_url else None
    stamp_path = get_image_path(stamp_url) if stamp_url else None

    row_data = []
    col_widths = []

    if stamp_path:
        stamp_img = Image(stamp_path, width=40*mm, height=40*mm)
        row_data.append(stamp_img)
        col_widths.append(45*mm)
    else:
        row_data.append('')
        col_widths.append(5*mm)

    if sig_path:
        sig_img = Image(sig_path, width=30*mm, height=15*mm)
        row_data.append(sig_img)
        col_widths.append(35*mm)
    else:
        row_data.append('________________')
        col_widths.append(35*mm)

    fio_block = []
    if director_position:
        fio_block.append(Paragraph(director_position, pos_style))
    if director_fio:
        fio_block.append(Paragraph(director_fio, name_style))
    from reportlab.platypus import KeepTogether
    row_data.append(fio_block if fio_block else '')
    col_widths.append(100*mm)

    t = Table([row_data], colWidths=col_widths)
    t.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    elements.append(t)
    return elements

def load_org_settings(cur):
    cur.execute("SELECT key, value FROM organization_settings ORDER BY id")
    rows = cur.fetchall()
    return {r[0]: r[1] for r in rows}

def build_pdf_header(font_r, font_b, org=None):
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle, Paragraph, Spacer, Image
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_LEFT

    if org is None:
        org = {}
    org_name = org.get('name') or 'КПК «ЭКСПЕРТ ФИНАНС»'
    org_phone = org.get('phone') or '8 (800) 700-89-09'
    contacts = []
    if org.get('website'):
        contacts.append('Сайт: %s' % org['website'])
    if org.get('email'):
        contacts.append('Email: %s' % org['email'])
    if org.get('telegram'):
        contacts.append('Telegram: %s' % org['telegram'])
    if org.get('max_messenger'):
        contacts.append('Max: %s' % org['max_messenger'])
    if not contacts:
        contacts = ['Сайт: nfofinans.ru', 'Email: info@sll-expert.ru', 'Telegram: @nfofinans_161']
    contacts_line = '    '.join(contacts)

    logo_url = org.get('logo_url') or None
    logo_path = get_logo_path(logo_url)
    logo = Image(logo_path, width=24*mm, height=24*mm)

    name_s = ParagraphStyle('HN', fontName=font_b, fontSize=12, leading=14, textColor=colors.HexColor('#1a3c5e'))
    slogan_s = ParagraphStyle('HS', fontName=font_r, fontSize=7, leading=9, textColor=colors.HexColor('#888888'), spaceAfter=1)
    phone_s = ParagraphStyle('HP', fontName=font_b, fontSize=9, leading=11, textColor=colors.HexColor('#333333'), spaceAfter=1)
    contact_s = ParagraphStyle('HC', fontName=font_r, fontSize=6.5, leading=9, textColor=colors.HexColor('#555555'))

    inner_data = [
        [Paragraph(org_name, name_s)],
        [Paragraph('Работаем с финансами, думаем о людях', slogan_s)],
        [Paragraph('Тел: %s' % org_phone, phone_s)],
        [Paragraph(contacts_line, contact_s)],
    ]
    inner = Table(inner_data, colWidths=[None])
    inner.setStyle(TableStyle([
        ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
    ]))

    header = Table([[logo, inner]], colWidths=[28*mm, None])
    header.setStyle(TableStyle([
        ('VALIGN', (0, 0), (0, 0), 'TOP'), ('VALIGN', (1, 0), (1, 0), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))

    line_data = [['']]
    line = Table(line_data, colWidths=[186*mm])
    line.setStyle(TableStyle([
        ('LINEBELOW', (0, 0), (-1, -1), 0.8, colors.HexColor('#2e5d8a')),
        ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))

    return [header, Spacer(1, 3), line, Spacer(1, 8)]

def build_xlsx_header(ws, org=None):
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.drawing.image import Image as XlImage

    if org is None:
        org = {}
    org_name = org.get('name') or 'КПК «ЭКСПЕРТ ФИНАНС»'
    org_phone = org.get('phone') or '8 (800) 700-89-09'
    contacts = []
    if org.get('website'):
        contacts.append('Сайт: %s' % org['website'])
    if org.get('email'):
        contacts.append('Email: %s' % org['email'])
    if org.get('telegram'):
        contacts.append('Telegram: %s' % org['telegram'])
    if org.get('max_messenger'):
        contacts.append('Max: %s' % org['max_messenger'])
    if not contacts:
        contacts = ['Сайт: nfofinans.ru', 'Email: info@sll-expert.ru', 'Telegram: @nfofinans_161']
    contacts_line = '    '.join(contacts)

    logo_url = org.get('logo_url') or None
    logo_path = get_logo_path(logo_url)
    img = XlImage(logo_path)
    img.width = 80
    img.height = 80
    ws.add_image(img, 'A1')
    ws.row_dimensions[1].height = 20
    ws.row_dimensions[2].height = 20
    ws.row_dimensions[3].height = 15
    ws.row_dimensions[4].height = 15
    ws.row_dimensions[5].height = 12
    ws.merge_cells('B1:F2')
    ws['B1'] = org_name
    ws['B1'].font = Font(bold=True, size=14, color='1a3c5e')
    ws['B1'].alignment = Alignment(vertical='center')
    ws['B3'] = 'Работаем с финансами, думаем о людях'
    ws['B3'].font = Font(italic=True, size=8, color='888888')
    ws['B4'] = 'Тел: %s' % org_phone
    ws['B4'].font = Font(bold=True, size=9, color='333333')
    ws['B5'] = contacts_line
    ws['B5'].font = Font(size=7, color='555555')
    line_border = Border(bottom=Side(style='medium', color='2e5d8a'))
    for col in range(1, 8):
        ws.cell(row=6, column=col).border = line_border
    ws.row_dimensions[6].height = 5
    return 8

def generate_loan_xlsx(loan, schedule, payments, member_name, org=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Выписка по займу'

    thin = Side(style='thin')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_font = Font(bold=True, size=11)
    title_font = Font(bold=True, size=14)
    header_fill = PatternFill(start_color='E2EFDA', end_color='E2EFDA', fill_type='solid')

    row = build_xlsx_header(ws, org)

    ws.merge_cells('A%d:F%d' % (row, row))
    ws['A%d' % row] = 'Выписка по договору займа %s' % loan.get('contract_no', '')
    ws['A%d' % row].font = title_font
    row += 2

    ws['A%d' % row] = 'Пайщик:'
    ws['B%d' % row] = member_name
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Сумма займа:'
    ws['B%d' % row] = '%s руб.' % fmt_money(loan.get('amount'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Ставка:'
    ws['B%d' % row] = '%s%% годовых' % loan.get('rate', '')
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Срок:'
    ws['B%d' % row] = '%s мес.' % loan.get('term_months', '')
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Период:'
    ws['B%d' % row] = '%s — %s' % (fmt_date(loan.get('start_date')), fmt_date(loan.get('end_date')))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Остаток:'
    ws['B%d' % row] = '%s руб.' % fmt_money(loan.get('balance'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Статус:'
    status_map = {'active': 'Активен', 'closed': 'Закрыт', 'overdue': 'Просрочен'}
    ws['B%d' % row] = status_map.get(loan.get('status', ''), loan.get('status', ''))
    ws['A%d' % row].font = Font(bold=True)
    row += 2

    ws.column_dimensions['A'].width = 18
    ws.column_dimensions['B'].width = 20
    ws.column_dimensions['C'].width = 18
    ws.column_dimensions['D'].width = 18
    ws.column_dimensions['E'].width = 18
    ws.column_dimensions['F'].width = 18
    ws.column_dimensions['G'].width = 14

    ws.merge_cells('A%d:G%d' % (row, row))
    ws['A%d' % row] = 'ГРАФИК ПЛАТЕЖЕЙ'
    ws['A%d' % row].font = Font(bold=True, size=12)
    row += 1

    sched_headers = ['№', 'Дата', 'Платёж', 'Осн. долг', 'Проценты', 'Остаток', 'Статус']
    for ci, h in enumerate(sched_headers, 1):
        c = ws.cell(row=row, column=ci, value=h)
        c.font = header_font
        c.fill = header_fill
        c.border = border
        c.alignment = Alignment(horizontal='center')
    row += 1

    status_labels = {'pending': 'Ожидается', 'paid': 'Оплачен', 'partial': 'Частично', 'overdue': 'Просрочен'}
    for item in schedule:
        ws.cell(row=row, column=1, value=item.get('payment_no')).border = border
        ws.cell(row=row, column=2, value=fmt_date(item.get('payment_date'))).border = border
        ws.cell(row=row, column=3, value=float(item.get('payment_amount', 0))).border = border
        ws.cell(row=row, column=3).number_format = '#,##0.00'
        ws.cell(row=row, column=4, value=float(item.get('principal_amount', 0))).border = border
        ws.cell(row=row, column=4).number_format = '#,##0.00'
        ws.cell(row=row, column=5, value=float(item.get('interest_amount', 0))).border = border
        ws.cell(row=row, column=5).number_format = '#,##0.00'
        ws.cell(row=row, column=6, value=float(item.get('balance_after', 0))).border = border
        ws.cell(row=row, column=6).number_format = '#,##0.00'
        ws.cell(row=row, column=7, value=status_labels.get(item.get('status', 'pending'), item.get('status', ''))).border = border
        row += 1

    total_payment = sum(float(i.get('payment_amount', 0)) for i in schedule)
    total_principal = sum(float(i.get('principal_amount', 0)) for i in schedule)
    total_interest = sum(float(i.get('interest_amount', 0)) for i in schedule)
    ws.cell(row=row, column=1, value='ИТОГО').font = Font(bold=True)
    ws.cell(row=row, column=1).border = border
    ws.cell(row=row, column=2).border = border
    ws.cell(row=row, column=3, value=total_payment).border = border
    ws.cell(row=row, column=3).number_format = '#,##0.00'
    ws.cell(row=row, column=3).font = Font(bold=True)
    ws.cell(row=row, column=4, value=total_principal).border = border
    ws.cell(row=row, column=4).number_format = '#,##0.00'
    ws.cell(row=row, column=5, value=total_interest).border = border
    ws.cell(row=row, column=5).number_format = '#,##0.00'
    ws.cell(row=row, column=6).border = border
    ws.cell(row=row, column=7).border = border
    row += 2

    if payments:
        ws.merge_cells('A%d:F%d' % (row, row))
        ws['A%d' % row] = 'ИСТОРИЯ ПЛАТЕЖЕЙ'
        ws['A%d' % row].font = Font(bold=True, size=12)
        row += 1

        pay_headers = ['Дата', 'Сумма', 'Осн. долг', 'Проценты', 'Штрафы', 'Тип']
        for ci, h in enumerate(pay_headers, 1):
            c = ws.cell(row=row, column=ci, value=h)
            c.font = header_font
            c.fill = header_fill
            c.border = border
            c.alignment = Alignment(horizontal='center')
        row += 1

        for p in payments:
            ws.cell(row=row, column=1, value=fmt_date(p.get('payment_date'))).border = border
            ws.cell(row=row, column=2, value=float(p.get('amount', 0))).border = border
            ws.cell(row=row, column=2).number_format = '#,##0.00'
            ws.cell(row=row, column=3, value=float(p.get('principal_part', 0))).border = border
            ws.cell(row=row, column=3).number_format = '#,##0.00'
            ws.cell(row=row, column=4, value=float(p.get('interest_part', 0))).border = border
            ws.cell(row=row, column=4).number_format = '#,##0.00'
            ws.cell(row=row, column=5, value=float(p.get('penalty_part', 0))).border = border
            ws.cell(row=row, column=5).number_format = '#,##0.00'
            type_labels = {'regular': 'Обычный', 'early_full': 'Досрочное полное', 'early_partial': 'Досрочное частичное'}
            ws.cell(row=row, column=6, value=type_labels.get(p.get('payment_type', ''), p.get('payment_type', ''))).border = border
            row += 1

    row += 1
    ws['A%d' % row] = 'Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M')
    ws['A%d' % row].font = Font(italic=True, color='666666')

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_loan_pdf(loan, schedule, payments, member_name, org=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=12*mm, rightMargin=12*mm, topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=4, textColor=colors.HexColor('#1a3c5e'))
    sub_style = ParagraphStyle('S', fontName=font_b, fontSize=10, spaceAfter=4, spaceBefore=8, textColor=colors.HexColor('#2e5d8a'))
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)

    story.append(Paragraph('Выписка по договору займа %s' % loan.get('contract_no', ''), title_style))
    story.append(Spacer(1, 4))

    status_map = {'active': 'Активен', 'closed': 'Закрыт', 'overdue': 'Просрочен'}
    info_data = [
        ['Пайщик:', member_name, 'Сумма:', '%s руб.' % fmt_money(loan.get('amount'))],
        ['Ставка:', '%s%% годовых' % loan.get('rate', ''), 'Срок:', '%s мес.' % loan.get('term_months', '')],
        ['Период:', '%s — %s' % (fmt_date(loan.get('start_date')), fmt_date(loan.get('end_date'))), 'Остаток:', '%s руб.' % fmt_money(loan.get('balance'))],
        ['Статус:', status_map.get(loan.get('status', ''), loan.get('status', '')), '', ''],
    ]
    info_table = Table(info_data, colWidths=[55, 150, 55, 150])
    info_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('FONTNAME', (0, 0), (0, -1), font_b), ('FONTNAME', (2, 0), (2, -1), font_b),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2), ('TOPPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 6))

    story.append(Paragraph('График платежей', sub_style))
    sched_data = [['№', 'Дата', 'Платёж', 'Осн. долг', 'Проценты', 'Остаток', 'Статус']]
    status_labels = {'pending': 'Ожидается', 'paid': 'Оплачен', 'partial': 'Частично', 'overdue': 'Просрочен'}
    for item in schedule:
        sched_data.append([
            str(item.get('payment_no', '')), fmt_date(item.get('payment_date')),
            fmt_money(item.get('payment_amount', 0)), fmt_money(item.get('principal_amount', 0)),
            fmt_money(item.get('interest_amount', 0)), fmt_money(item.get('balance_after', 0)),
            status_labels.get(item.get('status', 'pending'), item.get('status', '')),
        ])
    total_payment = sum(float(i.get('payment_amount', 0)) for i in schedule)
    total_principal = sum(float(i.get('principal_amount', 0)) for i in schedule)
    total_interest = sum(float(i.get('interest_amount', 0)) for i in schedule)
    sched_data.append(['ИТОГО', '', fmt_money(total_payment), fmt_money(total_principal), fmt_money(total_interest), '', ''])

    cw = [22, 58, 68, 68, 60, 68, 58]
    st = Table(sched_data, colWidths=cw, repeatRows=1)
    st.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f0')),
        ('FONTNAME', (0, -1), (-1, -1), font_b), ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#eef2f7')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
        ('ALIGN', (0, 0), (0, -1), 'CENTER'), ('ALIGN', (2, 0), (5, -1), 'RIGHT'),
        ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8f9fb')]),
    ]))
    story.append(st)

    if payments:
        story.append(Spacer(1, 6))
        story.append(Paragraph('История платежей', sub_style))
        pay_data = [['Дата', 'Сумма', 'Осн. долг', 'Проценты', 'Штрафы', 'Тип']]
        type_labels = {'regular': 'Обычный', 'early_full': 'Досрочное полное', 'early_partial': 'Досрочное частичное'}
        for p in payments:
            pay_data.append([
                fmt_date(p.get('payment_date')), fmt_money(p.get('amount', 0)),
                fmt_money(p.get('principal_part', 0)), fmt_money(p.get('interest_part', 0)),
                fmt_money(p.get('penalty_part', 0)),
                type_labels.get(p.get('payment_type', ''), p.get('payment_type', '')),
            ])
        pt = Table(pay_data, colWidths=[58, 68, 68, 60, 60, 100], repeatRows=1)
        pt.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
            ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
            ('ALIGN', (1, 0), (4, -1), 'RIGHT'),
            ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8f9fb')]),
        ]))
        story.append(pt)

    story.append(Spacer(1, 12))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))

    doc.build(story)
    return buf.getvalue()

def generate_savings_xlsx(saving, schedule, transactions, member_name, org=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Выписка по паевому счету'

    thin = Side(style='thin')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_font = Font(bold=True, size=11)
    header_fill = PatternFill(start_color='D6EAF8', end_color='D6EAF8', fill_type='solid')

    row = build_xlsx_header(ws, org)

    ws.merge_cells('A%d:F%d' % (row, row))
    ws['A%d' % row] = 'Выписка по договору паевого счета %s' % saving.get('contract_no', '')
    ws['A%d' % row].font = Font(bold=True, size=14)
    row += 2

    ws['A%d' % row] = 'Пайщик:'
    ws['B%d' % row] = member_name
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Баланс паевого счета:'
    ws['B%d' % row] = '%s руб.' % fmt_money(saving.get('amount'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Срок:'
    ws['B%d' % row] = '%s мес.' % saving.get('term_months', '')
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Период:'
    ws['B%d' % row] = '%s — %s' % (fmt_date(saving.get('start_date')), fmt_date(saving.get('end_date')))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Начислено дохода:'
    ws['B%d' % row] = '%s руб.' % fmt_money(saving.get('accrued_interest'))
    ws['A%d' % row].font = Font(bold=True)
    row += 2

    ws.column_dimensions['A'].width = 28
    ws.column_dimensions['B'].width = 22
    ws.column_dimensions['C'].width = 18
    ws.column_dimensions['D'].width = 18
    ws.column_dimensions['E'].width = 18

    ws['A%d' % row] = 'ГРАФИК ДОХОДНОСТИ'
    ws['A%d' % row].font = Font(bold=True, size=12)
    row += 1

    headers = ['№', 'Начало', 'Окончание', 'Доход', 'Накоплено', 'Баланс']
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=ci, value=h)
        c.font = header_font
        c.fill = header_fill
        c.border = border
        c.alignment = Alignment(horizontal='center')
    row += 1

    for item in schedule:
        ws.cell(row=row, column=1, value=item.get('period_no')).border = border
        ws.cell(row=row, column=2, value=fmt_date(item.get('period_start'))).border = border
        ws.cell(row=row, column=3, value=fmt_date(item.get('period_end'))).border = border
        ws.cell(row=row, column=4, value=float(item.get('interest_amount', 0))).border = border
        ws.cell(row=row, column=4).number_format = '#,##0.00'
        ws.cell(row=row, column=5, value=float(item.get('cumulative_interest', 0))).border = border
        ws.cell(row=row, column=5).number_format = '#,##0.00'
        ws.cell(row=row, column=6, value=float(item.get('balance_after', 0))).border = border
        ws.cell(row=row, column=6).number_format = '#,##0.00'
        row += 1

    if transactions:
        row += 1
        ws['A%d' % row] = 'ОПЕРАЦИИ'
        ws['A%d' % row].font = Font(bold=True, size=12)
        row += 1
        t_headers = ['Дата', 'Сумма', 'Тип']
        for ci, h in enumerate(t_headers, 1):
            c = ws.cell(row=row, column=ci, value=h)
            c.font = header_font
            c.fill = header_fill
            c.border = border
        row += 1
        type_labels = {'opening': 'Открытие', 'deposit': 'Пополнение', 'withdrawal': 'Частичное изъятие', 'interest_payout': 'Выплата дохода', 'interest_accrual': 'Начисление дохода', 'term_change': 'Изменение срока', 'rate_change': 'Изменение доходности', 'early_close': 'Досрочное закрытие', 'closing': 'Закрытие'}
        for t in transactions:
            ws.cell(row=row, column=1, value=fmt_date(t.get('transaction_date'))).border = border
            ws.cell(row=row, column=2, value=float(t.get('amount', 0))).border = border
            ws.cell(row=row, column=2).number_format = '#,##0.00'
            ws.cell(row=row, column=3, value=type_labels.get(t.get('transaction_type', ''), t.get('transaction_type', ''))).border = border
            row += 1

    row += 1
    ws['A%d' % row] = 'Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M')
    ws['A%d' % row].font = Font(italic=True, color='666666')

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_savings_pdf(saving, schedule, transactions, member_name, org=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=12*mm, rightMargin=12*mm, topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=4, textColor=colors.HexColor('#1a3c5e'))
    sub_style = ParagraphStyle('S', fontName=font_b, fontSize=10, spaceAfter=4, spaceBefore=8, textColor=colors.HexColor('#2e5d8a'))
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)

    story.append(Paragraph('Выписка по договору паевого счета %s' % saving.get('contract_no', ''), title_style))
    story.append(Spacer(1, 4))

    info = [
        ['Пайщик:', member_name, 'Баланс паевого счета:', '%s руб.' % fmt_money(saving.get('amount'))],
        ['Срок:', '%s мес.' % saving.get('term_months', ''), 'Начислено дохода:', '%s руб.' % fmt_money(saving.get('accrued_interest'))],
        ['Период:', '%s — %s' % (fmt_date(saving.get('start_date')), fmt_date(saving.get('end_date'))), '', ''],
    ]
    it = Table(info, colWidths=[55, 150, 110, 130])
    it.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('FONTNAME', (0, 0), (0, -1), font_b), ('FONTNAME', (2, 0), (2, -1), font_b),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2), ('TOPPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(it)
    story.append(Spacer(1, 6))

    story.append(Paragraph('График доходности', sub_style))
    sdata = [['№', 'Начало', 'Окончание', 'Доход', 'Накоплено', 'Баланс']]
    for item in schedule:
        sdata.append([str(item.get('period_no', '')), fmt_date(item.get('period_start')), fmt_date(item.get('period_end')),
                       fmt_money(item.get('interest_amount', 0)), fmt_money(item.get('cumulative_interest', 0)), fmt_money(item.get('balance_after', 0))])
    st = Table(sdata, colWidths=[22, 68, 68, 75, 75, 85], repeatRows=1)
    st.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#d6eaf8')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
        ('ALIGN', (0, 0), (0, -1), 'CENTER'), ('ALIGN', (3, 0), (-1, -1), 'RIGHT'),
        ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f0f6fc')]),
    ]))
    story.append(st)

    if transactions:
        story.append(Spacer(1, 6))
        story.append(Paragraph('Операции', sub_style))
        tdata = [['Дата', 'Сумма', 'Тип']]
        type_labels = {'opening': 'Открытие', 'deposit': 'Пополнение', 'withdrawal': 'Частичное изъятие', 'interest_payout': 'Выплата дохода', 'interest_accrual': 'Начисление дохода', 'term_change': 'Изменение срока', 'rate_change': 'Изменение доходности', 'early_close': 'Досрочное закрытие', 'closing': 'Закрытие'}
        for t in transactions:
            tdata.append([fmt_date(t.get('transaction_date')), fmt_money(t.get('amount', 0)),
                           type_labels.get(t.get('transaction_type', ''), t.get('transaction_type', ''))])
        tt = Table(tdata, colWidths=[80, 100, 180], repeatRows=1)
        tt.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
            ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#d6eaf8')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
            ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
            ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f0f6fc')]),
        ]))
        story.append(tt)

    story.append(Spacer(1, 12))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))
    doc.build(story)
    return buf.getvalue()

def generate_saving_transactions_xlsx(saving, transactions, member_name, org=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Выписка по транзакциям'

    thin = Side(style='thin')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_font = Font(bold=True, size=11)
    header_fill = PatternFill(start_color='E8DAEF', end_color='E8DAEF', fill_type='solid')

    row = build_xlsx_header(ws, org)

    ws.merge_cells('A%d:F%d' % (row, row))
    ws['A%d' % row] = 'Выписка по транзакциям — договор паевого счета %s' % saving.get('contract_no', '')
    ws['A%d' % row].font = Font(bold=True, size=14)
    row += 2

    ws['A%d' % row] = 'Пайщик:'
    ws['B%d' % row] = member_name
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Баланс паевого счета:'
    ws['B%d' % row] = '%s руб.' % fmt_money(saving.get('amount'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Срок:'
    ws['B%d' % row] = '%s мес.' % saving.get('term_months', '')
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Период:'
    ws['B%d' % row] = '%s — %s' % (fmt_date(saving.get('start_date')), fmt_date(saving.get('end_date')))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Текущий баланс:'
    ws['B%d' % row] = '%s руб.' % fmt_money(saving.get('current_balance'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    status_map = {'active': 'Активен', 'closed': 'Закрыт', 'early_closed': 'Досрочно закрыт'}
    ws['A%d' % row] = 'Статус:'
    ws['B%d' % row] = status_map.get(saving.get('status', ''), saving.get('status', ''))
    ws['A%d' % row].font = Font(bold=True)
    row += 2

    ws.column_dimensions['A'].width = 28
    ws.column_dimensions['B'].width = 22
    ws.column_dimensions['C'].width = 18
    ws.column_dimensions['D'].width = 28
    ws.column_dimensions['E'].width = 18

    ws['A%d' % row] = 'ТРАНЗАКЦИИ'
    ws['A%d' % row].font = Font(bold=True, size=12)
    row += 1

    type_labels = {'opening': 'Открытие', 'deposit': 'Пополнение', 'withdrawal': 'Частичное изъятие', 'interest_payout': 'Выплата дохода', 'interest_accrual': 'Начисление дохода', 'term_change': 'Изменение срока', 'rate_change': 'Изменение доходности', 'early_close': 'Досрочное закрытие', 'closing': 'Закрытие'}
    headers = ['№', 'Дата', 'Сумма', 'Тип операции']
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=ci, value=h)
        c.font = header_font
        c.fill = header_fill
        c.border = border
        c.alignment = Alignment(horizontal='center')
    row += 1

    running_balance = Decimal('0')
    for idx, t in enumerate(transactions, 1):
        tt = t.get('transaction_type', '')
        amt = float(t.get('amount', 0))
        ws.cell(row=row, column=1, value=idx).border = border
        ws.cell(row=row, column=2, value=fmt_date(t.get('transaction_date'))).border = border
        ws.cell(row=row, column=3, value=amt).border = border
        ws.cell(row=row, column=3).number_format = '#,##0.00'
        ws.cell(row=row, column=4, value=type_labels.get(tt, tt)).border = border
        row += 1

    row += 1
    ws['A%d' % row] = 'Всего транзакций: %d' % len(transactions)
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M')
    ws['A%d' % row].font = Font(italic=True, color='666666')

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_saving_transactions_pdf(saving, transactions, member_name, org=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=12*mm, rightMargin=12*mm, topMargin=15*mm, bottomMargin=15*mm)
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=4, textColor=colors.HexColor('#1a3c5e'))
    sub_style = ParagraphStyle('S', fontName=font_b, fontSize=10, spaceAfter=4, spaceBefore=8, textColor=colors.HexColor('#2e5d8a'))
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)
    desc_style = ParagraphStyle('D', fontName=font_r, fontSize=6.5, leading=8)

    story.append(Paragraph('Выписка по транзакциям — договор паевого счета %s' % saving.get('contract_no', ''), title_style))
    story.append(Spacer(1, 4))

    status_map = {'active': 'Активен', 'closed': 'Закрыт', 'early_closed': 'Досрочно закрыт'}
    info = [
        ['Пайщик:', member_name, 'Баланс паевого счета:', '%s руб.' % fmt_money(saving.get('amount'))],
        ['Срок:', '%s мес.' % saving.get('term_months', ''), 'Текущий баланс:', '%s руб.' % fmt_money(saving.get('current_balance'))],
        ['Период:', '%s — %s' % (fmt_date(saving.get('start_date')), fmt_date(saving.get('end_date'))), 'Статус:', status_map.get(saving.get('status', ''), saving.get('status', ''))],
    ]
    it = Table(info, colWidths=[55, 150, 110, 130])
    it.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('FONTNAME', (0, 0), (0, -1), font_b), ('FONTNAME', (2, 0), (2, -1), font_b),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2), ('TOPPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(it)
    story.append(Spacer(1, 6))

    story.append(Paragraph('Транзакции', sub_style))
    type_labels = {'opening': 'Открытие', 'deposit': 'Пополнение', 'withdrawal': 'Частичное изъятие', 'interest_payout': 'Выплата дохода', 'interest_accrual': 'Начисление дохода', 'term_change': 'Изменение срока', 'rate_change': 'Изменение доходности', 'early_close': 'Досрочное закрытие', 'closing': 'Закрытие'}
    tdata = [['№', 'Дата', 'Сумма', 'Тип']]
    for idx, t in enumerate(transactions, 1):
        tt = t.get('transaction_type', '')
        tdata.append([str(idx), fmt_date(t.get('transaction_date')), fmt_money(t.get('amount', 0)),
                       type_labels.get(tt, tt)])
    tt_table = Table(tdata, colWidths=[30, 90, 110, 163], repeatRows=1)
    tt_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8daef')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
        ('ALIGN', (0, 0), (0, -1), 'CENTER'), ('ALIGN', (2, 0), (2, -1), 'RIGHT'),
        ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8f0fc')]),
    ]))
    story.append(tt_table)

    story.append(Spacer(1, 8))
    story.append(Paragraph('Всего транзакций: %d' % len(transactions), ParagraphStyle('C', fontName=font_b, fontSize=8)))
    story.append(Spacer(1, 12))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))
    doc.build(story)
    return buf.getvalue()

def generate_shares_xlsx(account, transactions, member_name, org=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Выписка по паевому счёту'

    thin = Side(style='thin')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_font = Font(bold=True, size=11)
    header_fill = PatternFill(start_color='FCE4D6', end_color='FCE4D6', fill_type='solid')

    row = build_xlsx_header(ws, org)

    ws.merge_cells('A%d:D%d' % (row, row))
    ws['A%d' % row] = 'Выписка по паевому счёту %s' % account.get('account_no', '')
    ws['A%d' % row].font = Font(bold=True, size=14)
    row += 2

    ws['A%d' % row] = 'Пайщик:'
    ws['B%d' % row] = member_name
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Баланс:'
    ws['B%d' % row] = '%s руб.' % fmt_money(account.get('balance'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Внесено:'
    ws['B%d' % row] = '%s руб.' % fmt_money(account.get('total_in'))
    ws['A%d' % row].font = Font(bold=True)
    row += 1
    ws['A%d' % row] = 'Выплачено:'
    ws['B%d' % row] = '%s руб.' % fmt_money(account.get('total_out'))
    ws['A%d' % row].font = Font(bold=True)
    row += 2

    ws.column_dimensions['A'].width = 18
    ws.column_dimensions['B'].width = 20
    ws.column_dimensions['C'].width = 18
    ws.column_dimensions['D'].width = 30

    ws['A%d' % row] = 'ОПЕРАЦИИ'
    ws['A%d' % row].font = Font(bold=True, size=12)
    row += 1

    headers = ['Дата', 'Сумма', 'Тип', 'Описание']
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=ci, value=h)
        c.font = header_font
        c.fill = header_fill
        c.border = border
    row += 1

    type_labels = {'in': 'Внесение', 'out': 'Выплата'}
    for t in transactions:
        ws.cell(row=row, column=1, value=fmt_date(t.get('transaction_date'))).border = border
        ws.cell(row=row, column=2, value=float(t.get('amount', 0))).border = border
        ws.cell(row=row, column=2).number_format = '#,##0.00'
        ws.cell(row=row, column=3, value=type_labels.get(t.get('transaction_type', ''), t.get('transaction_type', ''))).border = border
        ws.cell(row=row, column=4, value=t.get('description', '')).border = border
        row += 1

    row += 1
    ws['A%d' % row] = 'Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M')
    ws['A%d' % row].font = Font(italic=True, color='666666')

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_shares_pdf(account, transactions, member_name, org=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=12*mm, rightMargin=12*mm, topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=4, textColor=colors.HexColor('#1a3c5e'))
    sub_style = ParagraphStyle('S', fontName=font_b, fontSize=10, spaceAfter=4, spaceBefore=8, textColor=colors.HexColor('#2e5d8a'))
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)

    story.append(Paragraph('Выписка по паевому счёту %s' % account.get('account_no', ''), title_style))
    story.append(Spacer(1, 4))

    info = [['Пайщик:', member_name], ['Баланс:', '%s руб.' % fmt_money(account.get('balance'))],
            ['Внесено:', '%s руб.' % fmt_money(account.get('total_in'))], ['Выплачено:', '%s руб.' % fmt_money(account.get('total_out'))]]
    it = Table(info, colWidths=[70, 200])
    it.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('FONTNAME', (0, 0), (0, -1), font_b),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2), ('TOPPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(it)
    story.append(Spacer(1, 6))

    story.append(Paragraph('Операции', sub_style))
    tdata = [['Дата', 'Сумма', 'Тип', 'Описание']]
    type_labels = {'in': 'Внесение', 'out': 'Выплата'}
    for t in transactions:
        tdata.append([fmt_date(t.get('transaction_date')), fmt_money(t.get('amount', 0)),
                       type_labels.get(t.get('transaction_type', ''), t.get('transaction_type', '')), t.get('description', '')])
    tt = Table(tdata, colWidths=[58, 68, 85, 200], repeatRows=1)
    tt.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_r), ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('FONTNAME', (0, 0), (-1, 0), font_b), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#fce4d6')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#b0b0b0')),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
        ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#fef5ef')]),
    ]))
    story.append(tt)

    story.append(Spacer(1, 12))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))
    doc.build(story)
    return buf.getvalue()

def _loan_reference_docx(org):
    from docx import Document
    from docx.shared import Cm, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2)
    normal = doc.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(11)

    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    heading.add_run(str(org.get('name') or org.get('short_name') or 'КПК «ЭКСПЕРТ ФИНАНС»')).bold = True
    contacts = []
    for label, key in (('Тел.', 'phone'), ('Сайт', 'website'), ('Email', 'email')):
        if org.get(key):
            contacts.append('%s: %s' % (label, org[key]))
    if contacts:
        line = doc.add_paragraph('   '.join(contacts))
        line.alignment = WD_ALIGN_PARAGRAPH.CENTER
        line.paragraph_format.space_after = Pt(12)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run('СПРАВКА').bold = True
    title.paragraph_format.space_after = Pt(12)
    return doc


def _loan_reference_person(member):
    if member.get('member_type') == 'FL':
        name = ' '.join(str(member.get(key) or '') for key in ('last_name', 'first_name', 'middle_name')).strip()
    else:
        name = member.get('company_name') or ''
    passport = ('Паспорт гражданина Российской Федерации %s %s выдан %s %s, код подразделения %s' % (
        member.get('passport_series') or '____', member.get('passport_number') or '______',
        fmt_date(member.get('passport_issue_date')) if member.get('passport_issue_date') else '____________',
        member.get('passport_issued_by') or '_________________________',
        member.get('passport_dept_code') or '___-___'))
    return name, passport


def _finish_loan_reference_docx(doc, org):
    from docx.shared import Pt

    doc.add_paragraph('Реквизиты организации').runs[0].bold = True
    for label, value in (
        ('Наименование', org.get('name') or org.get('short_name')),
        ('ИНН', org.get('inn')), ('КПП', org.get('kpp')), ('ОГРН', org.get('ogrn')),
        ('Расчётный счёт', org.get('rs')), ('Банк', org.get('bank_name')),
        ('БИК', org.get('bik')), ('Корр. счёт', org.get('ks')),
    ):
        if value:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.add_run('%s: ' % label).bold = True
            p.add_run(str(value))
    if org.get('director_fio') or org.get('director_position'):
        doc.add_paragraph('%s __________________ %s' % (
            org.get('director_position') or 'Директор', org.get('director_fio') or ''))
    doc.add_paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'))
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def generate_loan_certificate_docx(loan, member, org, date_from, date_to, total_principal, total_interest, total_penalty):
    doc = _loan_reference_docx(org)
    member_name, passport = _loan_reference_person(member)
    doc.add_paragraph('%s ИНН %s сообщает сведения об уплате основного долга и процентов клиентом %s (%s) по договору займа № %s от %s за период с %s по %s:' % (
        org.get('name') or org.get('short_name') or '', org.get('inn') or '', member_name, passport,
        loan.get('contract_no') or '', fmt_date(loan.get('start_date')), fmt_date(date_from), fmt_date(date_to)))
    for label, value in (
        ('Сумма оплаченного основного долга', total_principal),
        ('Сумма оплаченных процентов', total_interest),
        ('Сумма иных платежей (штрафы/пени)', total_penalty),
        ('Остаток задолженности на дату формирования данной справки', loan.get('balance') or 0),
    ):
        p = doc.add_paragraph()
        p.add_run('%s — ' % label)
        p.add_run('%s руб.' % fmt_money(value)).bold = True
    return _finish_loan_reference_docx(doc, org)


def generate_loan_closure_docx(loan, member, org, closed_date):
    doc = _loan_reference_docx(org)
    member_name, passport = _loan_reference_person(member)
    today = datetime.now().strftime('%d.%m.%Y')
    doc.add_paragraph('%s сообщает, что задолженность клиента %s (%s) по договору займа № %s от %s по состоянию на %s полностью погашена, договор закрыт %s.' % (
        org.get('name') or org.get('short_name') or '', member_name, passport,
        loan.get('contract_no') or '', fmt_date(loan.get('start_date')), today,
        fmt_date(closed_date) if closed_date else today))
    return _finish_loan_reference_docx(doc, org)


def generate_loan_certificate_pdf(loan, member, org, date_from, date_to, total_principal, total_interest, total_penalty):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20*mm, rightMargin=15*mm, topMargin=15*mm, bottomMargin=15*mm)
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=12, spaceBefore=8, alignment=TA_CENTER, textColor=colors.HexColor('#1a3c5e'))
    body_style = ParagraphStyle('B', fontName=font_r, fontSize=10, leading=16, spaceAfter=6, alignment=TA_JUSTIFY)
    body_bold = ParagraphStyle('BB', fontName=font_b, fontSize=10, leading=16, spaceAfter=6, alignment=TA_JUSTIFY)
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)
    small_style = ParagraphStyle('SM', fontName=font_r, fontSize=9, leading=12, textColor=colors.HexColor('#333333'))
    line_style = ParagraphStyle('LN', fontName=font_r, fontSize=10, leading=16, spaceAfter=2)

    story.append(Paragraph('СПРАВКА', title_style))

    org_name = org.get('name') or org.get('short_name') or ''
    org_inn = org.get('inn') or ''
    member_name = ''
    if member.get('member_type') == 'FL':
        parts = [member.get('last_name', ''), member.get('first_name', ''), member.get('middle_name', '')]
        member_name = ' '.join(p for p in parts if p)
    else:
        member_name = member.get('company_name') or ''

    passport_series = member.get('passport_series') or '____'
    passport_number = member.get('passport_number') or '______'
    passport_issued_by = member.get('passport_issued_by') or '_________________________'
    passport_issue_date = fmt_date(member.get('passport_issue_date')) if member.get('passport_issue_date') else '____________'
    passport_dept_code = member.get('passport_dept_code') or '___-___'

    contract_no = loan.get('contract_no') or ''
    contract_date = fmt_date(loan.get('start_date')) if loan.get('start_date') else ''
    period_from = fmt_date(date_from)
    period_to = fmt_date(date_to)
    balance = float(loan.get('balance', 0))

    text = '%s ИНН %s сообщает сведения об уплате основного долга и процентов клиентом <b>%s</b> (Паспорт гражданина Российской Федерации %s %s выдан %s %s, код подразделения %s) по договору займа № <b>%s</b> от <b>%s</b> за период с <b>%s</b> по <b>%s</b>:' % (
        org_name, org_inn, member_name,
        passport_series, passport_number, passport_issue_date, passport_issued_by, passport_dept_code,
        contract_no, contract_date, period_from, period_to
    )
    story.append(Paragraph(text, body_style))
    story.append(Spacer(1, 8))

    story.append(Paragraph('Сумма оплаченного основного долга составила — <b>%s руб.</b>' % fmt_money(total_principal), line_style))
    story.append(Spacer(1, 2))
    story.append(Paragraph('Сумма оплаченных процентов составила — <b>%s руб.</b>' % fmt_money(total_interest), line_style))
    story.append(Spacer(1, 2))
    story.append(Paragraph('Сумма иных платежей (штрафы/пени) — <b>%s руб.</b>' % fmt_money(total_penalty), line_style))

    story.append(Spacer(1, 4))
    line_data = [['']]
    line_t = Table(line_data, colWidths=[170*mm])
    line_t.setStyle(TableStyle([
        ('LINEBELOW', (0, 0), (-1, -1), 0.5, colors.HexColor('#999999')),
        ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(line_t)
    story.append(Spacer(1, 8))

    story.append(Paragraph('Остаток задолженности на дату формирования данной справки составляет — <b>%s руб.</b>' % fmt_money(balance), body_style))

    story.append(Spacer(1, 20))

    req_title = ParagraphStyle('RT', fontName=font_b, fontSize=9, leading=12, spaceBefore=8, spaceAfter=4, textColor=colors.HexColor('#2e5d8a'))
    story.append(Paragraph('Реквизиты организации', req_title))

    req_items = []
    if org_name:
        req_items.append(['Наименование:', org_name])
    if org_inn:
        req_items.append(['ИНН:', org_inn])
    if org.get('kpp'):
        req_items.append(['КПП:', org['kpp']])
    if org.get('ogrn'):
        req_items.append(['ОГРН:', org['ogrn']])
    if org.get('rs'):
        req_items.append(['Расчётный счёт:', org['rs']])
    if org.get('bank_name'):
        req_items.append(['Банк:', org['bank_name']])
    if org.get('bik'):
        req_items.append(['БИК:', org['bik']])
    if org.get('ks'):
        req_items.append(['Корр. счёт:', org['ks']])

    if req_items:
        rt = Table(req_items, colWidths=[55*mm, 115*mm])
        rt.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), font_b), ('FONTNAME', (1, 0), (1, -1), font_r),
            ('FONTSIZE', (0, 0), (-1, -1), 8), ('TEXTCOLOR', (0, 0), (-1, -1), colors.HexColor('#333333')),
            ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(rt)

    story.extend(build_pdf_signature_block(font_r, font_b, org))

    story.append(Spacer(1, 16))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))
    doc.build(story)
    return buf.getvalue()

def generate_loan_closure_pdf(loan, member, org, closed_date):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY

    font_r, font_b = register_cyrillic_font()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20*mm, rightMargin=15*mm, topMargin=15*mm, bottomMargin=15*mm)
    story = []

    story.extend(build_pdf_header(font_r, font_b, org))

    title_style = ParagraphStyle('T', fontName=font_b, fontSize=13, spaceAfter=12, spaceBefore=8, alignment=TA_CENTER, textColor=colors.HexColor('#1a3c5e'))
    body_style = ParagraphStyle('B', fontName=font_r, fontSize=10, leading=16, spaceAfter=6, alignment=TA_JUSTIFY)
    footer_style = ParagraphStyle('F', fontName=font_r, fontSize=7, textColor=colors.grey)
    req_title = ParagraphStyle('RT', fontName=font_b, fontSize=9, leading=12, spaceBefore=8, spaceAfter=4, textColor=colors.HexColor('#2e5d8a'))

    story.append(Paragraph('СПРАВКА', title_style))

    org_name = org.get('name') or org.get('short_name') or ''
    member_name = ''
    if member.get('member_type') == 'FL':
        parts = [member.get('last_name', ''), member.get('first_name', ''), member.get('middle_name', '')]
        member_name = ' '.join(p for p in parts if p)
    else:
        member_name = member.get('company_name') or ''

    passport_series = member.get('passport_series') or '____'
    passport_number = member.get('passport_number') or '______'
    passport_issued_by = member.get('passport_issued_by') or '_________________________'
    passport_issue_date = fmt_date(member.get('passport_issue_date')) if member.get('passport_issue_date') else '____________'
    passport_dept_code = member.get('passport_dept_code') or '___-___'

    contract_no = loan.get('contract_no') or ''
    contract_date = fmt_date(loan.get('start_date')) if loan.get('start_date') else ''
    current_date = fmt_date(datetime.now().strftime('%Y-%m-%d'))
    closed_date_fmt = fmt_date(closed_date) if closed_date else current_date

    text = '%s сообщает, что задолженность клиента <b>%s</b> (Паспорт гражданина Российской Федерации %s %s выдан %s %s, код подразделения %s) по договору займа № <b>%s</b> от <b>%s</b> по состоянию на <b>%s</b> полностью погашена, договор закрыт <b>%s</b>.' % (
        org_name, member_name,
        passport_series, passport_number, passport_issue_date, passport_issued_by, passport_dept_code,
        contract_no, contract_date, current_date, closed_date_fmt
    )
    story.append(Paragraph(text, body_style))

    story.append(Spacer(1, 20))

    story.append(Paragraph('Реквизиты организации', req_title))

    org_inn = org.get('inn') or ''
    req_items = []
    if org_name:
        req_items.append([org_name, ''])
    if org_inn:
        req_items.append(['ИНН:', org_inn])
    if org.get('kpp'):
        req_items.append(['КПП:', org['kpp']])
    if org.get('ogrn'):
        req_items.append(['ОГРН:', org['ogrn']])
    if org.get('rs'):
        req_items.append(['Расчётный счёт:', org['rs']])
    if org.get('bank_name'):
        req_items.append(['Банк:', org['bank_name']])
    if org.get('bik'):
        req_items.append(['БИК:', org['bik']])
    if org.get('ks'):
        req_items.append(['Корр. счёт:', org['ks']])

    if req_items:
        rt = Table(req_items, colWidths=[55*mm, 115*mm])
        rt.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), font_b), ('FONTNAME', (1, 0), (1, -1), font_r),
            ('FONTSIZE', (0, 0), (-1, -1), 8), ('TEXTCOLOR', (0, 0), (-1, -1), colors.HexColor('#333333')),
            ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(rt)

    story.extend(build_pdf_signature_block(font_r, font_b, org))

    story.append(Spacer(1, 16))
    story.append(Paragraph('Дата формирования: %s' % datetime.now().strftime('%d.%m.%Y %H:%M'), footer_style))
    doc.build(story)
    return buf.getvalue()

def generate_members_xlsx(members):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = 'Пайщики'
    header_font = Font(bold=True, size=10)
    header_fill = PatternFill(start_color='D9E1F2', end_color='D9E1F2', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )
    cols = [
        ('Номер', 'member_no', 14),
        ('Тип', 'member_type_label', 6),
        ('Фамилия', 'last_name', 18),
        ('Имя', 'first_name', 15),
        ('Отчество', 'middle_name', 18),
        ('Наименование компании', 'company_name', 30),
        ('ИНН', 'inn', 14),
        ('Телефон', 'phone', 18),
        ('Email', 'email', 22),
        ('Telegram', 'telegram', 16),
        ('Дата рождения', 'birth_date', 14),
        ('Место рождения', 'birth_place', 22),
        ('Серия паспорта', 'passport_series', 10),
        ('Номер паспорта', 'passport_number', 10),
        ('Код подразделения', 'passport_dept_code', 12),
        ('Дата выдачи паспорта', 'passport_issue_date', 14),
        ('Кем выдан', 'passport_issued_by', 30),
        ('Адрес регистрации', 'registration_address', 35),
        ('Семейное положение', 'marital_status', 16),
        ('ФИО супруга(и)', 'spouse_fio', 22),
        ('Телефон супруга(и)', 'spouse_phone', 16),
        ('Доп. телефон', 'extra_phone', 16),
        ('Доп. контакт ФИО', 'extra_contact_fio', 22),
        ('Руководитель ФИО', 'director_fio', 22),
        ('Телефон руководителя', 'director_phone', 16),
        ('Контактное лицо ФИО', 'contact_person_fio', 22),
        ('Телефон контактного лица', 'contact_person_phone', 16),
        ('БИК банка', 'bank_bik', 12),
        ('Расчётный счёт', 'bank_account', 22),
        ('Статус', 'status_label', 12),
        ('Активные займы', 'active_loans', 10),
        ('Активные вклады', 'active_savings', 10),
        ('Дата регистрации', 'created_at', 16),
    ]
    for ci, (title, _, width) in enumerate(cols, 1):
        cell = ws.cell(row=1, column=ci, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = thin_border
        ws.column_dimensions[chr(64 + ci) if ci <= 26 else ('A' + chr(64 + ci - 26))].width = width
    status_map = {'active': 'Активен', 'inactive': 'Неактивен', 'deleted': 'Удалён'}
    type_map = {'FL': 'ФЛ', 'UL': 'ЮЛ'}
    for ri, m in enumerate(members, 2):
        m['member_type_label'] = type_map.get(m.get('member_type', ''), m.get('member_type', ''))
        m['status_label'] = status_map.get(m.get('status', ''), m.get('status', ''))
        if m.get('created_at'):
            raw = str(m['created_at'])
            if 'T' in raw:
                raw = raw.split('T')[0]
            parts = raw.split('-')
            if len(parts) == 3:
                m['created_at'] = '%s.%s.%s' % (parts[2], parts[1], parts[0])
        for df in ('birth_date', 'passport_issue_date'):
            if m.get(df):
                raw = str(m[df])
                parts = raw.split('-')
                if len(parts) == 3:
                    m[df] = '%s.%s.%s' % (parts[2], parts[1], parts[0])
        for ci, (_, key, _) in enumerate(cols, 1):
            val = m.get(key, '')
            if val is None:
                val = ''
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')
    ws.auto_filter.ref = 'A1:%s%s' % (chr(64 + len(cols)) if len(cols) <= 26 else ('A' + chr(64 + len(cols) - 26)), len(members) + 1)
    ws.freeze_panes = 'A2'
    from io import BytesIO
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_loans_list_xlsx(loans, cur):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = 'Займы'
    header_font = Font(bold=True, size=10)
    header_fill = PatternFill(start_color='D9E1F2', end_color='D9E1F2', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )
    cols = [
        ('№ договора', 'contract_no', 16),
        ('Пайщик', 'member_name', 30),
        ('Организация', 'org_short_name', 20),
        ('Сумма займа', 'amount', 16),
        ('Ставка, %', 'rate', 10),
        ('Срок, мес.', 'term_months', 10),
        ('Тип графика', 'schedule_type_label', 16),
        ('Дата выдачи', 'start_date', 14),
        ('Дата окончания', 'end_date', 14),
        ('Ежемес. платёж', 'monthly_payment', 16),
        ('Остаток долга', 'balance', 16),
        ('Статус', 'status_label', 14),
        ('Дата последнего платежа', 'last_payment_date', 16),
        ('Срок просрочки, дн.', 'overdue_days_calc', 14),
        ('Наличие залога', 'has_collateral_label', 14),
        ('Вид обеспечения', 'collateral_types', 24),
        ('Залогодатель / Поручитель', 'pledger_names', 30),
        ('Характеристики залога', 'descriptions', 34),
        ('Сумма залога', 'collateral_value_total', 16),
        ('Идентификатор (КН/VIN)', 'identifiers', 24),
    ]
    for ci, (title, _, width) in enumerate(cols, 1):
        cell = ws.cell(row=1, column=ci, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = thin_border
        ws.column_dimensions[get_column_letter(ci)].width = width
    status_map = {'active': 'Активен', 'overdue': 'Просрочен', 'closed': 'Закрыт', 'pending': 'Ожидает'}
    schedule_map = {'annuity': 'Аннуитет', 'end_of_term': 'В конце срока'}
    num_fmt = '#,##0.00'
    for ri, row in enumerate(loans, 2):
        row['status_label'] = status_map.get(row.get('status', ''), row.get('status', ''))
        row['schedule_type_label'] = schedule_map.get(row.get('schedule_type', ''), row.get('schedule_type', ''))
        row['has_collateral_label'] = 'Залог' if row.get('collateral_count') else 'Без залога'
        if not row.get('org_short_name'):
            row['org_short_name'] = row.get('org_name', '')
        # Same due-date rule as the collection workspace; partial payment does not reset age.
        try:
            from collection_rules import overdue
        except ImportError:
            from backend.collection_rules import overdue
        schedule_rows = query_rows(cur, "SELECT payment_date,payment_amount,paid_amount,status FROM loan_schedule WHERE loan_id=%s" % int(row['id']))
        row['overdue_days_calc'] = overdue(schedule_rows)['overdue_days'] or ''
        for df in ('start_date', 'end_date', 'last_payment_date'):
            if row.get(df):
                raw = str(row[df])
                parts = raw.split('-')
                if len(parts) == 3:
                    row[df] = '%s.%s.%s' % (parts[2], parts[1], parts[0])
        for ci, (_, key, _) in enumerate(cols, 1):
            val = row.get(key, '')
            if val is None:
                val = ''
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')
            if key in ('amount', 'monthly_payment', 'balance', 'collateral_value_total') and val != '':
                try:
                    cell.value = float(val)
                    cell.number_format = num_fmt
                except (ValueError, TypeError):
                    pass
            if key == 'rate' and val != '':
                try:
                    cell.value = float(val)
                except (ValueError, TypeError):
                    pass
    last_col = get_column_letter(len(cols))
    ws.auto_filter.ref = 'A1:%s%s' % (last_col, len(loans) + 1)
    ws.freeze_panes = 'A2'
    from io import BytesIO
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_savings_list_xlsx(savings):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = 'Паевые счета'
    header_font = Font(bold=True, size=10)
    header_fill = PatternFill(start_color='D9E1F2', end_color='D9E1F2', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )
    cols = [
        ('№ договора', 'contract_no', 16),
        ('Пайщик', 'member_name', 30),
        ('Организация', 'org_short_name', 20),
        ('Сумма паевого взноса', 'amount', 18),
        ('Доходность, %', 'rate', 12),
        ('Срок, мес.', 'term_months', 10),
        ('Тип выплаты', 'payout_type_label', 16),
        ('Несниж. остаток, %', 'min_balance_pct', 14),
        ('Дата начала', 'start_date', 14),
        ('Дата окончания', 'end_date', 14),
        ('Начислено дохода', 'accrued_interest', 18),
        ('Выплачено дохода', 'paid_interest', 18),
        ('Текущий баланс', 'current_balance', 16),
        ('Статус', 'status_label', 14),
    ]
    for ci, (title, _, width) in enumerate(cols, 1):
        cell = ws.cell(row=1, column=ci, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = thin_border
        ws.column_dimensions[get_column_letter(ci)].width = width
    status_map = {'active': 'Активен', 'closed': 'Закрыт', 'early_closed': 'Досрочно закрыт'}
    payout_map = {'monthly': 'Ежемесячно', 'end_of_term': 'В конце срока'}
    num_fmt = '#,##0.00'
    for ri, row in enumerate(savings, 2):
        row['status_label'] = status_map.get(row.get('status', ''), row.get('status', ''))
        row['payout_type_label'] = payout_map.get(row.get('payout_type', ''), row.get('payout_type', ''))
        if not row.get('org_short_name'):
            row['org_short_name'] = row.get('org_name', '')
        for df in ('start_date', 'end_date'):
            if row.get(df):
                raw = str(row[df])
                parts = raw.split('-')
                if len(parts) == 3:
                    row[df] = '%s.%s.%s' % (parts[2], parts[1], parts[0])
        for ci, (_, key, _) in enumerate(cols, 1):
            val = row.get(key, '')
            if val is None:
                val = ''
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')
            if key in ('amount', 'accrued_interest', 'paid_interest', 'current_balance') and val != '':
                try:
                    cell.value = float(val)
                    cell.number_format = num_fmt
                except (ValueError, TypeError):
                    pass
            if key in ('rate', 'min_balance_pct') and val != '':
                try:
                    cell.value = float(val)
                except (ValueError, TypeError):
                    pass
    last_col = get_column_letter(len(cols))
    ws.auto_filter.ref = 'A1:%s%s' % (last_col, len(savings) + 1)
    ws.freeze_panes = 'A2'
    from io import BytesIO
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def generate_savings_registry_xlsx(savings, date_from, date_to):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = 'Реестр сбережений'
    title_font = Font(bold=True, size=13)
    header_font = Font(bold=True, size=10)
    header_fill = PatternFill(start_color='D9E1F2', end_color='D9E1F2', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin = Side(style='thin')
    thin_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def ru_date(s):
        if not s:
            return ''
        parts = str(s).split('-')
        return '%s.%s.%s' % (parts[2], parts[1], parts[0]) if len(parts) == 3 else str(s)

    cols = [
        ('ФИО', 'member_name', 32),
        ('Телефон', 'phone', 16),
        ('Организация', 'org_name', 24),
        ('Номер договора', 'contract_no', 22),
        ('Дата открытия', 'start_date', 15),
        ('Дата окончания', 'end_date', 15),
        ('Ставка, %', 'rate', 10),
        ('Вариант выплаты процентов', 'payout_type_label', 22),
        ('Сумма сбережений', 'amount', 18),
        ('Остаток ОД (к возврату)', 'principal_balance', 20),
        ('Начислено процентов', 'accrued_interest', 18),
        ('Выплачено процентов', 'paid_interest', 18),
        ('Остаток процентов к выплате', 'interest_balance', 22),
    ]
    money_keys = {'amount', 'principal_balance', 'accrued_interest', 'paid_interest', 'interest_balance'}

    last_col = get_column_letter(len(cols))
    ws.merge_cells('A1:%s1' % last_col)
    ws['A1'] = 'Реестр сбережений за период %s — %s' % (ru_date(date_from), ru_date(date_to))
    ws['A1'].font = title_font
    ws['A1'].alignment = Alignment(horizontal='center')

    header_row = 3
    for ci, (title, _, width) in enumerate(cols, 1):
        cell = ws.cell(row=header_row, column=ci, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = thin_border
        ws.column_dimensions[get_column_letter(ci)].width = width

    payout_map = {'monthly': 'Ежемесячно', 'end_of_term': 'В конце срока'}
    num_fmt = '#,##0.00'
    totals = {k: 0.0 for k in money_keys}
    ri = header_row + 1
    for row in savings:
        row['payout_type_label'] = payout_map.get(row.get('payout_type', ''), row.get('payout_type', ''))
        if not row.get('org_name'):
            row['org_name'] = '—'
        row['start_date'] = ru_date(row.get('start_date'))
        row['end_date'] = ru_date(row.get('end_date'))
        accrued = float(row.get('accrued_interest', 0) or 0)
        paid = float(row.get('paid_interest', 0) or 0)
        row['interest_balance'] = round(accrued - paid, 2)
        for ci, (_, key, _) in enumerate(cols, 1):
            val = row.get(key, '')
            if val is None:
                val = ''
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')
            if key in money_keys and val != '':
                try:
                    cell.value = float(val)
                    cell.number_format = num_fmt
                    totals[key] += float(val)
                except (ValueError, TypeError):
                    pass
            if key == 'rate' and val != '':
                try:
                    cell.value = float(val)
                except (ValueError, TypeError):
                    pass
        ri += 1

    ws.cell(row=ri, column=1, value='ИТОГО').font = header_font
    for ci, (_, key, _) in enumerate(cols, 1):
        c = ws.cell(row=ri, column=ci)
        c.border = thin_border
        c.fill = header_fill
        if key in money_keys:
            c.value = round(totals[key], 2)
            c.number_format = num_fmt
            c.font = header_font

    ws.freeze_panes = 'A%d' % (header_row + 1)
    from io import BytesIO
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def handle_export(params, cur):
    export_type = params.get('type', 'loan')
    format_ = params.get('format', 'xlsx')
    item_id = params.get('id')

    if export_type == 'members':
        rows = query_rows(cur, """
            SELECT m.*, 
                   (SELECT COUNT(*) FROM loans l WHERE l.member_id = m.id AND l.status != 'closed') as active_loans,
                   (SELECT COUNT(*) FROM savings s WHERE s.member_id = m.id AND s.status = 'active') as active_savings
            FROM members m WHERE m.status != 'deleted' ORDER BY m.created_at DESC
        """)
        data = generate_members_xlsx(rows)
        ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        fn = 'members_%s.xlsx' % datetime.now().strftime('%Y%m%d')
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    if export_type == 'loans_list':
        rows = query_rows(cur, """
            SELECT l.id, l.contract_no, l.amount, l.rate, l.term_months, l.schedule_type,
                   l.start_date, l.end_date, l.monthly_payment, l.balance, l.status,
                   CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                        ELSE m.company_name END as member_name,
                   o.name as org_name, o.short_name as org_short_name,
                   lc.collateral_types, lc.pledger_names, lc.descriptions, lc.identifiers,
                   lc.collateral_value_total, lc.collateral_count,
                   lp.last_payment_date
            FROM loans l JOIN members m ON m.id=l.member_id
            LEFT JOIN organizations o ON o.id=l.org_id
            LEFT JOIN (
                SELECT loan_id,
                       STRING_AGG(DISTINCT collateral_type, ', ') as collateral_types,
                       STRING_AGG(pledger_name, '; ') FILTER (WHERE pledger_name IS NOT NULL AND pledger_name != '') as pledger_names,
                       STRING_AGG(description, '; ') FILTER (WHERE description IS NOT NULL AND description != '') as descriptions,
                       STRING_AGG(identifier, ', ') FILTER (WHERE identifier IS NOT NULL AND identifier != '') as identifiers,
                       SUM(collateral_value) as collateral_value_total,
                       COUNT(*) as collateral_count
                FROM loan_collateral
                GROUP BY loan_id
            ) lc ON lc.loan_id = l.id
            LEFT JOIN (
                SELECT loan_id, MAX(payment_date) as last_payment_date
                FROM loan_payments
                GROUP BY loan_id
            ) lp ON lp.loan_id = l.id
            ORDER BY l.created_at DESC
        """)
        data = generate_loans_list_xlsx(rows, cur)
        ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        fn = 'loans_%s.xlsx' % datetime.now().strftime('%Y%m%d')
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    if export_type == 'savings_list':
        rows = query_rows(cur, """
            SELECT s.id, s.contract_no, s.amount, s.rate, s.term_months, s.payout_type,
                   s.start_date, s.end_date, s.accrued_interest, s.paid_interest, s.current_balance,
                   s.status, s.min_balance_pct,
                   CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                        ELSE m.company_name END as member_name,
                   o.name as org_name, o.short_name as org_short_name
            FROM savings s JOIN members m ON m.id=s.member_id
            LEFT JOIN organizations o ON o.id=s.org_id
            ORDER BY s.created_at DESC
        """)
        data = generate_savings_list_xlsx(rows)
        ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        fn = 'savings_%s.xlsx' % datetime.now().strftime('%Y%m%d')
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    if export_type == 'savings_registry':
        date_from = params.get('date_from', '')
        date_to = params.get('date_to', '')
        if not date_from or not date_to:
            return {'error': 'Не указан период'}
        rows = query_rows(cur, """
            SELECT s.id, s.contract_no, s.amount, s.rate, s.payout_type,
                   s.start_date, s.end_date,
                   s.current_balance as principal_balance,
                   COALESCE(s.accrued_interest, 0) as accrued_interest,
                   COALESCE(s.paid_interest, 0) as paid_interest,
                   CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name)
                        ELSE m.company_name END as member_name,
                   COALESCE(m.phone, '') as phone,
                   COALESCE(o.short_name, o.name) as org_name
            FROM savings s JOIN members m ON m.id=s.member_id
            LEFT JOIN organizations o ON o.id=s.org_id
            WHERE s.start_date <= '%s' AND s.end_date >= '%s'
            ORDER BY m.last_name, m.first_name, s.contract_no
        """ % (esc(date_to), esc(date_from)))
        data = generate_savings_registry_xlsx(rows, date_from, date_to)
        ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        fn = 'savings_registry_%s_%s.xlsx' % (date_from, date_to)
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    if not item_id:
        return None

    default_org = load_org_settings(cur)

    if export_type == 'loan':
        loan = query_one(cur, "SELECT * FROM loans WHERE id = %s" % item_id)
        if not loan:
            return None
        org_id = loan.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % loan['member_id'])
        nr = cur.fetchone()
        member_name = nr[0] if nr else ''
        schedule = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % item_id)
        payments = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s ORDER BY payment_date" % item_id)
        if format_ == 'pdf':
            data = generate_loan_pdf(loan, schedule, payments, member_name, org)
            ct = 'application/pdf'
            fn = 'loan_%s.pdf' % loan.get('contract_no', item_id)
        else:
            data = generate_loan_xlsx(loan, schedule, payments, member_name, org)
            ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            fn = 'loan_%s.xlsx' % loan.get('contract_no', item_id)

    elif export_type == 'saving':
        saving = query_one(cur, "SELECT * FROM savings WHERE id = %s" % item_id)
        if not saving:
            return None
        org_id = saving.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % saving['member_id'])
        nr = cur.fetchone()
        member_name = nr[0] if nr else ''
        schedule = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY period_no" % item_id)
        transactions = query_rows(cur, "SELECT * FROM savings_transactions WHERE saving_id=%s ORDER BY transaction_date" % item_id)
        if format_ == 'pdf':
            data = generate_savings_pdf(saving, schedule, transactions, member_name, org)
            ct = 'application/pdf'
            fn = 'saving_%s.pdf' % saving.get('contract_no', item_id)
        else:
            data = generate_savings_xlsx(saving, schedule, transactions, member_name, org)
            ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            fn = 'saving_%s.xlsx' % saving.get('contract_no', item_id)

    elif export_type == 'saving_transactions':
        saving = query_one(cur, "SELECT * FROM savings WHERE id = %s" % item_id)
        if not saving:
            return None
        org_id = saving.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % saving['member_id'])
        nr = cur.fetchone()
        member_name = nr[0] if nr else ''
        transactions = query_rows(cur, "SELECT * FROM savings_transactions WHERE saving_id=%s ORDER BY transaction_date, id" % item_id)
        if format_ == 'pdf':
            data = generate_saving_transactions_pdf(saving, transactions, member_name, org)
            ct = 'application/pdf'
            fn = 'transactions_%s.pdf' % saving.get('contract_no', item_id)
        else:
            data = generate_saving_transactions_xlsx(saving, transactions, member_name, org)
            ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            fn = 'transactions_%s.xlsx' % saving.get('contract_no', item_id)

    elif export_type == 'loan_certificate':
        date_from = params.get('date_from', '')
        date_to = params.get('date_to', '')
        if not date_from or not date_to:
            return {'error': 'Не указан период'}
        if date_from > date_to:
            return {'error': 'Дата начала периода позже даты окончания'}
        loan = query_one(cur, "SELECT * FROM loans WHERE id = %s" % item_id)
        if not loan:
            return None
        org_id = loan.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        member = query_one(cur, "SELECT * FROM members WHERE id=%s" % loan['member_id'])
        if not member:
            return None
        payments = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s AND payment_date >= '%s' AND payment_date <= '%s' ORDER BY payment_date" % (item_id, esc(date_from), esc(date_to)))
        total_principal = sum(float(p.get('principal_part', 0)) for p in payments)
        total_interest = sum(float(p.get('interest_part', 0)) for p in payments)
        total_penalty = sum(float(p.get('penalty_part', 0)) for p in payments)
        if format_ == 'docx':
            data = generate_loan_certificate_docx(loan, member, org, date_from, date_to, total_principal, total_interest, total_penalty)
            ct = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        else:
            data = generate_loan_certificate_pdf(loan, member, org, date_from, date_to, total_principal, total_interest, total_penalty)
            ct = 'application/pdf'
        fn = 'certificate_%s_%s_%s.%s' % (loan.get('contract_no', item_id), date_from, date_to, 'docx' if format_ == 'docx' else 'pdf')

    elif export_type == 'loan_closure':
        loan = query_one(cur, "SELECT * FROM loans WHERE id = %s" % item_id)
        if not loan:
            return None
        if loan.get('status') != 'closed':
            return {'error': 'Займ не закрыт'}
        org_id = loan.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        member = query_one(cur, "SELECT * FROM members WHERE id=%s" % loan['member_id'])
        if not member:
            return None
        cur.execute("SELECT MAX(payment_date) FROM loan_payments WHERE loan_id=%s" % item_id)
        cd_row = cur.fetchone()
        closed_date = str(cd_row[0]) if cd_row and cd_row[0] else None
        if format_ == 'docx':
            data = generate_loan_closure_docx(loan, member, org, closed_date)
            ct = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        else:
            data = generate_loan_closure_pdf(loan, member, org, closed_date)
            ct = 'application/pdf'
        fn = 'closure_%s.%s' % (loan.get('contract_no', item_id), 'docx' if format_ == 'docx' else 'pdf')

    elif export_type == 'share':
        account = query_one(cur, "SELECT * FROM share_accounts WHERE id = %s" % item_id)
        if not account:
            return None
        org_id = account.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else default_org
        else:
            org = default_org
        cur.execute("SELECT CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',m.middle_name) ELSE m.company_name END FROM members m WHERE m.id=%s" % account['member_id'])
        nr = cur.fetchone()
        member_name = nr[0] if nr else ''
        transactions = query_rows(cur, "SELECT * FROM share_transactions WHERE account_id=%s ORDER BY transaction_date DESC" % item_id)
        if format_ == 'pdf':
            data = generate_shares_pdf(account, transactions, member_name, org)
            ct = 'application/pdf'
            fn = 'share_%s.pdf' % account.get('account_no', item_id)
        else:
            data = generate_shares_xlsx(account, transactions, member_name, org)
            ct = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            fn = 'share_%s.xlsx' % account.get('account_no', item_id)
    elif export_type in ('loan_application', 'saving_application'):
        if export_type == 'loan_application':
            app = query_one(cur, "SELECT * FROM loan_applications WHERE id = %s" % item_id)
            if not app:
                return None
            fio = (app.get('full_name') or '').strip()
            psn = re.sub(r'\D', '', app.get('passport_series_number') or '')
            passport_series = psn[:4]
            passport_number = psn[4:10]
            passport_issued_by = app.get('passport_issued_by') or ''
            passport_issue_date = app.get('passport_issue_date') or ''
            passport_dept_code = app.get('passport_division_code') or ''
        else:
            app = query_one(cur, "SELECT * FROM saving_applications WHERE id = %s" % item_id)
            if not app:
                return None
            parts = [app.get('last_name') or '', app.get('first_name') or '', app.get('middle_name') or '']
            fio = ' '.join(p for p in parts if p).strip()
            passport_series = app.get('passport_series') or ''
            passport_number = app.get('passport_number') or ''
            passport_issued_by = app.get('passport_issued_by') or ''
            passport_issue_date = app.get('passport_issue_date') or ''
            passport_dept_code = app.get('passport_dept_code') or ''
        data = generate_pd_consent_docx(fio, passport_series, passport_number, passport_issued_by, passport_issue_date, passport_dept_code)
        ct = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        fn = 'pd_consent_%s.docx' % (app.get('application_no') or item_id)
    else:
        return None

    return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

def generate_pd_consent_docx(fio, passport_series, passport_number, passport_issued_by, passport_issue_date, passport_dept_code):
    from docx import Document
    from docx.shared import Pt, Cm
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    def fmt_date(d):
        if not d:
            return '___'
        try:
            if hasattr(d, 'strftime'):
                return d.strftime('%d.%m.%Y')
            s = str(d)
            parts = s.split('-')
            if len(parts) == 3:
                return '%s.%s.%s' % (parts[2], parts[1], parts[0])
            return s
        except Exception:
            return str(d)

    current_date_str = datetime.now().strftime('%d.%m.%Y')
    passport_str = '%s %s' % (passport_series, passport_number) if passport_series or passport_number else '___'
    issue_date_str = fmt_date(passport_issue_date)
    dept_code_str = str(passport_dept_code) if passport_dept_code else '___'
    issued_by_str = str(passport_issued_by) if passport_issued_by else '___'
    fio_str = fio if fio else '___'

    doc = Document()

    for section in doc.sections:
        section.top_margin = Cm(2)
        section.bottom_margin = Cm(2)
        section.left_margin = Cm(3)
        section.right_margin = Cm(1.5)

    style = doc.styles['Normal']
    style.font.name = 'Times New Roman'
    style.font.size = Pt(12)

    def add_paragraph(text='', bold=False, align=WD_ALIGN_PARAGRAPH.JUSTIFY, size=12):
        p = doc.add_paragraph()
        p.alignment = align
        run = p.add_run(text)
        run.bold = bold
        run.font.size = Pt(size)
        run.font.name = 'Times New Roman'
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(4)
        return p

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = title.add_run('Согласие на обработку персональных данных')
    r.bold = True
    r.font.size = Pt(14)
    r.font.name = 'Times New Roman'

    doc.add_paragraph()

    intro_text = (
        'Я, %s, Паспорт гражданина РФ %s выдан %s %s к/п %s в соответствии со ст.9 Федерального закона от 27.07.2006 '
        '№ 152-ФЗ «О персональных данных» даю согласие на обработку моих персональных данных следующим операторам: '
        'Организация «ЭКСПЕРТ ФИНАНС» ИНН 4307012081 (Адрес местонахождения 346500, Ростовская область, г Шахты, пр-кт Пушкина, зд. 29а ), '
        'Организация «ФИН ФОРМУЛА» ИНН 3666209530 (Адрес местонахождения 346500, Ростовская область, г Шахты, пр-кт Пушкина, зд. 29а, помещение 1), '
        'АССОЦИАЦИЯ «ОПОРА СЕМЬИ» ИНН 6155089669, (Адрес местонахождения 346504, Ростовская область, г Шахты, пер. Лермонтова 26а/9).'
    ) % (fio_str, passport_str, issued_by_str, issue_date_str, dept_code_str)
    add_paragraph(intro_text)

    add_paragraph('Перечень действий с персональными данными:', bold=True)
    add_paragraph(
        'Обработка включает в себя сбор, запись, систематизацию, накопление, хранение, уточнение (обновление, изменение), '
        'извлечение, использование, передачу (предоставление, доступ), обезличивание, блокирование, удаление, уничтожение '
        'персональных данных в документальной и/или электронной форме.'
    )

    add_paragraph('Цель обработки персональных данных:', bold=True)
    add_paragraph(
        'Членство в вышеуказанных организациях, с целью получения финансовой взаимопомощи, а также информационной и юридической поддержки. '
        'Определения возможности заключения договора займа/ договора поручительства / договора залога между Оператором и мной, заключения, '
        'изменения и исполнения таких договоров, в том числе оценки Оператором рисков, связанных с заключением таких договоров (в том числе '
        'моей благонадежности), взаимодействия со мной в случаях неисполнения и/или ненадлежащего их исполнения, осуществления информационных '
        'рассылок и прямых контактов с помощью любых средств связи, по вопросам исполнения договоров, а также для обеспечения соблюдения '
        'нормативных правовых актов.'
    )

    add_paragraph('Перечень сведений, на обработку которых дается согласие:', bold=True)
    add_paragraph(
        'фамилия, имя, отчество, дата рождения, место рождения, пол, гражданство, паспортные данные, адрес места жительства, '
        'семейное положение, сведения о членах семьи, номер телефона, адрес электронной почты, ИНН, СНИЛС, сведения о воинском учете, '
        'фотография, сведения об образовании, сведения о месте работы, в том числе о предыдущих, размер зарплаты, сведения о состоянии '
        'здоровья, связанные с возможностью исполнения договоров займа/поручительства/залога'
    )

    add_paragraph('Срок, в течение которого действует согласие, а также способ его отзыва:', bold=True)
    add_paragraph(
        'Настоящее согласие действует с момента его подписания и в течении периода членства в организациях, которым предоставлено согласие.'
    )
    add_paragraph(
        'Ознакомлен (а) что согласно ч. 2 ст. 9 Федерального закона от 27.07.2006 № 152-ФЗ «О персональных данных» согласие на обработку '
        'персональных данных может быть отозвано мной в любой момент посредством направления соответствующего письменного заявления по адресам '
        'регистрации Операторов, а так же понимаю, что в случае отзыва мной согласия на обработку персональных данных оператор вправе продолжить '
        'обработку персональных данных без моего согласия при наличии оснований, указанных в пунктах 2 - 11 части 1 статьи 6, части 2 статьи 10 '
        'и части 2 статьи 11 настоящего Федерального закона.'
    )

    doc.add_paragraph()

    sig_p = doc.add_paragraph()
    sig_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    sig_run = sig_p.add_run('___________________________  %s' % fio_str)
    sig_run.font.size = Pt(12)
    sig_run.font.name = 'Times New Roman'

    date_p = doc.add_paragraph()
    date_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    date_run = date_p.add_run(current_date_str)
    date_run.font.size = Pt(12)
    date_run.font.name = 'Times New Roman'

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()

def handle_dashboard(cur, params=None):
    params = params or {}
    org_id = params.get('org_id')
    org_filter_loans = " AND l.org_id=%s" % org_id if org_id else ""
    org_filter_savings = " AND s.org_id=%s" % org_id if org_id else ""
    org_filter_shares = " AND sa.org_id=%s" % org_id if org_id else ""

    stats = {}

    if org_id:
        cur.execute("SELECT COUNT(*) FROM member_organizations mo JOIN members m ON m.id=mo.member_id WHERE mo.org_id=%s AND mo.excluded_at IS NULL AND m.status='active'" % org_id)
        stats['total_members'] = cur.fetchone()[0]
    else:
        cur.execute("SELECT COUNT(*) FROM members WHERE status='active'")
        stats['total_members'] = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*), COALESCE(SUM(l.balance),0) FROM loans l WHERE l.status='active'%s" % org_filter_loans)
    r = cur.fetchone()
    stats['active_loans'] = r[0]
    stats['loan_portfolio'] = float(r[1])

    cur.execute("SELECT COUNT(*) FROM loans l WHERE l.status='overdue'%s" % org_filter_loans)
    stats['overdue_loans'] = cur.fetchone()[0]

    cur.execute("SELECT COALESCE(SUM(s.current_balance),0) FROM savings s WHERE s.status='active'%s" % org_filter_savings)
    stats['total_savings'] = float(cur.fetchone()[0])

    cur.execute("SELECT COALESCE(SUM(sa.balance),0) FROM share_accounts sa WHERE sa.status='active'%s" % org_filter_shares)
    stats['total_shares'] = float(cur.fetchone()[0])

    cur.execute("SELECT id, name, short_name FROM organizations WHERE is_active=true ORDER BY name")
    stats['organizations'] = [{'id': r[0], 'name': r[1], 'short_name': r[2]} for r in cur.fetchall()]

    overdue_loans = []
    cur.execute("""
        SELECT l.id, l.contract_no, m.id as member_id,
            COALESCE(m.last_name,'') || ' ' || COALESCE(m.first_name,'') || ' ' || COALESCE(m.middle_name,'') as member_name,
            l.balance, l.rate, l.end_date, l.org_id,
            COALESCE(o.short_name, o.name, '') as org_name
        FROM loans l
        JOIN members m ON m.id = l.member_id
        LEFT JOIN organizations o ON o.id = l.org_id
        WHERE l.status = 'overdue'%s
        ORDER BY l.end_date
    """ % org_filter_loans)
    for r in cur.fetchall():
        loan_id = r[0]
        cur.execute("""
            SELECT COALESCE(SUM(ls.payment_amount - COALESCE(ls.paid_amount,0)),0),
                   MIN(ls.payment_date),
                   MAX(CURRENT_DATE - ls.payment_date),
                   COALESCE(SUM(ls.penalty_amount),0)
            FROM loan_schedule ls
            WHERE ls.loan_id=%s AND ls.status IN ('overdue','pending','partial') AND ls.payment_date < CURRENT_DATE
        """ % loan_id)
        sched = cur.fetchone()
        overdue_loans.append({
            'loan_id': r[0], 'contract_no': r[1], 'member_id': r[2], 'member_name': r[3].strip(),
            'balance': float(r[4]), 'rate': float(r[5]), 'end_date': str(r[6]),
            'org_id': r[7], 'org_name': r[8],
            'overdue_amount': float(sched[0]) if sched[0] else 0,
            'overdue_since': str(sched[1]) if sched[1] else None,
            'overdue_days': int(sched[2]) if sched[2] else 0,
            'penalty_total': float(sched[3]) if sched[3] else 0
        })
    stats['overdue_loan_list'] = overdue_loans

    expiring_savings = []
    cur.execute("""
        SELECT s.id, s.contract_no, m.id as member_id,
            COALESCE(m.last_name,'') || ' ' || COALESCE(m.first_name,'') || ' ' || COALESCE(m.middle_name,'') as member_name,
            s.current_balance, s.accrued_interest, s.paid_interest, s.rate, s.end_date,
            s.org_id, COALESCE(o.short_name, o.name, '') as org_name
        FROM savings s
        JOIN members m ON m.id = s.member_id
        LEFT JOIN organizations o ON o.id = s.org_id
        WHERE s.status = 'active'
          AND s.end_date <= CURRENT_DATE + INTERVAL '30 days'
          AND s.end_date >= CURRENT_DATE%s
        ORDER BY s.end_date
    """ % org_filter_savings)
    total_refund = 0
    for r in cur.fetchall():
        refund = float(r[4]) + float(r[5]) - float(r[6])
        total_refund += refund
        expiring_savings.append({
            'saving_id': r[0], 'contract_no': r[1], 'member_id': r[2], 'member_name': r[3].strip(),
            'current_balance': float(r[4]), 'accrued_interest': float(r[5]),
            'paid_interest': float(r[6]), 'rate': float(r[7]), 'end_date': str(r[8]),
            'org_id': r[9], 'org_name': r[10],
            'refund_amount': round(refund, 2)
        })
    stats['expiring_savings'] = expiring_savings
    stats['expiring_savings_total'] = round(total_refund, 2)

    stats['smsaero_balance'] = get_smsaero_balance()

    return stats

def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode('utf-8'), bcrypt.gensalt(rounds=12)).decode('utf-8')

def verify_password(pw: str, stored_hash: str) -> bool:
    if not pw or not stored_hash:
        return False
    try:
        if stored_hash.startswith('$2b$') or stored_hash.startswith('$2a$'):
            return bcrypt.checkpw(pw.encode('utf-8'), stored_hash.encode('utf-8'))
        return hashlib.sha256(pw.encode()).hexdigest() == stored_hash
    except Exception:
        return False

def needs_rehash(stored_hash: str) -> bool:
    return bool(stored_hash) and not (stored_hash.startswith('$2b$') or stored_hash.startswith('$2a$'))

MAX_ATTEMPTS = {'sms': 5, 'password': 10, 'staff': 5}
BLOCK_MINUTES = {'sms': 15, 'password': 30, 'staff': 15}

def check_rate_limit(cur, key: str, action: str) -> dict | None:
    max_att = MAX_ATTEMPTS.get(action, 5)
    cur.execute(
        "SELECT attempts, blocked_until FROM auth_rate_limit WHERE key=%s",
        (key,)
    )
    row = cur.fetchone()
    if not row:
        return None
    attempts, blocked_until = row
    if blocked_until and blocked_until > datetime.now():
        secs = int((blocked_until - datetime.now()).total_seconds())
        mins = max(1, secs // 60)
        return {'error': f'Слишком много попыток. Попробуйте через {mins} мин.', '_status': 429}
    if attempts >= max_att:
        return None
    return None

def record_failed_attempt(cur, conn, key: str, action: str):
    max_att = MAX_ATTEMPTS.get(action, 5)
    block_min = BLOCK_MINUTES.get(action, 15)
    cur.execute(
        "INSERT INTO auth_rate_limit (key, attempts, last_attempt_at) VALUES (%s, 1, NOW()) "
        "ON CONFLICT (key) DO UPDATE SET "
        "attempts = auth_rate_limit.attempts + 1, "
        "last_attempt_at = NOW(), "
        "blocked_until = CASE "
        "  WHEN auth_rate_limit.attempts + 1 >= %s THEN NOW() + interval '%s minutes' "
        "  ELSE NULL END",
        (key, max_att, block_min)
    )
    conn.commit()

def reset_rate_limit(cur, conn, key: str):
    cur.execute("DELETE FROM auth_rate_limit WHERE key=%s", (key,))
    conn.commit()

def generate_sms_code():
    return '%06d' % (secrets.randbelow(900000) + 100000)

def send_smsaero(phone, text):
    email, api_key = get_smsaero_credentials()
    if not email or not api_key:
        return False, 'SMS-сервис не настроен'
    clean = ''.join(c for c in phone if c.isdigit())
    if len(clean) == 11 and clean[0] == '8':
        clean = '7' + clean[1:]
    if not clean.startswith('7') or len(clean) != 11:
        return False, 'Неверный формат номера телефона'
    params = urllib.parse.urlencode({'number': clean, 'text': text, 'sign': 'SMS Aero', 'channel': 'DIRECT'})
    url = 'https://gate.smsaero.ru/v2/sms/send?' + params
    credentials = base64.b64encode(f'{email}:{api_key}'.encode()).decode()
    req = urllib.request.Request(url, headers={'Authorization': f'Basic {credentials}', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            if data.get('success'):
                return True, None
            return False, data.get('message', 'Ошибка отправки SMS')
    except Exception as e:
        return False, str(e)

def get_smsaero_balance():
    email, api_key = get_smsaero_credentials()
    if not email or not api_key:
        return None
    url = 'https://gate.smsaero.ru/v2/balance'
    credentials = base64.b64encode(f'{email}:{api_key}'.encode()).decode()
    req = urllib.request.Request(url, headers={'Authorization': f'Basic {credentials}', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
            if data.get('success'):
                return float(data.get('data', {}).get('balance', 0))
    except Exception:
        pass
    return None

def extract_org_short_name(name, short_name):
    import re as _re
    for src in (short_name, name):
        if not src:
            continue
        m = _re.search(r'[«"\']([^»"\']+)[»"\']', src)
        if m:
            return m.group(1).strip()
    return (short_name or name or '').strip()


def get_org_for_user(cur, user_id):
    try:
        if user_id:
            cur.execute("SELECT member_id FROM users WHERE id = %d" % int(user_id))
            r = cur.fetchone()
            if r and r[0]:
                return get_org_for_member(cur, r[0])
    except Exception:
        pass
    return get_org_for_member(cur, None)


def get_org_for_member(cur, member_id):
    try:
        if member_id:
            cur.execute("""
                SELECT o.name, o.short_name, o.phone
                FROM member_organizations mo
                JOIN organizations o ON o.id = mo.org_id
                WHERE mo.member_id = %d AND mo.excluded_at IS NULL AND o.is_active = true
                ORDER BY mo.joined_at DESC LIMIT 1
            """ % int(member_id))
            row = cur.fetchone()
            if row:
                return {'name': extract_org_short_name(row[0], row[1]), 'phone': row[2] or ''}
        cur.execute("SELECT name, short_name, phone FROM organizations WHERE is_active=true ORDER BY id LIMIT 1")
        row = cur.fetchone()
        if row:
            return {'name': extract_org_short_name(row[0], row[1]), 'phone': row[2] or ''}
    except Exception:
        pass
    return {'name': '', 'phone': ''}


def generate_token():
    return secrets.token_hex(32)

def get_session_user(headers, cur):
    token = (headers or {}).get('X-Auth-Token') or (headers or {}).get('x-auth-token', '')
    if not token:
        return None
    cur.execute("SELECT cs.user_id, u.member_id, u.name, u.phone, u.role FROM client_sessions cs JOIN users u ON u.id=cs.user_id WHERE cs.token='%s' AND cs.expires_at > NOW()" % esc(token))
    row = cur.fetchone()
    if not row:
        return None
    return {'user_id': row[0], 'member_id': row[1], 'name': row[2], 'phone': row[3], 'role': row[4]}

def get_staff_session(params, headers, cur):
    token = (headers or {}).get('X-Auth-Token') or (headers or {}).get('x-auth-token', '')
    if not token:
        token = params.get('staff_token', '')
    if not token:
        return None
    cur.execute(
        "SELECT cs.user_id, u.name, u.role, u.login FROM client_sessions cs "
        "JOIN users u ON u.id=cs.user_id "
        "WHERE cs.token=%s AND cs.expires_at > NOW() AND u.role IN ('admin','manager','lawyer') AND u.status='active'",
        (token,)
    )
    row = cur.fetchone()
    if not row:
        return None
    return {'user_id': row[0], 'name': row[1], 'role': row[2], 'login': row[3]}

def handle_staff_auth(body, cur, conn, ip=''):
    action = body.get('action', '')

    if action == 'login':
        login = body.get('login', '').strip()
        password = body.get('password', '')
        if not login or not password:
            return {'error': 'Введите логин и пароль'}

        rl_key = f'staff:{ip}:{login}'
        rl = check_rate_limit(cur, rl_key, 'staff')
        if rl:
            return rl

        cur.execute(
            "SELECT id, name, role, login, password_hash FROM users "
            "WHERE login=%s AND role IN ('admin','manager','lawyer') AND status='active'",
            (login,)
        )
        row = cur.fetchone()
        if not row or not verify_password(password, row[4]):
            record_failed_attempt(cur, conn, rl_key, 'staff')
            audit_log(cur, None, 'login_failed', 'auth', None, login, '', ip)
            conn.commit()
            return {'error': 'Неверный логин или пароль'}
        user_id, name, role, ulogin, stored_hash = row
        reset_rate_limit(cur, conn, rl_key)
        if needs_rehash(stored_hash):
            cur.execute("UPDATE users SET password_hash=%s WHERE id=%s", (hash_password(password), user_id))
        token = generate_token()
        expires = (datetime.now() + timedelta(days=7)).strftime('%Y-%m-%d %H:%M:%S')
        cur.execute(
            "INSERT INTO client_sessions (user_id, token, expires_at) VALUES (%s, %s, %s)",
            (user_id, token, expires)
        )
        cur.execute("UPDATE users SET last_login=NOW() WHERE id=%s", (user_id,))
        staff_info = {'user_id': user_id, 'name': name, 'role': role}
        audit_log(cur, staff_info, 'login', 'auth', user_id, ulogin, '', ip)
        conn.commit()
        return {'success': True, 'token': token, 'user': {'name': name, 'role': role, 'login': ulogin}}

    if action == 'check':
        token = body.get('token', '')
        cur.execute(
            "SELECT u.id, u.name, u.role, u.login FROM users u "
            "JOIN client_sessions cs ON cs.user_id=u.id "
            "WHERE cs.token=%s AND cs.expires_at > NOW() AND u.role IN ('admin','manager','lawyer') AND u.status='active'",
            (token,)
        )
        row = cur.fetchone()
        if not row:
            return {'_status': 401, 'error': 'Не авторизован'}
        return {'success': True, 'user': {'name': row[1], 'role': row[2], 'login': row[3]}}

    if action == 'logout':
        token = body.get('token', '')
        cur.execute("UPDATE client_sessions SET expires_at=NOW() WHERE token=%s", (token,))
        conn.commit()
        return {'success': True}

    if action == 'change_password':
        token = body.get('token', '')
        old_pw = body.get('old_password', '')
        new_pw = body.get('new_password', '')
        if not new_pw or len(new_pw) < 8:
            return {'error': 'Новый пароль не менее 8 символов'}
        cur.execute(
            "SELECT cs.user_id FROM client_sessions cs WHERE cs.token=%s AND cs.expires_at > NOW()",
            (token,)
        )
        row = cur.fetchone()
        if not row:
            return {'_status': 401, 'error': 'Сессия истекла'}
        user_id = row[0]
        cur.execute("SELECT password_hash FROM users WHERE id=%s", (user_id,))
        cur_hash = cur.fetchone()[0]
        if cur_hash and not verify_password(old_pw, cur_hash):
            return {'error': 'Неверный текущий пароль'}
        new_hash = hash_password(new_pw)
        cur.execute("UPDATE users SET password_hash=%s WHERE id=%s", (new_hash, user_id))
        cur.execute(
            "UPDATE client_sessions SET expires_at=NOW() WHERE user_id=%s AND token!=%s",
            (user_id, token)
        )
        conn.commit()
        return {'success': True}

    return {'error': 'Неизвестное действие'}

def handle_users(method, params, body, staff, cur, conn):
    if staff['role'] != 'admin':
        return {'_status': 403, 'error': 'Только администратор может управлять пользователями'}

    if method == 'GET':
        user_id = params.get('id')
        if user_id:
            return query_one(cur, "SELECT id, login, name, email, phone, role, status, member_id, last_login, created_at FROM users WHERE id=%s" % user_id)
        return query_rows(cur, "SELECT id, login, name, email, phone, role, status, member_id, last_login, created_at FROM users ORDER BY created_at DESC")

    elif method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            login = body.get('login', '').strip()
            name = body.get('name', '').strip()
            role = body.get('role', 'manager')
            password = body.get('password', '')
            email = body.get('email', '')
            phone = body.get('phone', '')
            member_id = body.get('member_id')
            if not login or not name:
                return {'error': 'Логин и имя обязательны'}
            if role not in ('admin', 'manager', 'client', 'lawyer'):
                return {'error': 'Недопустимая роль'}
            if role == 'client' and not member_id:
                return {'error': 'Для клиента необходимо указать пайщика'}
            if not password or len(password) < 8:
                return {'error': 'Пароль не менее 8 символов'}
            cur.execute("SELECT id FROM users WHERE login=%s", (login,))
            if cur.fetchone():
                return {'error': 'Логин уже занят'}
            if member_id:
                cur.execute("SELECT id FROM users WHERE member_id=%s AND role='client'", (int(member_id),))
                if cur.fetchone():
                    return {'error': 'У этого пайщика уже есть учётная запись'}
            pw_hash = hash_password(password)
            cur.execute(
                "INSERT INTO users (login, name, email, phone, role, password_hash, member_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (login, name, email, phone, role, pw_hash, int(member_id) if member_id else None)
            )
            uid = cur.fetchone()[0]
            audit_log(cur, staff, 'create', 'user', uid, '%s (%s)' % (login, role), 'member_id: %s' % (member_id or ''), '')
            conn.commit()
            return {'id': uid, 'login': login}
        elif action == 'update':
            uid = body.get('id')
            if not uid:
                return {'error': 'Укажите id'}
            ALLOWED_USER_FIELDS = {'name', 'email', 'phone', 'role', 'status', 'login'}
            updates = []
            params_list = []
            for f in ALLOWED_USER_FIELDS:
                if f in body and body[f] is not None:
                    if f == 'role' and body[f] not in ('admin', 'manager', 'client', 'lawyer'):
                        return {'error': 'Недопустимая роль'}
                    if f == 'status' and body[f] not in ('active', 'blocked'):
                        return {'error': 'Недопустимый статус'}
                    updates.append(f"{f}=%s")
                    params_list.append(body[f])
            if 'member_id' in body:
                mid = body['member_id']
                if mid:
                    cur.execute("SELECT id FROM users WHERE member_id=%s AND role='client' AND id!=%s", (int(mid), int(uid)))
                    if cur.fetchone():
                        return {'error': 'У этого пайщика уже есть учётная запись'}
                    updates.append("member_id=%s")
                    params_list.append(int(mid))
                else:
                    updates.append("member_id=NULL")
            if body.get('password'):
                if len(body['password']) < 8:
                    return {'error': 'Пароль не менее 8 символов'}
                updates.append("password_hash=%s")
                params_list.append(hash_password(body['password']))
            if updates:
                params_list.append(int(uid))
                cur.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=%s", params_list)
                changed = [f for f in body if f not in ('id', 'entity', 'action', 'password') and f in ALLOWED_USER_FIELDS]
                if body.get('password'):
                    changed.append('password')
                audit_log(cur, staff, 'update', 'user', uid, '', ', '.join(changed), '')
                conn.commit()
            return {'success': True}
        elif action == 'delete':
            uid = body.get('id')
            if not uid:
                return {'error': 'Укажите id'}
            if int(uid) == staff['user_id']:
                return {'error': 'Нельзя удалить самого себя'}
            cur.execute("UPDATE users SET status='blocked' WHERE id=%s" % uid)
            cur.execute("UPDATE client_sessions SET expires_at=NOW() WHERE user_id=%s" % uid)
            audit_log(cur, staff, 'block', 'user', uid, '', '', '')
            conn.commit()
            return {'success': True}
        elif action == 'bulk_create_clients':
            default_password = body.get('password', '')
            if not default_password or len(default_password) < 8:
                return {'error': 'Пароль не менее 8 символов'}
            pw_hash = hash_password(default_password)
            cur.execute("SELECT m.id, m.member_no, m.phone, CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name) ELSE m.company_name END as name FROM members m WHERE m.status='active' AND NOT EXISTS (SELECT 1 FROM users u WHERE u.member_id=m.id AND u.role='client')")
            rows = cur.fetchall()
            created = 0
            skipped = 0
            skipped_reasons = []
            for r in rows:
                mid, mno, mphone, mname = r[0], r[1], r[2] or '', r[3] or 'Клиент'
                phone_digits = ''.join(c for c in mphone if c.isdigit())
                if len(phone_digits) == 11 and phone_digits[0] in ('7', '8'):
                    phone_digits = '7' + phone_digits[1:]
                elif len(phone_digits) == 10:
                    phone_digits = '7' + phone_digits
                if len(phone_digits) < 11:
                    skipped += 1
                    if len(skipped_reasons) < 5:
                        skipped_reasons.append('%s — нет телефона' % (mno or str(mid)))
                    continue
                login = phone_digits
                cur.execute("SELECT id FROM users WHERE login=%s", (login,))
                if cur.fetchone():
                    login = login + '_' + str(mid)
                cur.execute(
                    "INSERT INTO users (login, name, email, phone, role, password_hash, member_id) VALUES (%s, %s, '', %s, 'client', %s, %s)",
                    (login, mname, phone_digits, pw_hash, mid)
                )
                created += 1
            if created > 0:
                audit_log(cur, staff, 'bulk_create_clients', 'user', None, '', 'Создано: %s, пропущено: %s' % (created, skipped), '')
                conn.commit()
            return {'success': True, 'created': created, 'skipped': skipped, 'skipped_reasons': skipped_reasons, 'password': default_password}
    return {'error': 'Неизвестное действие'}

def handle_auth(method, body, cur, conn, ip=''):
    action = body.get('action', '')

    if action == 'send_sms':
        phone = body.get('phone', '').strip()
        if not phone:
            return {'error': 'Укажите номер телефона'}
        clean_phone = ''.join(c for c in phone if c.isdigit())
        if len(clean_phone) == 11 and clean_phone[0] == '8':
            clean_phone = '7' + clean_phone[1:]

        rl_key = f'sms:{ip}:{clean_phone[-10:]}'
        rl = check_rate_limit(cur, rl_key, 'sms')
        if rl:
            return rl

        cur.execute(
            "SELECT m.id, m.phone FROM members m WHERE "
            "REPLACE(REPLACE(REPLACE(REPLACE(m.phone,' ',''),'-',''),'(',''),')','') LIKE %s "
            "AND m.status='active'",
            ('%' + clean_phone[-10:] + '%',)
        )
        member = cur.fetchone()
        if not member:
            record_failed_attempt(cur, conn, rl_key, 'sms')
            return {'error': 'Пайщик с таким номером не найден. Обратитесь в КПК.'}

        member_id = member[0]
        cur.execute("SELECT id, password_hash FROM users WHERE member_id=%s AND role='client'", (member_id,))
        user_row = cur.fetchone()

        code = generate_sms_code()
        expires = (datetime.now() + timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M:%S')

        if user_row:
            user_id = user_row[0]
            has_password = bool(user_row[1])
            cur.execute("UPDATE users SET sms_code=%s, sms_code_expires=%s WHERE id=%s", (code, expires, user_id))
        else:
            cur.execute(
                "SELECT CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name) ELSE company_name END FROM members WHERE id=%s",
                (member_id,)
            )
            name_row = cur.fetchone()
            uname = name_row[0] if name_row else 'Клиент'
            cur.execute(
                "INSERT INTO users (member_id, name, email, phone, role, sms_code, sms_code_expires) VALUES (%s, %s, '', %s, 'client', %s, %s) RETURNING id",
                (member_id, uname, phone, code, expires)
            )
            user_id = cur.fetchone()[0]
            has_password = False

        conn.commit()
        sms_ok, sms_err = send_smsaero(phone, f'Ваш код для входа в личный кабинет: {code}')
        if not sms_ok:
            return {'error': f'Не удалось отправить SMS: {sms_err}'}
        return {'success': True, 'has_password': has_password, 'sms_sent': True}

    elif action == 'verify_sms':
        phone = body.get('phone', '').strip()
        code = body.get('code', '').strip()
        clean_phone = ''.join(c for c in phone if c.isdigit())

        rl_key = f'verify:{ip}:{clean_phone[-10:]}'
        rl = check_rate_limit(cur, rl_key, 'sms')
        if rl:
            return rl

        cur.execute(
            "SELECT u.id, u.password_hash, u.name, u.member_id FROM users u "
            "JOIN members m ON m.id=u.member_id "
            "WHERE REPLACE(REPLACE(REPLACE(REPLACE(m.phone,' ',''),'-',''),'(',''),')','') LIKE %s "
            "AND u.role='client' AND u.sms_code=%s AND u.sms_code_expires > NOW()",
            ('%' + clean_phone[-10:] + '%', code)
        )
        row = cur.fetchone()
        if not row:
            record_failed_attempt(cur, conn, rl_key, 'sms')
            return {'error': 'Неверный код или код истёк'}

        reset_rate_limit(cur, conn, rl_key)
        user_id, pw_hash, name, member_id = row[0], row[1], row[2], row[3]
        has_password = bool(pw_hash)

        cur.execute("UPDATE users SET sms_code=NULL, sms_code_expires=NULL WHERE id=%s", (user_id,))

        if has_password:
            token = generate_token()
            expires = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
            cur.execute(
                "INSERT INTO client_sessions (user_id, token, expires_at) VALUES (%s, %s, %s)",
                (user_id, token, expires)
            )
            cur.execute("UPDATE users SET last_login=NOW() WHERE id=%s", (user_id,))
            conn.commit()
            return {'success': True, 'has_password': True, 'authenticated': True, 'token': token, 'user': {'name': name, 'member_id': member_id}}
        else:
            temp_token = generate_token()
            expires = (datetime.now() + timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
            cur.execute(
                "INSERT INTO client_sessions (user_id, token, expires_at) VALUES (%s, %s, %s)",
                (user_id, temp_token, expires)
            )
            conn.commit()
            return {'success': True, 'has_password': False, 'setup_token': temp_token}

    elif action == 'set_password':
        token = body.get('setup_token') or body.get('token', '')
        password = body.get('password', '')
        if not password or len(password) < 8:
            return {'error': 'Пароль должен быть не менее 8 символов'}

        cur.execute(
            "SELECT cs.user_id FROM client_sessions cs WHERE cs.token=%s AND cs.expires_at > NOW()",
            (token,)
        )
        row = cur.fetchone()
        if not row:
            return {'error': 'Сессия истекла, повторите авторизацию'}

        user_id = row[0]
        pw_hash = hash_password(password)
        cur.execute("UPDATE users SET password_hash=%s WHERE id=%s", (pw_hash, user_id))
        cur.execute("UPDATE client_sessions SET expires_at=NOW() WHERE user_id=%s", (user_id,))

        new_token = generate_token()
        expires = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
        cur.execute(
            "INSERT INTO client_sessions (user_id, token, expires_at) VALUES (%s, %s, %s)",
            (user_id, new_token, expires)
        )
        cur.execute("UPDATE users SET last_login=NOW() WHERE id=%s", (user_id,))

        cur.execute("SELECT name, member_id FROM users WHERE id=%s", (user_id,))
        ur = cur.fetchone()
        conn.commit()
        return {'success': True, 'token': new_token, 'user': {'name': ur[0], 'member_id': ur[1]}}

    elif action == 'login_password':
        phone = body.get('phone', '').strip()
        login = body.get('login', '').strip()
        password = body.get('password', '')

        rl_key = f'password:{ip}:{login or phone}'
        rl = check_rate_limit(cur, rl_key, 'password')
        if rl:
            return rl

        candidate = None
        if login:
            clean_login = ''.join(c for c in login if c.isdigit())
            if clean_login and len(clean_login) >= 10:
                if len(clean_login) == 11 and clean_login[0] == '8':
                    clean_login = '7' + clean_login[1:]
                cur.execute(
                    "SELECT u.id, u.name, u.member_id, u.password_hash FROM users u "
                    "WHERE u.login=%s AND u.role='client' AND u.status='active'",
                    (clean_login,)
                )
                candidate = cur.fetchone()
                if not candidate:
                    cur.execute(
                        "SELECT u.id, u.name, u.member_id, u.password_hash FROM users u "
                        "JOIN members m ON m.id=u.member_id "
                        "WHERE REPLACE(REPLACE(REPLACE(REPLACE(m.phone,' ',''),'-',''),'(',''),')','') LIKE %s "
                        "AND u.role='client' AND u.status='active'",
                        ('%' + clean_login[-10:] + '%',)
                    )
                    candidate = cur.fetchone()
            else:
                cur.execute(
                    "SELECT u.id, u.name, u.member_id, u.password_hash FROM users u "
                    "WHERE u.login=%s AND u.role='client' AND u.status='active'",
                    (login,)
                )
                candidate = cur.fetchone()
        if not candidate and phone:
            clean_phone = ''.join(c for c in phone if c.isdigit())
            if len(clean_phone) == 11 and clean_phone[0] == '8':
                clean_phone = '7' + clean_phone[1:]
            cur.execute(
                "SELECT u.id, u.name, u.member_id, u.password_hash FROM users u "
                "JOIN members m ON m.id=u.member_id "
                "WHERE REPLACE(REPLACE(REPLACE(REPLACE(m.phone,' ',''),'-',''),'(',''),')','') LIKE %s "
                "AND u.role='client' AND u.status='active'",
                ('%' + clean_phone[-10:] + '%',)
            )
            candidate = cur.fetchone()

        if not candidate or not verify_password(password, candidate[3]):
            record_failed_attempt(cur, conn, rl_key, 'password')
            return {'error': 'Неверный логин/телефон или пароль'}

        reset_rate_limit(cur, conn, rl_key)
        user_id, name, member_id, stored_hash = candidate

        if needs_rehash(stored_hash):
            new_hash = hash_password(password)
            cur.execute("UPDATE users SET password_hash=%s WHERE id=%s", (new_hash, user_id))

        token = generate_token()
        expires = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
        cur.execute(
            "INSERT INTO client_sessions (user_id, token, expires_at) VALUES (%s, %s, %s)",
            (user_id, token, expires)
        )
        cur.execute("UPDATE users SET last_login=NOW() WHERE id=%s", (user_id,))
        conn.commit()
        return {'success': True, 'token': token, 'user': {'name': name, 'member_id': member_id}}

    elif action == 'change_password':
        token = body.get('token', '')
        old_pw = body.get('old_password', '')
        new_pw = body.get('new_password', '')
        if not new_pw or len(new_pw) < 8:
            return {'error': 'Новый пароль должен быть не менее 8 символов'}

        cur.execute(
            "SELECT cs.user_id FROM client_sessions cs WHERE cs.token=%s AND cs.expires_at > NOW()",
            (token,)
        )
        row = cur.fetchone()
        if not row:
            return {'error': 'Сессия истекла'}
        user_id = row[0]

        cur.execute("SELECT password_hash FROM users WHERE id=%s", (user_id,))
        cur_hash = cur.fetchone()[0]
        if cur_hash and not verify_password(old_pw, cur_hash):
            return {'error': 'Неверный текущий пароль'}

        new_hash = hash_password(new_pw)
        cur.execute("UPDATE users SET password_hash=%s WHERE id=%s", (new_hash, user_id))
        cur.execute(
            "UPDATE client_sessions SET expires_at=NOW() WHERE user_id=%s AND token!=%s",
            (user_id, token)
        )
        conn.commit()
        return {'success': True}

    elif action == 'logout':
        token = body.get('token', '')
        cur.execute("UPDATE client_sessions SET expires_at=NOW() WHERE token=%s", (token,))
        conn.commit()
        return {'success': True}

    elif action == 'check':
        token = body.get('token', '')
        cur.execute("SELECT u.id, u.name, u.member_id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at > NOW()" % esc(token))
        row = cur.fetchone()
        if not row:
            return {'error': 'Не авторизован'}
        return {'success': True, 'user': {'name': row[1], 'member_id': row[2]}}

    return {'error': 'Неизвестное действие'}

def handle_cabinet(method, params, body, headers, cur, conn=None):
    token = params.get('token') or body.get('token', '')
    if not token:
        token = (headers or {}).get('X-Auth-Token') or (headers or {}).get('x-auth-token', '')

    cur.execute("SELECT u.id, u.member_id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at > NOW()" % esc(token))
    row = cur.fetchone()
    if not row:
        return {'_status': 401, 'error': 'Не авторизован'}
    user_id = row[0]
    member_id = row[1]

    action = params.get('action') or body.get('action', 'overview')

    if action == 'overview':
        cur.execute("SELECT CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',middle_name) ELSE company_name END as name, member_no, phone, email FROM members WHERE id=%s" % member_id)
        mr = cur.fetchone()
        info = {'name': mr[0], 'member_no': mr[1], 'phone': mr[2], 'email': mr[3]} if mr else {}

        cur.execute("""
            UPDATE loans
            SET status = CASE
                WHEN EXISTS (
                    SELECT 1 FROM loan_schedule s
                    WHERE s.loan_id = loans.id AND s.status = 'overdue'
                ) THEN 'overdue'
                ELSE 'active'
            END,
            updated_at = NOW()
            WHERE member_id = %s
              AND status = 'holiday'
              AND holiday_end IS NOT NULL
              AND holiday_end <= CURRENT_DATE
        """ % member_id)

        loans = query_rows(cur, """
            SELECT l.id, l.contract_no, l.amount, l.rate, l.term_months, l.schedule_type, l.start_date, l.end_date,
                   l.monthly_payment, l.balance, l.status, l.org_id,
                   l.holiday_start, l.holiday_months, l.holiday_end,
                   o.name as org_name, o.short_name as org_short_name
            FROM loans l LEFT JOIN organizations o ON o.id=l.org_id
            WHERE l.member_id=%s ORDER BY l.created_at DESC
        """ % member_id)

        savings = query_rows(cur, """
            SELECT s.id, s.contract_no, s.amount, s.rate, s.term_months, s.payout_type, s.start_date, s.end_date,
                   s.accrued_interest, s.paid_interest, s.current_balance, s.status, s.org_id,
                   o.name as org_name, o.short_name as org_short_name,
                   COALESCE((SELECT SUM(da.daily_amount) FROM savings_daily_accruals da WHERE da.saving_id=s.id), 0) as total_daily_accrued,
                   (SELECT MAX(da.accrual_date) FROM savings_daily_accruals da WHERE da.saving_id=s.id) as last_accrual_date
            FROM savings s LEFT JOIN organizations o ON o.id=s.org_id
            WHERE s.member_id=%s ORDER BY s.created_at DESC
        """ % member_id)
        for sv in savings:
            sv['total_daily_accrued'] = float(sv['total_daily_accrued'])
            if sv.get('last_accrual_date'):
                sv['last_accrual_date'] = str(sv['last_accrual_date'])

        shares = query_rows(cur, """
            SELECT sa.id, sa.account_no, sa.balance, sa.total_in, sa.total_out, sa.status, sa.org_id,
                   o.name as org_name, o.short_name as org_short_name
            FROM share_accounts sa LEFT JOIN organizations o ON o.id=sa.org_id
            WHERE sa.member_id=%s ORDER BY sa.created_at DESC
        """ % member_id)

        active_loan_ids = [l['id'] for l in loans if l.get('status') in ('active', 'overdue')]
        if active_loan_ids:
            ids_str = ','.join(str(i) for i in active_loan_ids)
            next_rows = query_rows(cur, """
                SELECT loan_id, payment_date
                FROM loan_schedule
                WHERE loan_id IN (%s) AND status IN ('pending', 'partial', 'overdue')
                ORDER BY loan_id, payment_no
            """ % ids_str)
            next_map = {}
            for nr in next_rows:
                lid = nr['loan_id']
                if lid not in next_map:
                    next_map[lid] = str(nr['payment_date'])
            for l in loans:
                if l['id'] in next_map:
                    l['next_payment_date'] = next_map[l['id']]

        org_ids = set()
        for item in loans + savings + shares:
            if item.get('org_id'):
                org_ids.add(item['org_id'])
        orgs_map = {}
        if org_ids:
            org_rows = query_rows(cur, "SELECT id, name, short_name, inn, kpp, bank_name, bik, rs, ks FROM organizations WHERE id IN (%s)" % ','.join(str(i) for i in org_ids))
            for o in org_rows:
                orgs_map[o['id']] = o

        return {'info': info, 'loans': loans, 'savings': savings, 'shares': shares, 'organizations': orgs_map}

    elif action == 'loan_detail':
        loan_id = params.get('id') or body.get('id')
        loan = query_one(cur, "SELECT * FROM loans WHERE id=%s AND member_id=%s" % (loan_id, member_id))
        if not loan:
            return {'error': 'Договор не найден'}
        loan['schedule'] = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % loan_id)
        loan['payments'] = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s ORDER BY payment_date" % loan_id)
        return loan

    elif action == 'loan_certificate':
        loan_id = params.get('id') or body.get('id')
        date_from = params.get('date_from') or body.get('date_from', '')
        date_to = params.get('date_to') or body.get('date_to', '')
        if not loan_id or not date_from or not date_to:
            return {'error': 'Не указаны обязательные параметры'}
        loan = query_one(cur, "SELECT * FROM loans WHERE id=%s AND member_id=%s" % (loan_id, member_id))
        if not loan:
            return {'error': 'Договор не найден'}
        member = query_one(cur, "SELECT * FROM members WHERE id=%s" % member_id)
        if not member:
            return {'error': 'Пайщик не найден'}
        org_id = loan.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else load_org_settings(cur)
        else:
            org = load_org_settings(cur)
        payments = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s AND payment_date >= '%s' AND payment_date <= '%s' ORDER BY payment_date" % (loan_id, esc(date_from), esc(date_to)))
        total_principal = sum(float(p.get('principal_part', 0)) for p in payments)
        total_interest = sum(float(p.get('interest_part', 0)) for p in payments)
        total_penalty = sum(float(p.get('penalty_part', 0)) for p in payments)
        data = generate_loan_certificate_pdf(loan, member, org, date_from, date_to, total_principal, total_interest, total_penalty)
        ct = 'application/pdf'
        fn = 'certificate_%s_%s_%s.pdf' % (loan.get('contract_no', loan_id), date_from, date_to)
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    elif action == 'loan_closure':
        loan_id = params.get('id') or body.get('id')
        if not loan_id:
            return {'error': 'Не указан ID займа'}
        loan = query_one(cur, "SELECT * FROM loans WHERE id=%s AND member_id=%s" % (loan_id, member_id))
        if not loan:
            return {'error': 'Договор не найден'}
        if loan.get('status') != 'closed':
            return {'error': 'Займ не закрыт'}
        member = query_one(cur, "SELECT * FROM members WHERE id=%s" % member_id)
        if not member:
            return {'error': 'Пайщик не найден'}
        org_id = loan.get('org_id')
        if org_id:
            org_row = query_one(cur, "SELECT * FROM organizations WHERE id=%s" % org_id)
            org = org_row if org_row else load_org_settings(cur)
        else:
            org = load_org_settings(cur)
        cur.execute("SELECT MAX(payment_date) FROM loan_payments WHERE loan_id=%s" % loan_id)
        cd_row = cur.fetchone()
        closed_date = str(cd_row[0]) if cd_row and cd_row[0] else None
        data = generate_loan_closure_pdf(loan, member, org, closed_date)
        ct = 'application/pdf'
        fn = 'closure_%s.pdf' % loan.get('contract_no', loan_id)
        return {'file': base64.b64encode(data).decode('utf-8'), 'content_type': ct, 'filename': fn}

    elif action == 'saving_detail':
        saving_id = params.get('id') or body.get('id')
        saving = query_one(cur, "SELECT * FROM savings WHERE id=%s AND member_id=%s" % (saving_id, member_id))
        if not saving:
            return {'error': 'Договор не найден'}
        saving['schedule'] = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY period_no" % saving_id)
        cur.execute("SELECT COALESCE(SUM(daily_amount), 0), MAX(accrual_date) FROM savings_daily_accruals WHERE saving_id=%s" % saving_id)
        row = cur.fetchone()
        saving['total_daily_accrued'] = float(row[0])
        saving['last_accrual_date'] = str(row[1]) if row[1] else None
        saving['interest_payouts'] = query_rows(cur, "SELECT id, transaction_date, amount, description FROM savings_transactions WHERE saving_id=%s AND transaction_type='interest_payout' ORDER BY transaction_date DESC" % saving_id)
        saving['transactions'] = query_rows(cur, "SELECT id, transaction_date, amount, transaction_type, description FROM savings_transactions WHERE saving_id=%s AND transaction_type IN ('deposit','withdrawal') ORDER BY transaction_date DESC" % saving_id)
        return saving

    elif action == 'telegram_link':
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
        if not bot_token:
            cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
            row = cur.fetchone()
            if row:
                ch = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                bot_token = ch.get('bot_token', '')
        if not bot_token:
            return {'error': 'Telegram-бот не настроен. Обратитесь в КПК.'}
        try:
            url = 'https://api.telegram.org/bot%s/getMe' % bot_token
            req = urllib.request.Request(url)
            resp = urllib.request.urlopen(req, timeout=10)
            me = json.loads(resp.read().decode('utf-8'))
            bot_username = me.get('result', {}).get('username', '')
        except:
            return {'error': 'Не удалось получить данные бота'}
        code = secrets.token_hex(16)
        expires = (datetime.now() + timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
        cur.execute("DELETE FROM telegram_link_codes WHERE user_id=%s" % user_id)
        cur.execute("INSERT INTO telegram_link_codes (user_id, code, expires_at) VALUES (%s, '%s', '%s')" % (user_id, code, expires))
        conn.commit()
        return {'bot_username': bot_username, 'link_code': code, 'link_url': 'https://t.me/%s?start=%s' % (bot_username, code)}

    elif action == 'telegram_status':
        cur.execute("SELECT ts.id, ts.chat_id, ts.username, ts.first_name, ts.subscribed_at FROM telegram_subscribers ts WHERE ts.user_id=%s AND ts.active=true" % user_id)
        row = cur.fetchone()
        if row:
            return {'linked': True, 'chat_id': row[1], 'username': row[2] or '', 'first_name': row[3] or '', 'subscribed_at': serialize(row[4])}
        return {'linked': False}

    elif action == 'telegram_unlink':
        cur.execute("UPDATE telegram_subscribers SET active=false WHERE user_id=%s AND active=true" % user_id)
        conn.commit()
        return {'success': True}

    elif action == 'max_link':
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'error': 'MAX-бот не настроен. Обратитесь в КПК.'}
        try:
            url = 'https://botapi.max.ru/me?access_token=%s' % urllib.parse.quote(bot_token)
            req = urllib.request.Request(url)
            resp = urllib.request.urlopen(req, timeout=10)
            me = json.loads(resp.read().decode('utf-8'))
            bot_username = me.get('username', '')
        except:
            return {'error': 'Не удалось получить данные бота MAX'}
        code = secrets.token_hex(16)
        expires = (datetime.now() + timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
        cur.execute("DELETE FROM max_link_codes WHERE user_id=%s" % user_id)
        cur.execute("INSERT INTO max_link_codes (user_id, code, expires_at) VALUES (%s, '%s', '%s')" % (user_id, code, expires))
        conn.commit()
        return {'bot_username': bot_username, 'link_code': code, 'link_url': 'https://max.ru/%s?start=%s' % (bot_username, code)}

    elif action == 'max_status':
        cur.execute("SELECT ms.id, ms.chat_id, ms.username, ms.first_name, ms.subscribed_at FROM max_subscribers ms WHERE ms.user_id=%s AND ms.active=true" % user_id)
        row = cur.fetchone()
        if row:
            return {'linked': True, 'chat_id': row[1], 'username': row[2] or '', 'first_name': row[3] or '', 'subscribed_at': serialize(row[4])}
        return {'linked': False}

    elif action == 'max_unlink':
        cur.execute("UPDATE max_subscribers SET active=false WHERE user_id=%s AND active=true" % user_id)
        conn.commit()
        return {'success': True}

    return {'error': 'Неизвестное действие'}

def handle_audit(params, staff, cur):
    if staff.get('role') != 'admin':
        return {'_status': 403, 'error': 'Только администратор может просматривать журнал'}
    limit = min(int(params.get('limit', 100)), 500)
    offset = int(params.get('offset', 0))
    entity_filter = params.get('filter_entity', '')
    action_filter = params.get('filter_action', '')
    where = []
    if entity_filter:
        where.append("entity='%s'" % esc(entity_filter))
    if action_filter:
        where.append("action='%s'" % esc(action_filter))
    where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''
    cur.execute("SELECT COUNT(*) FROM audit_log%s" % where_sql)
    total = cur.fetchone()[0]
    rows = query_rows(cur, "SELECT * FROM audit_log%s ORDER BY created_at DESC LIMIT %s OFFSET %s" % (where_sql, limit, offset))
    return {'items': rows, 'total': total}

def handle_org_settings(method, body, staff, cur, conn):
    if staff['role'] != 'admin':
        return {'_status': 403, 'error': 'Только администратор может управлять настройками'}
    if method == 'GET':
        cur.execute("SELECT key, value FROM organization_settings ORDER BY id")
        rows = cur.fetchall()
        return {r[0]: r[1] for r in rows}
    elif method == 'POST':
        data = body.get('settings', {})
        allowed = ('name', 'inn', 'ogrn', 'director_fio', 'bank_name', 'bik', 'rs', 'phone', 'website', 'email', 'telegram', 'max_messenger')
        for k, v in data.items():
            if k in allowed:
                cur.execute("INSERT INTO organization_settings (key, value, updated_at) VALUES ('%s', '%s', NOW()) ON CONFLICT (key) DO UPDATE SET value='%s', updated_at=NOW()" % (esc(k), esc(v), esc(v)))
        audit_log(cur, staff, 'update', 'org_settings', None, '', ', '.join(data.keys()), '')
        conn.commit()
        return {'success': True}
    return {'error': 'Неизвестный метод'}

def handle_organizations(method, params, body, staff, cur, conn, ip=''):
    if method == 'GET':
        org_id = params.get('id')
        if org_id:
            return query_one(cur, "SELECT * FROM organizations WHERE id=%s AND is_active=true" % org_id)
        return query_rows(cur, "SELECT * FROM organizations WHERE is_active=true ORDER BY name")

    elif method == 'POST':
        action = body.get('action', 'create')

        if action == 'create':
            if staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может создавать организации'}
            cur.execute("""
                INSERT INTO organizations (name, short_name, inn, ogrn, kpp, director_fio, director_position,
                    legal_address, actual_address, bank_name, bik, rs, ks, phone, email, website, telegram, max_messenger, logo_url)
                VALUES ('%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s', '%s')
                RETURNING id
            """ % (
                esc(body.get('name', '')), esc(body.get('short_name', '')), esc(body.get('inn', '')),
                esc(body.get('ogrn', '')), esc(body.get('kpp', '')), esc(body.get('director_fio', '')),
                esc(body.get('director_position', '')), esc(body.get('legal_address', '')),
                esc(body.get('actual_address', '')), esc(body.get('bank_name', '')),
                esc(body.get('bik', '')), esc(body.get('rs', '')), esc(body.get('ks', '')),
                esc(body.get('phone', '')), esc(body.get('email', '')), esc(body.get('website', '')),
                esc(body.get('telegram', '')), esc(body.get('max_messenger', '')), esc(body.get('logo_url', ''))
            ))
            org_id = cur.fetchone()[0]
            audit_log(cur, staff, 'create', 'organization', org_id, esc(body.get('name', '')), '', ip)
            conn.commit()
            return {'id': org_id}

        elif action == 'update':
            if staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может редактировать организации'}
            org_id = body.get('id')
            if not org_id:
                return {'error': 'Не указан id организации'}
            fields = []
            allowed = ('name', 'short_name', 'inn', 'ogrn', 'kpp', 'director_fio', 'director_position',
                        'legal_address', 'actual_address', 'bank_name', 'bik', 'rs', 'ks',
                        'phone', 'email', 'website', 'telegram', 'max_messenger', 'logo_url',
                        'signature_url', 'stamp_url')
            for k in allowed:
                if k in body:
                    fields.append("%s='%s'" % (k, esc(body[k])))
            if fields:
                fields.append("updated_at=NOW()")
                cur.execute("UPDATE organizations SET %s WHERE id=%s" % (', '.join(fields), org_id))
            audit_log(cur, staff, 'update', 'organization', org_id, esc(body.get('name', '')), '', ip)
            conn.commit()
            return {'success': True}

        elif action == 'upload_logo':
            if staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может загружать логотип'}
            org_id = body.get('id')
            if not org_id:
                return {'error': 'Не указан id организации'}
            logo_b64 = body.get('logo')
            if not logo_b64:
                return {'error': 'Не передан логотип'}
            allowed_types = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/svg+xml': 'svg'}
            ct = body.get('content_type', 'image/png')
            if ct not in allowed_types:
                return {'_status': 400, 'error': 'Недопустимый формат. Допустимы: PNG, JPEG, WebP, SVG'}
            import boto3
            logo_data = base64.b64decode(logo_b64)
            if len(logo_data) > 2 * 1024 * 1024:
                return {'_status': 400, 'error': 'Файл слишком большой. Максимум 2 МБ'}
            ext = allowed_types[ct]
            s3 = boto3.client('s3',
                endpoint_url='https://bucket.poehali.dev',
                aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
                aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'])
            s3_key = 'org_logos/%s.%s' % (org_id, ext)
            s3.put_object(Bucket='files', Key=s3_key, Body=logo_data, ContentType=ct)
            cdn_url = 'https://cdn.poehali.dev/projects/%s/bucket/%s' % (os.environ['AWS_ACCESS_KEY_ID'], s3_key)
            cur.execute("UPDATE organizations SET logo_url='%s', updated_at=NOW() WHERE id=%s" % (esc(cdn_url), org_id))
            audit_log(cur, staff, 'upload_logo', 'organization', org_id, '', '', ip)
            conn.commit()
            return {'success': True, 'logo_url': cdn_url}

        elif action == 'upload_image':
            if staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Недостаточно прав'}
            org_id = body.get('id')
            image_type = body.get('image_type')
            if not org_id or image_type not in ('signature', 'stamp'):
                return {'error': 'Не указан id или тип изображения'}
            img_b64 = body.get('image')
            if not img_b64:
                return {'error': 'Не передано изображение'}
            allowed_types = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}
            ct = body.get('content_type', 'image/png')
            if ct not in allowed_types:
                return {'_status': 400, 'error': 'Допустимы: PNG, JPEG, WebP'}
            import boto3
            img_data = base64.b64decode(img_b64)
            if len(img_data) > 2 * 1024 * 1024:
                return {'_status': 400, 'error': 'Файл слишком большой. Максимум 2 МБ'}
            ext = allowed_types[ct]
            s3 = boto3.client('s3',
                endpoint_url='https://bucket.poehali.dev',
                aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
                aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'])
            s3_key = 'org_%s/%s.%s' % (image_type, org_id, ext)
            s3.put_object(Bucket='files', Key=s3_key, Body=img_data, ContentType=ct)
            cdn_url = 'https://cdn.poehali.dev/projects/%s/bucket/%s' % (os.environ['AWS_ACCESS_KEY_ID'], s3_key)
            col = 'signature_url' if image_type == 'signature' else 'stamp_url'
            cur.execute("UPDATE organizations SET %s='%s', updated_at=NOW() WHERE id=%s" % (col, esc(cdn_url), org_id))
            audit_log(cur, staff, 'upload_%s' % image_type, 'organization', org_id, '', '', ip)
            conn.commit()
            return {'success': True, 'url': cdn_url}

        elif action == 'delete':
            if staff.get('role') != 'admin':
                return {'_status': 403, 'error': 'Только администратор может удалять организации'}
            org_id = body.get('id')
            if not org_id:
                return {'error': 'Не указан id организации'}
            cur.execute("UPDATE organizations SET is_active=false, updated_at=NOW() WHERE id=%s" % org_id)
            audit_log(cur, staff, 'delete', 'organization', org_id, '', '', ip)
            conn.commit()
            return {'success': True}

    return {'error': 'Неизвестный метод'}

DADATA_URLS = {
    'party': 'https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/party',
    'address': 'https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/address',
    'fms_unit': 'https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/fms_unit',
    'bank': 'https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/bank',
}

def handle_dadata(body):
    """Проксирование запросов к DaData API"""
    action = body.get('action', '')
    query = body.get('query', '')
    if not query:
        return {'suggestions': []}
    url = DADATA_URLS.get(action)
    if not url:
        return {'error': 'Неизвестный тип подсказки: %s' % action}
    token = os.environ.get('DADATA_API_KEY', '')
    if not token:
        return {'error': 'DADATA_API_KEY не настроен'}
    payload = json.dumps({'query': query, 'count': 7}).encode('utf-8')
    req = urllib.request.Request(url, data=payload, headers={
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Authorization': 'Token %s' % token,
    })
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except Exception as e:
        return {'suggestions': [], '_error': str(e)}

def handle_push(method, params, body, staff, cur, conn, src_ip=''):
    """Управление Web Push уведомлениями"""
    action = body.get('action') or params.get('action', '')

    if action == 'vapid_key':
        vk = os.environ.get('VAPID_PUBLIC_KEY', '')
        return {'vapid_public_key': vk}

    if action == 'subscribe':
        token = body.get('token') or params.get('token', '')
        if not token:
            return {'error': 'Требуется токен'}
        cur.execute("SELECT u.id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at>NOW()" % token.replace("'", "''"))
        row = cur.fetchone()
        if not row:
            return {'error': 'Недействительная сессия'}
        user_id = row[0]
        sub = body.get('subscription', {})
        endpoint = sub.get('endpoint', '')
        keys = sub.get('keys', {})
        p256dh = keys.get('p256dh', '')
        auth_key = keys.get('auth', '')
        if not endpoint or not p256dh or not auth_key:
            return {'error': 'Неверные данные подписки'}
        ua = body.get('user_agent', '')
        cur.execute("""INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, user_agent)
            VALUES (%d, '%s', '%s', '%s', '%s')
            ON CONFLICT (user_id, endpoint) DO UPDATE SET p256dh='%s', auth='%s', user_agent='%s', created_at=NOW()""" % (
            user_id,
            endpoint.replace("'", "''"), p256dh.replace("'", "''"), auth_key.replace("'", "''"), ua.replace("'", "''"),
            p256dh.replace("'", "''"), auth_key.replace("'", "''"), ua.replace("'", "''")))
        conn.commit()
        return {'success': True}

    if action == 'unsubscribe':
        token = body.get('token') or params.get('token', '')
        if not token:
            return {'error': 'Требуется токен'}
        cur.execute("SELECT u.id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at>NOW()" % token.replace("'", "''"))
        row = cur.fetchone()
        if not row:
            return {'error': 'Недействительная сессия'}
        user_id = row[0]
        endpoint = body.get('endpoint', '')
        if endpoint:
            cur.execute("UPDATE push_subscriptions SET user_agent='unsubscribed' WHERE user_id=%d AND endpoint='%s'" % (user_id, endpoint.replace("'", "''")))
        else:
            cur.execute("UPDATE push_subscriptions SET user_agent='unsubscribed' WHERE user_id=%d" % user_id)
        conn.commit()
        return {'success': True}

    if action == 'check_subscription':
        token = body.get('token') or params.get('token', '')
        if not token:
            return {'subscribed': False}
        cur.execute("SELECT u.id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at>NOW()" % token.replace("'", "''"))
        row = cur.fetchone()
        if not row:
            return {'subscribed': False}
        cur.execute("SELECT COUNT(*) FROM push_subscriptions WHERE user_id=%d AND user_agent!='unsubscribed'" % row[0])
        cnt = cur.fetchone()[0]
        return {'subscribed': cnt > 0}

    if action == 'my_messages':
        token = body.get('token') or params.get('token', '')
        if not token:
            return {'error': 'Требуется токен'}
        cur.execute("SELECT u.id FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at>NOW()" % token.replace("'", "''"))
        row = cur.fetchone()
        if not row:
            return {'error': 'Недействительная сессия', '_status': 401}
        user_id = row[0]
        cur.execute("""
            SELECT pm.id, pm.title, pm.body, pm.url, pm.sent_at, pml.status as delivery_status
            FROM push_message_log pml
            JOIN push_messages pm ON pm.id = pml.message_id
            WHERE pml.user_id = %d AND pm.status = 'sent'
            ORDER BY pm.sent_at DESC
            LIMIT 50
        """ % user_id)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
        return rows

    if not staff:
        return {'error': 'Требуется авторизация', '_status': 401}

    if action == 'stats':
        cur.execute("SELECT COUNT(*) FROM push_subscriptions WHERE user_agent NOT IN ('unsubscribed','expired','reset')")
        total_subs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(DISTINCT user_id) FROM push_subscriptions WHERE user_agent NOT IN ('unsubscribed','expired','reset')")
        unique_users = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM push_messages")
        total_messages = cur.fetchone()[0]
        return {'total_subscriptions': total_subs, 'unique_users': unique_users, 'total_messages': total_messages}

    if action == 'subscribers':
        cur.execute("""SELECT ps.user_id, u.name, u.phone, u.email, COUNT(ps.id) as devices, MAX(ps.created_at) as last_sub
            FROM push_subscriptions ps
            JOIN users u ON u.id=ps.user_id
            WHERE ps.user_agent NOT IN ('unsubscribed','expired','reset')
            GROUP BY ps.user_id, u.name, u.phone, u.email
            ORDER BY last_sub DESC""")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, datetime):
                    r[k] = v.isoformat()
        return rows

    if action == 'messages':
        limit = int(params.get('limit', 50))
        offset = int(params.get('offset', 0))
        cur.execute("""SELECT pm.*, u.name as created_by_name
            FROM push_messages pm LEFT JOIN users u ON u.id=pm.created_by
            ORDER BY pm.created_at DESC""")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
                elif isinstance(v, Decimal):
                    r[k] = float(v)
            r['is_auto'] = False

        rows.extend(get_auto_reminder_history(cur, 'push_auto_log', 'push'))
        rows.sort(key=lambda r: r['created_at'], reverse=True)
        total = len(rows)
        rows = rows[offset:offset + limit]
        return {'items': rows, 'total': total}

    if action == 'send':
        title = body.get('title', '').strip()
        msg_body = body.get('body', '').strip()
        url = body.get('url', '').strip()
        target = body.get('target', 'all')
        target_user_ids = body.get('target_user_ids', [])
        if not title or not msg_body:
            return {'error': 'Укажите заголовок и текст сообщения'}

        cur.execute("""INSERT INTO push_messages (title, body, url, target, target_user_ids, created_by, status)
            VALUES ('%s', '%s', '%s', '%s', %s, %d, 'sending') RETURNING id""" % (
            title.replace("'", "''"), msg_body.replace("'", "''"), url.replace("'", "''"),
            target.replace("'", "''"),
            "ARRAY[%s]::integer[]" % ','.join(str(int(i)) for i in target_user_ids) if target_user_ids else 'NULL',
            staff['user_id']))
        message_id = cur.fetchone()[0]
        conn.commit()

        if target == 'all':
            cur.execute("SELECT id, user_id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_agent NOT IN ('unsubscribed','expired','reset')")
        elif target == 'selected' and target_user_ids:
            ids_str = ','.join(str(int(i)) for i in target_user_ids)
            cur.execute("SELECT id, user_id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id IN (%s) AND user_agent NOT IN ('unsubscribed','expired','reset')" % ids_str)
        else:
            return {'error': 'Неверный тип рассылки'}

        subs = cur.fetchall()
        sent = 0
        failed = 0
        vapid_private = os.environ.get('VAPID_PRIVATE_KEY', '')
        vapid_email = os.environ.get('VAPID_EMAIL', 'mailto:admin@example.com')
        vapid_public = os.environ.get('VAPID_PUBLIC_KEY', '')

        if not vapid_private or not vapid_public:
            cur.execute("UPDATE push_messages SET status='error', sent_count=0, failed_count=0 WHERE id=%d" % message_id)
            conn.commit()
            return {'error': 'VAPID ключи не настроены'}

        try:
            from pywebpush import webpush, WebPushException
        except ImportError:
            cur.execute("UPDATE push_messages SET status='error' WHERE id=%d" % message_id)
            conn.commit()
            return {'error': 'Библиотека pywebpush не установлена'}

        payload = json.dumps({'title': title, 'body': msg_body, 'url': url, 'message_id': message_id})

        for sub_row in subs:
            sub_id, uid, endpoint, p256dh, auth_key = sub_row
            try:
                webpush(
                    subscription_info={'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth_key}},
                    data=payload,
                    vapid_private_key=vapid_private,
                    vapid_claims={'sub': vapid_email}
                )
                cur.execute("INSERT INTO push_message_log (message_id, subscription_id, user_id, status) VALUES (%d, %d, %d, 'sent')" % (message_id, sub_id, uid))
                sent += 1
            except Exception as e:
                err_str = str(e)[:500].replace("'", "''")
                cur.execute("INSERT INTO push_message_log (message_id, subscription_id, user_id, status, error_text) VALUES (%d, %d, %d, 'failed', '%s')" % (message_id, sub_id, uid, err_str))
                failed += 1
                if '410' in str(e) or '404' in str(e):
                    cur.execute("UPDATE push_subscriptions SET user_agent='expired' WHERE id=%d" % sub_id)

        cur.execute("UPDATE push_messages SET status='sent', sent_count=%d, failed_count=%d, sent_at=NOW() WHERE id=%d" % (sent, failed, message_id))
        conn.commit()
        return {'success': True, 'message_id': message_id, 'sent': sent, 'failed': failed}

    if action == 'message_log':
        message_id = int(params.get('id') or body.get('id', 0))
        if not message_id:
            return {'error': 'Укажите id сообщения'}
        cur.execute("""SELECT pml.*, u.name as user_name
            FROM push_message_log pml LEFT JOIN users u ON u.id=pml.user_id
            WHERE pml.message_id=%d ORDER BY pml.created_at DESC""" % message_id)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, datetime):
                    r[k] = v.isoformat()
        return rows

    if action == 'get_settings':
        cur.execute("SELECT key, value FROM push_settings")
        rows = cur.fetchall()
        return {r[0]: r[1] for r in rows}

    if action == 'save_settings':
        settings = body.get('settings', {})
        allowed = {'enabled', 'reminder_days', 'overdue_notify', 'remind_time', 'savings_enabled', 'savings_reminder_days', 'savings_remind_time',
                   'tpl_payment_today_title', 'tpl_payment_today_body',
                   'tpl_payment_tomorrow_title', 'tpl_payment_tomorrow_body',
                   'tpl_payment_days_title', 'tpl_payment_days_body',
                   'tpl_overdue_title', 'tpl_overdue_body',
                   'tpl_savings_today_title', 'tpl_savings_today_body',
                   'tpl_savings_tomorrow_title', 'tpl_savings_tomorrow_body',
                   'tpl_savings_days_title', 'tpl_savings_days_body'}
        for k, v in settings.items():
            if k not in allowed:
                continue
            val = str(v).replace("'", "''")
            cur.execute("SELECT id FROM push_settings WHERE key='%s'" % k)
            if cur.fetchone():
                cur.execute("UPDATE push_settings SET value='%s', updated_at=NOW() WHERE key='%s'" % (val, k))
            else:
                cur.execute("INSERT INTO push_settings (key, value) VALUES ('%s', '%s')" % (k, val))
        conn.commit()
        return {'success': True}

    return {'error': 'Неизвестное действие: %s' % action}

AUTO_REMINDER_TITLES = {
    'reminder_today': 'Автонапоминание: платёж сегодня',
    'reminder_1d': 'Автонапоминание: платёж завтра',
    'overdue': 'Автонапоминание: просрочка платежа',
    'savings_end_today': 'Автонапоминание: сбережения истекают сегодня',
    'savings_end_1d': 'Автонапоминание: сбережения истекают завтра',
    'savings_end': 'Автонапоминание: скоро истекают сбережения',
}

def humanize_auto_reminder_type(rtype):
    """Преобразует технический reminder_type автоматической рассылки в понятное название."""
    base = re.sub(r'_\d{4}-\d{2}-\d{2}$', '', rtype)
    base = re.sub(r'^(sms_|tg_|max_)', '', base)
    if base in AUTO_REMINDER_TITLES:
        return AUTO_REMINDER_TITLES[base]
    m = re.match(r'reminder_(\d+)d$', base)
    if m:
        return 'Автонапоминание: платёж через %s дн.' % m.group(1)
    m = re.match(r'savings_end_(\d+)d$', base)
    if m:
        return 'Автонапоминание: сбережения истекают через %s дн.' % m.group(1)
    if base.startswith('overdue'):
        return 'Автонапоминание: просрочка платежа'
    return 'Автонапоминание'

def get_auto_reminder_history(cur, table, channel_label):
    """Собирает сгруппированную историю автоматических рассылок (cron) из служебной таблицы *_auto_log
    в формате, совместимом с ручными рассылками из notification_history."""
    cur.execute("""
        SELECT reminder_type, DATE_TRUNC('minute', sent_at) as sent_min, COUNT(*)
        FROM %s
        GROUP BY reminder_type, DATE_TRUNC('minute', sent_at)
        ORDER BY sent_min DESC
    """ % table)
    items = []
    for idx, (rtype, sent_min, cnt) in enumerate(cur.fetchall()):
        items.append({
            'id': -(idx + 1),
            'channel': channel_label,
            'title': humanize_auto_reminder_type(rtype),
            'body': 'Отправлено автоматически по расписанию cron',
            'url': None,
            'target': 'auto',
            'target_user_ids': None,
            'sent_count': cnt,
            'failed_count': 0,
            'status': 'sent',
            'created_by': None,
            'created_by_name': 'Автоматически',
            'created_at': sent_min.isoformat(),
            'sent_at': sent_min.isoformat(),
            'error_text': None,
            'is_auto': True,
        })
    return items

def handle_notifications(method, params, body, staff, cur, conn):
    """Управление уведомлениями: Telegram, Email, общая история"""
    if not staff:
        return {'error': 'Требуется авторизация', '_status': 401}
    
    action = body.get('action') or params.get('action', '')

    if action == 'channels':
        cur.execute("SELECT id, channel, enabled, settings, updated_at FROM notification_channels ORDER BY id")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
        return rows

    if action == 'save_channel':
        channel = body.get('channel', '')
        enabled = body.get('enabled')
        settings = body.get('settings', {})
        if channel not in ('push', 'telegram', 'email', 'max', 'sms'):
            return {'error': 'Неизвестный канал'}
        parts = []
        if enabled is not None:
            parts.append("enabled=%s" % ('true' if enabled else 'false'))
        if settings:
            import json as jn
            parts.append("settings='%s'::jsonb" % jn.dumps(settings, ensure_ascii=False).replace("'", "''"))
        if parts:
            parts.append("updated_at=NOW()")
            cur.execute("UPDATE notification_channels SET %s WHERE channel='%s'" % (', '.join(parts), channel))
            conn.commit()
        return {'success': True}

    if action == 'telegram_subscribers':
        cur.execute("""SELECT ts.id, ts.user_id, u.name, ts.chat_id, ts.username, ts.first_name, ts.subscribed_at, ts.active
            FROM telegram_subscribers ts LEFT JOIN users u ON u.id=ts.user_id
            WHERE ts.active=true ORDER BY ts.subscribed_at DESC""")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
        return rows

    if action == 'send_telegram':
        title = body.get('title', '').strip()
        msg_body = body.get('body', '').strip()
        target = body.get('target', 'all')
        target_user_ids = body.get('target_user_ids', [])
        if not msg_body:
            return {'error': 'Введите текст сообщения'}

        cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
        row = cur.fetchone()
        if not row:
            return {'error': 'Канал Telegram не настроен'}
        ch_settings = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        bot_token = ch_settings.get('bot_token', '')
        if not bot_token:
            return {'error': 'Не указан токен бота Telegram'}

        base_text = title + '\n\n' + msg_body if title else msg_body

        if target == 'all':
            cur.execute("SELECT id, user_id, chat_id FROM telegram_subscribers WHERE active=true")
        elif target == 'selected' and target_user_ids:
            ids_str = ','.join(str(int(i)) for i in target_user_ids)
            cur.execute("SELECT id, user_id, chat_id FROM telegram_subscribers WHERE user_id IN (%s) AND active=true" % ids_str)
        else:
            return {'error': 'Неверный тип рассылки'}

        subs = cur.fetchall()
        cur.execute("""INSERT INTO notification_history (channel, title, body, target, target_user_ids, created_by, status)
            VALUES ('telegram', '%s', '%s', '%s', %s, %d, 'sending') RETURNING id""" % (
            title.replace("'", "''"), msg_body.replace("'", "''"), target.replace("'", "''"),
            "ARRAY[%s]::integer[]" % ','.join(str(int(i)) for i in target_user_ids) if target_user_ids else 'NULL',
            staff['user_id']))
        notif_id = cur.fetchone()[0]
        conn.commit()

        sent = 0
        failed = 0
        for sub_row in subs:
            sub_id, user_id, chat_id = sub_row
            try:
                org = get_org_for_user(cur, user_id)
                try:
                    text = base_text.format(org_name=org['name'], org_phone=org['phone'])
                except Exception:
                    text = base_text.replace('{org_name}', org['name']).replace('{org_phone}', org['phone'])
                url = 'https://api.telegram.org/bot%s/sendMessage' % bot_token
                data = json.dumps({'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML'}).encode('utf-8')
                req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
                resp = urllib.request.urlopen(req, timeout=10)
                resp.read()
                sent += 1
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status) VALUES (%d, %s, 'telegram', 'sent')" % (notif_id, user_id or 'NULL'))
            except Exception as e:
                failed += 1
                err = str(e).replace("'", "''")[:500]
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status, error_text) VALUES (%d, %s, 'telegram', 'failed', '%s')" % (notif_id, user_id or 'NULL', err))

        cur.execute("UPDATE notification_history SET status='sent', sent_count=%d, failed_count=%d, sent_at=NOW() WHERE id=%d" % (sent, failed, notif_id))
        conn.commit()
        return {'success': True, 'notification_id': notif_id, 'sent': sent, 'failed': failed}

    if action == 'send_email':
        title = body.get('title', '').strip()
        msg_body = body.get('body', '').strip()
        target = body.get('target', 'all')
        target_user_ids = body.get('target_user_ids', [])
        if not title or not msg_body:
            return {'error': 'Заполните заголовок и текст'}

        cur.execute("SELECT settings FROM notification_channels WHERE channel='email'")
        row = cur.fetchone()
        if not row:
            return {'error': 'Канал Email не настроен'}
        ch_settings = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        smtp_host = ch_settings.get('smtp_host', '')
        smtp_port = int(ch_settings.get('smtp_port', 587))
        smtp_user = ch_settings.get('smtp_user', '')
        smtp_pass = ch_settings.get('smtp_pass', '')
        from_email = ch_settings.get('from_email', '')
        from_name = ch_settings.get('from_name', '')
        if not smtp_host or not smtp_user or not from_email:
            return {'error': 'SMTP не настроен. Заполните настройки Email'}

        if target == 'all':
            cur.execute("SELECT id, name, email FROM users WHERE email IS NOT NULL AND email != '' AND status='active'")
        elif target == 'selected' and target_user_ids:
            ids_str = ','.join(str(int(i)) for i in target_user_ids)
            cur.execute("SELECT id, name, email FROM users WHERE id IN (%s) AND email IS NOT NULL AND email != ''" % ids_str)
        else:
            return {'error': 'Неверный тип рассылки'}

        recipients = cur.fetchall()
        cur.execute("""INSERT INTO notification_history (channel, title, body, target, target_user_ids, created_by, status)
            VALUES ('email', '%s', '%s', '%s', %s, %d, 'sending') RETURNING id""" % (
            title.replace("'", "''"), msg_body.replace("'", "''"), target.replace("'", "''"),
            "ARRAY[%s]::integer[]" % ','.join(str(int(i)) for i in target_user_ids) if target_user_ids else 'NULL',
            staff['user_id']))
        notif_id = cur.fetchone()[0]
        conn.commit()

        import smtplib
        from email.mime.text import MIMEText
        from email.mime.multipart import MIMEMultipart

        sent = 0
        failed = 0
        for rec in recipients:
            user_id, user_name, user_email = rec
            try:
                msg = MIMEMultipart('alternative')
                msg['Subject'] = title
                msg['From'] = '%s <%s>' % (from_name, from_email) if from_name else from_email
                msg['To'] = user_email
                html_body = '<html><body><p>%s</p></body></html>' % msg_body.replace('\n', '<br>')
                msg.attach(MIMEText(msg_body, 'plain', 'utf-8'))
                msg.attach(MIMEText(html_body, 'html', 'utf-8'))
                with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                    server.starttls()
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(from_email, [user_email], msg.as_string())
                sent += 1
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status) VALUES (%d, %d, 'email', 'sent')" % (notif_id, user_id))
            except Exception as e:
                failed += 1
                err = str(e).replace("'", "''")[:500]
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status, error_text) VALUES (%d, %d, 'email', 'failed', '%s')" % (notif_id, user_id, err))

        cur.execute("UPDATE notification_history SET status='sent', sent_count=%d, failed_count=%d, sent_at=NOW() WHERE id=%d" % (sent, failed, notif_id))
        conn.commit()
        return {'success': True, 'notification_id': notif_id, 'sent': sent, 'failed': failed}

    if action == 'history':
        channel = params.get('channel', '')
        limit = int(params.get('limit', 50))
        offset = int(params.get('offset', 0))
        where = "WHERE nh.channel='%s'" % channel.replace("'", "''") if channel else ""
        cur.execute("""SELECT nh.*, u.name as created_by_name
            FROM notification_history nh LEFT JOIN users u ON u.id=nh.created_by
            %s ORDER BY nh.created_at DESC""" % where)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
                elif isinstance(v, Decimal):
                    r[k] = float(v)
            r['is_auto'] = False

        auto_table = {'sms': 'sms_auto_log', 'telegram': 'telegram_auto_log', 'max': 'max_auto_log'}.get(channel)
        if auto_table:
            rows.extend(get_auto_reminder_history(cur, auto_table, channel))

        rows.sort(key=lambda r: r['created_at'], reverse=True)
        total = len(rows)
        rows = rows[offset:offset + limit]
        return {'items': rows, 'total': total}

    if action == 'history_log':
        notif_id = int(params.get('id', body.get('id', 0)))
        if not notif_id:
            return {'error': 'Не указан ID уведомления'}
        cur.execute("""SELECT nhl.*, u.name as user_name
            FROM notification_history_log nhl LEFT JOIN users u ON u.id=nhl.user_id
            WHERE nhl.notification_id=%d ORDER BY nhl.created_at DESC""" % notif_id)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
        return rows

    if action == 'stats':
        cur.execute("SELECT COUNT(*) FROM telegram_subscribers WHERE active=true")
        tg_subs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM max_subscribers WHERE active=true")
        max_subs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM users WHERE email IS NOT NULL AND email != '' AND status='active'")
        email_users = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM members WHERE status='active' AND phone IS NOT NULL AND phone <> ''")
        sms_recipients = cur.fetchone()[0]
        cur.execute("SELECT channel, COUNT(*) as cnt FROM notification_history GROUP BY channel")
        channel_counts = {}
        for r in cur.fetchall():
            channel_counts[r[0]] = r[1]
        return {
            'telegram_subscribers': tg_subs,
            'max_subscribers': max_subs,
            'email_users': email_users,
            'sms_recipients': sms_recipients,
            'telegram_messages': channel_counts.get('telegram', 0),
            'max_messages': channel_counts.get('max', 0),
            'email_messages': channel_counts.get('email', 0),
            'sms_messages': channel_counts.get('sms', 0)
        }

    if action == 'test_telegram':
        chat_id = body.get('chat_id', '')
        cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
        row = cur.fetchone()
        if not row:
            return {'error': 'Канал не настроен'}
        ch_settings = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        bot_token = ch_settings.get('bot_token', '')
        if not bot_token:
            return {'error': 'Не указан токен бота'}
        if not chat_id:
            return {'error': 'Не указан chat_id'}
        try:
            url = 'https://api.telegram.org/bot%s/sendMessage' % bot_token
            data = json.dumps({'chat_id': int(chat_id), 'text': 'Тестовое уведомление из системы'}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            resp = urllib.request.urlopen(req, timeout=10)
            resp.read()
            return {'success': True}
        except Exception as e:
            return {'error': 'Ошибка отправки: %s' % str(e)}

    if action == 'test_email':
        to_email = body.get('to_email', '').strip()
        if not to_email:
            return {'error': 'Укажите email для теста'}
        cur.execute("SELECT settings FROM notification_channels WHERE channel='email'")
        row = cur.fetchone()
        if not row:
            return {'error': 'Канал не настроен'}
        ch_settings = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        smtp_host = ch_settings.get('smtp_host', '')
        smtp_port = int(ch_settings.get('smtp_port', 587))
        smtp_user = ch_settings.get('smtp_user', '')
        smtp_pass = ch_settings.get('smtp_pass', '')
        from_email = ch_settings.get('from_email', '')
        from_name = ch_settings.get('from_name', '')
        if not smtp_host or not smtp_user or not from_email:
            return {'error': 'SMTP не настроен'}
        try:
            import smtplib
            from email.mime.text import MIMEText
            msg = MIMEText('Тестовое уведомление из системы', 'plain', 'utf-8')
            msg['Subject'] = 'Тестовое уведомление'
            msg['From'] = '%s <%s>' % (from_name, from_email) if from_name else from_email
            msg['To'] = to_email
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.sendmail(from_email, [to_email], msg.as_string())
            return {'success': True}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'max_subscribers':
        cur.execute("""SELECT ms.id, ms.user_id, u.name, ms.chat_id, ms.username, ms.first_name, ms.subscribed_at, ms.active
            FROM max_subscribers ms LEFT JOIN users u ON u.id=ms.user_id
            WHERE ms.active=true ORDER BY ms.subscribed_at DESC""")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k, v in r.items():
                if isinstance(v, (datetime, date)):
                    r[k] = v.isoformat()
        return rows

    if action == 'send_max':
        title = body.get('title', '').strip()
        msg_body = body.get('body', '').strip()
        target = body.get('target', 'all')
        target_user_ids = body.get('target_user_ids', [])
        if not msg_body:
            return {'error': 'Введите текст сообщения'}
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'error': 'Токен MAX-бота не настроен'}
        base_text = title + '\n\n' + msg_body if title else msg_body
        if target == 'all':
            cur.execute("SELECT id, user_id, chat_id FROM max_subscribers WHERE active=true")
        elif target == 'selected' and target_user_ids:
            ids_str = ','.join(str(int(i)) for i in target_user_ids)
            cur.execute("SELECT id, user_id, chat_id FROM max_subscribers WHERE user_id IN (%s) AND active=true" % ids_str)
        else:
            return {'error': 'Неверный тип рассылки'}
        subs = cur.fetchall()
        cur.execute("""INSERT INTO notification_history (channel, title, body, target, target_user_ids, created_by, status)
            VALUES ('max', '%s', '%s', '%s', %s, %d, 'sending') RETURNING id""" % (
            title.replace("'", "''"), msg_body.replace("'", "''"), target.replace("'", "''"),
            "ARRAY[%s]::integer[]" % ','.join(str(int(i)) for i in target_user_ids) if target_user_ids else 'NULL',
            staff['user_id']))
        notif_id = cur.fetchone()[0]
        conn.commit()
        sent = 0
        failed = 0
        for sub_row in subs:
            sub_id, user_id, chat_id = sub_row
            try:
                org = get_org_for_user(cur, user_id)
                try:
                    text = base_text.format(org_name=org['name'], org_phone=org['phone'])
                except Exception:
                    text = base_text.replace('{org_name}', org['name']).replace('{org_phone}', org['phone'])
                url = 'https://botapi.max.ru/messages?access_token=%s&chat_id=%s' % (urllib.parse.quote(bot_token), chat_id)
                data = json.dumps({'text': text, 'format': 'html'}).encode('utf-8')
                req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
                resp = urllib.request.urlopen(req, timeout=10)
                resp.read()
                sent += 1
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status) VALUES (%d, %s, 'max', 'sent')" % (notif_id, user_id or 'NULL'))
            except Exception as e:
                failed += 1
                err = str(e).replace("'", "''")[:500]
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status, error_text) VALUES (%d, %s, 'max', 'failed', '%s')" % (notif_id, user_id or 'NULL', err))
        cur.execute("UPDATE notification_history SET status='sent', sent_count=%d, failed_count=%d, sent_at=NOW() WHERE id=%d" % (sent, failed, notif_id))
        conn.commit()
        return {'success': True, 'notification_id': notif_id, 'sent': sent, 'failed': failed}

    if action == 'test_max':
        chat_id = body.get('chat_id', '')
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'error': 'Токен MAX-бота не настроен'}
        if not chat_id:
            return {'error': 'Не указан chat_id'}
        try:
            url = 'https://botapi.max.ru/messages?access_token=%s&chat_id=%s' % (urllib.parse.quote(bot_token), int(chat_id))
            data = json.dumps({'text': 'Тестовое уведомление из системы'}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            resp = urllib.request.urlopen(req, timeout=10)
            resp.read()
            return {'success': True}
        except Exception as e:
            return {'error': 'Ошибка отправки: %s' % str(e)}

    if action == 'set_max_webhook':
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'error': 'Токен MAX-бота не найден'}
        api_base = os.environ.get('API_URL', 'https://functions.poehali.dev/f35e253c-613f-4ad6-8deb-2c20b4c5d450')
        webhook_url = body.get('webhook_url', '') or '%s?entity=max_bot' % api_base
        try:
            url = 'https://botapi.max.ru/subscriptions?access_token=%s' % urllib.parse.quote(bot_token)
            data = json.dumps({'url': webhook_url, 'update_types': ['bot_started', 'message_created']}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            return {'success': True, 'max_result': result, 'webhook_url': webhook_url}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'delete_max_webhook':
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'error': 'Токен MAX-бота не найден'}
        try:
            url = 'https://botapi.max.ru/subscriptions?access_token=%s' % urllib.parse.quote(bot_token)
            req = urllib.request.Request(url, method='DELETE')
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            return {'success': True, 'max_result': result}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'max_webhook_info':
        bot_token = os.environ.get('MAX_BOT_TOKEN', '')
        if not bot_token:
            return {'url': '', 'error': 'Токен MAX-бота не найден'}
        try:
            url = 'https://botapi.max.ru/subscriptions?access_token=%s' % urllib.parse.quote(bot_token)
            req = urllib.request.Request(url)
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            subs = result.get('subscriptions', [])
            if subs:
                s = subs[0]
                return {'url': s.get('url', ''), 'update_types': s.get('update_types', [])}
            return {'url': ''}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'get_telegram_settings':
        cur.execute("SELECT key, value FROM telegram_settings")
        rows = cur.fetchall()
        return {r[0]: r[1] for r in rows}

    if action == 'save_telegram_settings':
        settings = body.get('settings', {})
        allowed = {'enabled', 'reminder_days', 'overdue_notify', 'remind_time', 'savings_remind_time',
                   'savings_enabled', 'savings_reminder_days',
                   'tpl_payment_today', 'tpl_payment_tomorrow', 'tpl_payment_days', 'tpl_overdue',
                   'tpl_savings_today', 'tpl_savings_tomorrow', 'tpl_savings_days'}
        for k, v in settings.items():
            if k not in allowed:
                continue
            val = str(v).replace("'", "''")
            cur.execute("SELECT id FROM telegram_settings WHERE key='%s'" % k)
            if cur.fetchone():
                cur.execute("UPDATE telegram_settings SET value='%s', updated_at=NOW() WHERE key='%s'" % (val, k))
            else:
                cur.execute("INSERT INTO telegram_settings (key, value) VALUES ('%s', '%s')" % (k, val))
        conn.commit()
        return {'success': True}

    if action == 'get_max_settings':
        cur.execute("SELECT key, value FROM max_settings")
        rows = cur.fetchall()
        return {r[0]: r[1] for r in rows}

    if action == 'save_max_settings':
        settings = body.get('settings', {})
        allowed = {'enabled', 'reminder_days', 'overdue_notify', 'remind_time', 'savings_remind_time',
                   'savings_enabled', 'savings_reminder_days',
                   'tpl_payment_today', 'tpl_payment_tomorrow', 'tpl_payment_days', 'tpl_overdue',
                   'tpl_savings_today', 'tpl_savings_tomorrow', 'tpl_savings_days'}
        for k, v in settings.items():
            if k not in allowed:
                continue
            val = str(v).replace("'", "''")
            cur.execute("SELECT id FROM max_settings WHERE key='%s'" % k)
            if cur.fetchone():
                cur.execute("UPDATE max_settings SET value='%s', updated_at=NOW() WHERE key='%s'" % (val, k))
            else:
                cur.execute("INSERT INTO max_settings (key, value) VALUES ('%s', '%s')" % (k, val))
        conn.commit()
        return {'success': True}

    if action == 'sms_recipients':
        cur.execute("""SELECT m.id, m.member_no, m.last_name, m.first_name, m.middle_name, m.company_name, m.member_type, m.phone
            FROM members m
            WHERE m.status='active' AND m.phone IS NOT NULL AND m.phone <> ''
            ORDER BY m.last_name, m.first_name""")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    if action == 'send_sms':
        title = body.get('title', '').strip()
        msg_body = body.get('body', '').strip()
        target = body.get('target', 'all')
        target_member_ids = body.get('target_member_ids', [])
        member_texts_raw = body.get('member_texts') or {}
        member_texts = {}
        for k, v in member_texts_raw.items():
            try:
                member_texts[int(k)] = str(v)
            except Exception:
                pass
        if not msg_body and not member_texts:
            return {'error': 'Введите текст сообщения'}
        if not all(get_smsaero_credentials()):
            return {'error': 'SMSAero не настроен (нет SMSAERO_EMAIL / SMSAERO_API_KEY)'}

        base_text = (title + '. ' + msg_body) if title else msg_body

        if target == 'all':
            cur.execute("""SELECT id, phone FROM members
                WHERE status='active' AND phone IS NOT NULL AND phone <> ''""")
        elif target == 'selected' and target_member_ids:
            ids_str = ','.join(str(int(i)) for i in target_member_ids)
            cur.execute("""SELECT id, phone FROM members
                WHERE id IN (%s) AND status='active' AND phone IS NOT NULL AND phone <> ''""" % ids_str)
        else:
            return {'error': 'Неверный тип рассылки'}

        recipients = cur.fetchall()
        cur.execute("""INSERT INTO notification_history (channel, title, body, target, target_user_ids, created_by, status)
            VALUES ('sms', '%s', '%s', '%s', %s, %d, 'sending') RETURNING id""" % (
            title.replace("'", "''"), msg_body.replace("'", "''"), target.replace("'", "''"),
            "ARRAY[%s]::integer[]" % ','.join(str(int(i)) for i in target_member_ids) if target_member_ids else 'NULL',
            staff['user_id']))
        notif_id = cur.fetchone()[0]
        conn.commit()

        sent = 0
        failed = 0
        for member_id, phone in recipients:
            org = get_org_for_member(cur, member_id)
            tpl = member_texts.get(int(member_id), base_text)
            try:
                text = tpl.format(org_name=org['name'], org_phone=org['phone'])
            except Exception:
                text = tpl.replace('{org_name}', org['name']).replace('{org_phone}', org['phone'])
            text = text[:480]
            ok, err = send_smsaero(phone, text)
            if ok:
                sent += 1
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status) VALUES (%d, NULL, 'sms', 'sent')" % notif_id)
            else:
                failed += 1
                err_text = (err or '').replace("'", "''")[:500]
                cur.execute("INSERT INTO notification_history_log (notification_id, user_id, channel, status, error_text) VALUES (%d, NULL, 'sms', 'failed', '%s')" % (notif_id, err_text))

        cur.execute("UPDATE notification_history SET status='sent', sent_count=%d, failed_count=%d, sent_at=NOW() WHERE id=%d" % (sent, failed, notif_id))
        conn.commit()
        return {'success': True, 'notification_id': notif_id, 'sent': sent, 'failed': failed}

    if action == 'test_sms':
        phone = body.get('phone', '').strip()
        if not phone:
            return {'error': 'Укажите номер телефона'}
        ok, err = send_smsaero(phone, 'Тестовое уведомление КПК')
        if ok:
            return {'success': True}
        return {'error': err or 'Ошибка отправки SMS'}

    if action == 'get_sms_settings':
        cur.execute("SELECT key, value FROM sms_settings")
        return {r[0]: r[1] for r in cur.fetchall()}

    if action == 'save_sms_settings':
        settings = body.get('settings', {})
        allowed = {'enabled', 'reminder_days', 'overdue_notify', 'remind_time', 'savings_remind_time',
                   'savings_enabled', 'savings_reminder_days',
                   'tpl_payment_today', 'tpl_payment_tomorrow', 'tpl_payment_days', 'tpl_overdue',
                   'tpl_savings_today', 'tpl_savings_tomorrow', 'tpl_savings_days'}
        for k, v in settings.items():
            if k not in allowed:
                continue
            val = str(v).replace("'", "''")
            cur.execute("SELECT id FROM sms_settings WHERE key='%s'" % k)
            if cur.fetchone():
                cur.execute("UPDATE sms_settings SET value='%s', updated_at=NOW() WHERE key='%s'" % (val, k))
            else:
                cur.execute("INSERT INTO sms_settings (key, value) VALUES ('%s', '%s')" % (k, val))
        conn.commit()
        return {'success': True}

    if action == 'set_webhook':
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
        if not bot_token:
            cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
            row = cur.fetchone()
            if row:
                ch = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                bot_token = ch.get('bot_token', '')
        if not bot_token:
            return {'error': 'Токен бота не найден'}
        webhook_url = body.get('webhook_url', '') or '%s?entity=telegram_bot' % os.environ.get('API_URL', 'https://functions.poehali.dev/f35e253c-613f-4ad6-8deb-2c20b4c5d450')
        try:
            url = 'https://api.telegram.org/bot%s/setWebhook' % bot_token
            data = json.dumps({'url': webhook_url}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            return {'success': True, 'telegram_result': result, 'webhook_url': webhook_url}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'delete_webhook':
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
        if not bot_token:
            cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
            row = cur.fetchone()
            if row:
                ch = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                bot_token = ch.get('bot_token', '')
        if not bot_token:
            return {'error': 'Токен бота не найден'}
        try:
            url = 'https://api.telegram.org/bot%s/deleteWebhook' % bot_token
            req = urllib.request.Request(url, data=b'{}', headers={'Content-Type': 'application/json'})
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            return {'success': True, 'telegram_result': result}
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    if action == 'webhook_info':
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
        if not bot_token:
            cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
            row = cur.fetchone()
            if row:
                ch = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                bot_token = ch.get('bot_token', '')
        if not bot_token:
            return {'error': 'Токен бота не найден'}
        try:
            url = 'https://api.telegram.org/bot%s/getWebhookInfo' % bot_token
            req = urllib.request.Request(url)
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            return result.get('result', {})
        except Exception as e:
            return {'error': 'Ошибка: %s' % str(e)}

    return {'error': 'Неизвестное действие: %s' % action}

def handle_telegram_bot(method, body, cur, conn):
    """Webhook для Telegram-бота: приём подписок от пайщиков"""
    bot_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
    if not bot_token:
        cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
        row = cur.fetchone()
        if row:
            ch = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            bot_token = ch.get('bot_token', '')
    if not bot_token:
        return {'ok': True}

    msg = body.get('message') or body.get('edited_message') or {}
    chat = msg.get('chat', {})
    chat_id = chat.get('id')
    text = (msg.get('text') or '').strip()
    tg_username = chat.get('username', '')
    tg_first_name = chat.get('first_name', '')

    if not chat_id:
        return {'ok': True}

    def send_tg(txt):
        url = 'https://api.telegram.org/bot%s/sendMessage' % bot_token
        data = json.dumps({'chat_id': chat_id, 'text': txt, 'parse_mode': 'HTML'}).encode('utf-8')
        req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(req, timeout=10)
        except:
            pass

    if text.startswith('/start'):
        parts = text.split(maxsplit=1)
        if len(parts) > 1:
            link_code = parts[1].strip()
            cur.execute("SELECT user_id FROM telegram_link_codes WHERE code='%s' AND expires_at > NOW()" % esc(link_code))
            row = cur.fetchone()
            if not row:
                send_tg('Ссылка для привязки недействительна или истекла.\n\nПерейдите в личный кабинет и нажмите «Привязать Telegram» заново.')
                return {'ok': True}
            user_id = row[0]
            cur.execute("DELETE FROM telegram_link_codes WHERE code='%s'" % esc(link_code))
            cur.execute("SELECT id, active FROM telegram_subscribers WHERE user_id=%s AND chat_id=%s" % (user_id, chat_id))
            existing = cur.fetchone()
            if existing:
                cur.execute("UPDATE telegram_subscribers SET active=true, username='%s', first_name='%s', subscribed_at=NOW() WHERE id=%s" % (esc(tg_username), esc(tg_first_name), existing[0]))
            else:
                cur.execute("INSERT INTO telegram_subscribers (user_id, chat_id, username, first_name) VALUES (%s, %s, '%s', '%s')" % (user_id, chat_id, esc(tg_username), esc(tg_first_name)))
            conn.commit()
            cur.execute("SELECT u.name FROM users u WHERE u.id=%s" % user_id)
            urow = cur.fetchone()
            name = urow[0] if urow else ''
            welcome = 'Здравствуйте'
            if name:
                welcome = 'Здравствуйте, %s' % name
            send_tg('%s! Telegram успешно привязан.\n\nТеперь вы будете получать уведомления о платежах и новости кооператива.' % welcome)
        else:
            send_tg('Для привязки Telegram перейдите в личный кабинет на сайте и нажмите кнопку «Привязать Telegram».\n\nЕсли у вас нет доступа к личному кабинету — обратитесь в КПК.')
        return {'ok': True}

    if text in ('/stop', '/unsubscribe'):
        cur.execute("UPDATE telegram_subscribers SET active=false WHERE chat_id=%s AND active=true" % chat_id)
        conn.commit()
        send_tg('Вы отписались от уведомлений. Чтобы подписаться снова, перейдите в личный кабинет.')
        return {'ok': True}

    if text == '/status':
        cur.execute("SELECT ts.id, u.name FROM telegram_subscribers ts JOIN users u ON u.id=ts.user_id WHERE ts.chat_id=%s AND ts.active=true" % chat_id)
        row = cur.fetchone()
        if row:
            send_tg('Вы подписаны на уведомления.\nАккаунт: %s\n\nДля отписки отправьте /stop' % (row[1] or ''))
        else:
            send_tg('Вы не подписаны на уведомления.\n\nДля подписки перейдите в личный кабинет.')
        return {'ok': True}

    send_tg('Я бот для уведомлений КПК.\n\nКоманды:\n/status — проверить подписку\n/stop — отписаться от уведомлений')
    return {'ok': True}

def handle_max_bot(method, body, cur, conn):
    """Webhook для MAX-бота: приём подписок от пайщиков"""
    bot_token = os.environ.get('MAX_BOT_TOKEN', '')
    if not bot_token:
        return {'ok': True}

    update_type = body.get('update_type', '')

    if update_type == 'bot_started':
        chat_id = body.get('chat_id')
        user_data = body.get('user', {})
        max_user_id = user_data.get('user_id')
        username = user_data.get('username', '')
        first_name = user_data.get('first_name', '')
        payload = body.get('payload', '')

        if not chat_id:
            return {'ok': True}

        def send_max(txt):
            url = 'https://botapi.max.ru/messages?access_token=%s&chat_id=%s' % (urllib.parse.quote(bot_token), chat_id)
            data = json.dumps({'text': txt, 'format': 'html'}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            try:
                urllib.request.urlopen(req, timeout=10)
            except:
                pass

        if payload:
            link_code = payload.strip()
            cur.execute("SELECT user_id FROM max_link_codes WHERE code='%s' AND expires_at > NOW()" % esc(link_code))
            row = cur.fetchone()
            if not row:
                send_max('Ссылка для привязки недействительна или истекла.\n\nПерейдите в личный кабинет и нажмите «Привязать MAX» заново.')
                return {'ok': True}
            user_id = row[0]
            cur.execute("DELETE FROM max_link_codes WHERE code='%s'" % esc(link_code))
            cur.execute("SELECT id, active FROM max_subscribers WHERE user_id=%s AND chat_id=%s" % (user_id, chat_id))
            existing = cur.fetchone()
            if existing:
                cur.execute("UPDATE max_subscribers SET active=true, user_id_max=%s, username='%s', first_name='%s', subscribed_at=NOW() WHERE id=%s" % (max_user_id or 'NULL', esc(username), esc(first_name), existing[0]))
            else:
                cur.execute("INSERT INTO max_subscribers (user_id, chat_id, user_id_max, username, first_name) VALUES (%s, %s, %s, '%s', '%s')" % (user_id, chat_id, max_user_id or 'NULL', esc(username), esc(first_name)))
            conn.commit()
            cur.execute("SELECT u.name FROM users u WHERE u.id=%s" % user_id)
            urow = cur.fetchone()
            name = urow[0] if urow else ''
            welcome = 'Здравствуйте'
            if name:
                welcome = 'Здравствуйте, %s' % name
            send_max('%s! MAX успешно привязан.\n\nТеперь вы будете получать уведомления о платежах и новости кооператива.' % welcome)
        else:
            send_max('Для привязки MAX перейдите в личный кабинет на сайте и нажмите кнопку «Привязать MAX».\n\nЕсли у вас нет доступа к личному кабинету — обратитесь в КПК.')
        return {'ok': True}

    if update_type == 'message_created':
        msg = body.get('message', {})
        msg_body = msg.get('body', {})
        text = (msg_body.get('text') or '').strip()
        sender = msg.get('sender', {})
        recipient = msg.get('recipient', {})
        chat_id = recipient.get('chat_id')
        max_user_id = sender.get('user_id')
        username = sender.get('username', '')
        first_name = sender.get('first_name', '')

        if not chat_id:
            return {'ok': True}

        def send_max(txt):
            url = 'https://botapi.max.ru/messages?access_token=%s&chat_id=%s' % (urllib.parse.quote(bot_token), chat_id)
            data = json.dumps({'text': txt, 'format': 'html'}).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            try:
                urllib.request.urlopen(req, timeout=10)
            except:
                pass

        if text in ('/stop', '/unsubscribe'):
            cur.execute("UPDATE max_subscribers SET active=false WHERE chat_id=%s AND active=true" % chat_id)
            conn.commit()
            send_max('Вы отписались от уведомлений. Чтобы подписаться снова, перейдите в личный кабинет.')
            return {'ok': True}

        if text == '/status':
            cur.execute("SELECT ms.id, u.name FROM max_subscribers ms JOIN users u ON u.id=ms.user_id WHERE ms.chat_id=%s AND ms.active=true" % chat_id)
            row = cur.fetchone()
            if row:
                send_max('Вы подписаны на уведомления.\nАккаунт: %s\n\nДля отписки отправьте /stop' % (row[1] or ''))
            else:
                send_max('Вы не подписаны на уведомления.\n\nДля подписки перейдите в личный кабинет.')
            return {'ok': True}

        send_max('Я бот для уведомлений КПК.\n\nКоманды:\n/status — проверить подписку\n/stop — отписаться от уведомлений')
        return {'ok': True}

    return {'ok': True}

def kvell_passport_check(member_id, cur, conn, staff, ip=''):
    """Проверка паспорта через Kvell СМЭВ3 API (rfp-actual-full)"""
    api_key = os.environ.get('KVELL_API_KEY', '')
    secret_key = os.environ.get('KVELL_SECRET_KEY', '')
    if not api_key or not secret_key:
        return {'error': 'Не настроены ключи Kvell API (KVELL_API_KEY / KVELL_SECRET_KEY)'}

    cur.execute("SELECT passport_series, passport_number, passport_issue_date, passport_dept_code, last_name, first_name, middle_name, birth_date FROM members WHERE id=%s" % member_id)
    m = cur.fetchone()
    if not m:
        return {'error': 'Пайщик не найден'}
    passport_series, passport_number, issue_date, dept_code, last_name, first_name, middle_name, birth_date = m
    if not passport_series or not passport_number:
        return {'error': 'У пайщика не заполнены серия и номер паспорта'}
    if not last_name or not first_name or not birth_date:
        return {'error': 'У пайщика не заполнены ФИО или дата рождения'}

    req_body = {
        'seriya': passport_series,
        'number': passport_number,
        'last_name': last_name,
        'first_name': first_name,
    }
    if middle_name:
        req_body['middle_name'] = middle_name
    if birth_date:
        req_body['birth_date'] = birth_date.isoformat() if hasattr(birth_date, 'isoformat') else str(birth_date)
    if issue_date:
        req_body['issue_date'] = issue_date.isoformat() if hasattr(issue_date, 'isoformat') else str(issue_date)
    if dept_code:
        req_body['issuer_code'] = dept_code.replace('-', '')

    json_body = json.dumps(req_body, ensure_ascii=False, separators=(',', ':'))
    signature = hashlib.sha256(('%s%s%s' % (api_key, json_body, secret_key)).encode('utf-8')).hexdigest()

    data = json_body.encode('utf-8')
    req = urllib.request.Request(
        'https://api.baas.kvell.group/v1/smev3/gismu/rfp-actual-full',
        data=data,
        headers={'Content-Type': 'application/json', 'X-Api-Key': api_key, 'X-Signature': signature},
        method='POST'
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        resp_data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8') if e.fp else ''
        return {'error': 'Kvell API ошибка %s: %s' % (e.code, err_body[:500])}
    except Exception as e:
        return {'error': 'Ошибка соединения с Kvell: %s' % str(e)[:300]}

    request_id = resp_data.get('request_id') or resp_data.get('requestId') or resp_data.get('id', '')
    if not request_id:
        staff_name = esc(staff.get('name', ''))
        status = 'warning'
        comment = 'Запрос отправлен, но не получен request_id'
        result_data = json.dumps(resp_data, ensure_ascii=False).replace("'", "''")
        cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'passport', '%s', '%s', '%s', '%s') RETURNING id" % (
            member_id, status, result_data, esc(comment), staff_name))
        check_id = cur.fetchone()[0]
        conn.commit()
        return {'check_id': check_id, 'status': status, 'message': comment}

    import time
    final_result = None
    for attempt in range(10):
        time.sleep(3)
        sig_get = hashlib.sha256(('%s%s%s' % (api_key, request_id, secret_key)).encode('utf-8')).hexdigest()
        req_get = urllib.request.Request(
            'https://api.baas.kvell.group/v1/smev3/gismu/rfp-actual-full/%s' % request_id,
            headers={'X-Api-Key': api_key, 'X-Signature': sig_get},
            method='GET'
        )
        try:
            resp2 = urllib.request.urlopen(req_get, timeout=30)
            poll_data = json.loads(resp2.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code == 404 or e.code == 202:
                continue
            err_body = e.read().decode('utf-8') if e.fp else ''
            poll_data = {'error': 'HTTP %s: %s' % (e.code, err_body[:300])}
            break
        except Exception:
            continue

        state = poll_data.get('state', '')
        if state == 'finished' or 'result' in poll_data:
            final_result = poll_data
            break
        if state in ('error', 'failed'):
            final_result = poll_data
            break

    if not final_result:
        staff_name = esc(staff.get('name', ''))
        result_data = json.dumps({'request_id': request_id, 'note': 'Превышено время ожидания ответа'}, ensure_ascii=False).replace("'", "''")
        cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'passport', 'pending', '%s', '%s', '%s') RETURNING id" % (
            member_id, result_data, esc('Ожидание ответа от СМЭВ3 (request_id: %s)' % request_id), staff_name))
        check_id = cur.fetchone()[0]
        cur.execute("SELECT last_name, first_name FROM members WHERE id=%s" % member_id)
        mr = cur.fetchone()
        label = ('%s %s' % (mr[0] or '', mr[1] or '')).strip() if mr else ''
        audit_log(cur, staff, 'create_check', 'member', member_id, esc(label), 'Проверка паспорта: ожидание ответа СМЭВ3', ip)
        conn.commit()
        return {'check_id': check_id, 'request_id': request_id, 'status': 'pending', 'message': 'Запрос отправлен, ожидается ответ от СМЭВ3'}

    result_obj = final_result.get('result', final_result)
    smev_status = ''
    if isinstance(result_obj, dict):
        smev_status = result_obj.get('status', '')
    elif isinstance(result_obj, str):
        smev_status = result_obj

    if smev_status in ('valid', 'VALID', 'действителен'):
        check_status = 'ok'
        comment = 'Паспорт действителен'
    elif smev_status in ('invalid', 'INVALID', 'недействителен'):
        check_status = 'fail'
        reason = ''
        if isinstance(result_obj, dict):
            reason = result_obj.get('reason', '') or result_obj.get('message', '')
        comment = 'Паспорт недействителен' + (': %s' % reason if reason else '')
    elif smev_status in ('not_found', 'NOT_FOUND'):
        check_status = 'warning'
        comment = 'Паспорт не найден в базе СМЭВ3'
    elif final_result.get('state') in ('error', 'failed'):
        check_status = 'warning'
        error_msg = final_result.get('error', '') or final_result.get('message', '')
        comment = 'Ошибка проверки: %s' % (error_msg if error_msg else 'неизвестная ошибка')
    else:
        check_status = 'warning'
        comment = 'Получен ответ, статус: %s' % (smev_status or 'не определён')

    staff_name = esc(staff.get('name', ''))
    result_data = json.dumps(final_result, ensure_ascii=False, default=str).replace("'", "''")
    cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'passport', '%s', '%s', '%s', '%s') RETURNING id" % (
        member_id, check_status, result_data, esc(comment), staff_name))
    check_id = cur.fetchone()[0]

    cur.execute("SELECT last_name, first_name FROM members WHERE id=%s" % member_id)
    mr = cur.fetchone()
    label = ('%s %s' % (mr[0] or '', mr[1] or '')).strip() if mr else ''
    audit_log(cur, staff, 'create_check', 'member', member_id, esc(label), 'Проверка паспорта: %s' % comment, ip)
    conn.commit()

    return {'check_id': check_id, 'status': check_status, 'comment': comment, 'result': final_result}

def kvell_passport_poll(request_id, member_id, check_id, cur, conn, staff, ip=''):
    """Повторный опрос результата проверки паспорта по request_id"""
    api_key = os.environ.get('KVELL_API_KEY', '')
    secret_key = os.environ.get('KVELL_SECRET_KEY', '')
    if not api_key or not secret_key:
        return {'error': 'Не настроены ключи Kvell API'}

    sig = hashlib.sha256(('%s%s%s' % (api_key, request_id, secret_key)).encode('utf-8')).hexdigest()
    req_get = urllib.request.Request(
        'https://api.baas.kvell.group/v1/smev3/gismu/rfp-actual-full/%s' % request_id,
        headers={'X-Api-Key': api_key, 'X-Signature': sig},
        method='GET'
    )
    try:
        resp = urllib.request.urlopen(req_get, timeout=30)
        poll_data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8') if e.fp else ''
        return {'error': 'Kvell API ошибка %s: %s' % (e.code, err_body[:300])}
    except Exception as e:
        return {'error': 'Ошибка соединения: %s' % str(e)[:300]}

    state = poll_data.get('state', '')
    if state not in ('finished', 'error', 'failed') and 'result' not in poll_data:
        return {'status': 'pending', 'message': 'Ответ ещё не готов'}

    result_obj = poll_data.get('result', poll_data)
    smev_status = ''
    if isinstance(result_obj, dict):
        smev_status = result_obj.get('status', '')

    if smev_status in ('valid', 'VALID', 'действителен'):
        check_status = 'ok'
        comment = 'Паспорт действителен'
    elif smev_status in ('invalid', 'INVALID', 'недействителен'):
        check_status = 'fail'
        reason = result_obj.get('reason', '') if isinstance(result_obj, dict) else ''
        comment = 'Паспорт недействителен' + (': %s' % reason if reason else '')
    elif smev_status in ('not_found', 'NOT_FOUND'):
        check_status = 'warning'
        comment = 'Паспорт не найден в базе СМЭВ3'
    else:
        check_status = 'warning'
        comment = 'Статус: %s' % (smev_status or state or 'не определён')

    result_data = json.dumps(poll_data, ensure_ascii=False, default=str).replace("'", "''")
    cur.execute("UPDATE member_checks SET status='%s', result='%s', comment='%s', checked_by_name='%s', updated_at=NOW() WHERE id=%s AND member_id=%s" % (
        check_status, result_data, esc(comment), esc(staff.get('name', '')), check_id, member_id))
    conn.commit()

    return {'check_id': check_id, 'status': check_status, 'comment': comment, 'result': poll_data}

def fssp_check(member_id, cur, conn, staff, ip=''):
    """Проверка исполнительных производств через API ФССП"""
    token = os.environ.get('FSSP_API_TOKEN', '')
    if not token:
        return {'error': 'Не настроен токен ФССП API (FSSP_API_TOKEN)'}

    cur.execute("SELECT last_name, first_name, middle_name, birth_date, member_type FROM members WHERE id=%s" % member_id)
    m = cur.fetchone()
    if not m:
        return {'error': 'Пайщик не найден'}
    last_name, first_name, middle_name, birth_date, member_type = m
    if member_type != 'FL':
        return {'error': 'Проверка ФССП доступна только для физических лиц'}
    if not last_name or not first_name:
        return {'error': 'У пайщика не заполнены фамилия и имя'}

    search_params = {
        'token': token,
        'lastname': last_name,
        'firstname': first_name,
    }
    if middle_name:
        search_params['secondname'] = middle_name
    if birth_date:
        bd = birth_date.isoformat() if hasattr(birth_date, 'isoformat') else str(birth_date)
        parts = bd.split('-')
        if len(parts) == 3:
            search_params['birthdate'] = '%s.%s.%s' % (parts[2], parts[1], parts[0])

    qs = urllib.parse.urlencode(search_params)
    req = urllib.request.Request(
        'https://api-ip.fssp.gov.ru/api/v1.0/search/physical?%s' % qs,
        method='GET'
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        resp_data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8') if e.fp else ''
        return {'error': 'ФССП API ошибка %s: %s' % (e.code, err_body[:500])}
    except Exception as e:
        return {'error': 'Ошибка соединения с ФССП: %s' % str(e)[:300]}

    if resp_data.get('code') != 0 and resp_data.get('status') != 'success':
        return {'error': 'ФССП: %s' % (resp_data.get('exception', resp_data.get('message', 'Неизвестная ошибка')))}

    task_id = resp_data.get('response', {}).get('task', '')
    if not task_id:
        staff_name = esc(staff.get('name', ''))
        result_data = json.dumps(resp_data, ensure_ascii=False, default=str).replace("'", "''")
        cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'fssp', 'warning', '%s', '%s', '%s') RETURNING id" % (
            member_id, result_data, esc('Не получен task_id от ФССП'), staff_name))
        check_id = cur.fetchone()[0]
        conn.commit()
        return {'check_id': check_id, 'status': 'warning', 'message': 'Запрос отправлен, но не получен task_id'}

    import time
    final_result = None
    for attempt in range(12):
        time.sleep(3)
        status_qs = urllib.parse.urlencode({'token': token, 'task': task_id})
        try:
            req_st = urllib.request.Request('https://api-ip.fssp.gov.ru/api/v1.0/status?%s' % status_qs, method='GET')
            resp_st = urllib.request.urlopen(req_st, timeout=30)
            status_data = json.loads(resp_st.read().decode('utf-8'))
        except Exception:
            continue

        progress = status_data.get('response', {}).get('status', -1)
        if progress == 0:
            try:
                result_qs = urllib.parse.urlencode({'token': token, 'task': task_id})
                req_res = urllib.request.Request('https://api-ip.fssp.gov.ru/api/v1.0/result?%s' % result_qs, method='GET')
                resp_res = urllib.request.urlopen(req_res, timeout=30)
                final_result = json.loads(resp_res.read().decode('utf-8'))
            except Exception as e:
                final_result = {'error': str(e)[:300]}
            break
        if progress == 3:
            final_result = status_data
            break

    if not final_result:
        staff_name = esc(staff.get('name', ''))
        result_data = json.dumps({'task': task_id, 'note': 'Превышено время ожидания ответа'}, ensure_ascii=False).replace("'", "''")
        cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'fssp', 'pending', '%s', '%s', '%s') RETURNING id" % (
            member_id, result_data, esc('Ожидание ответа от ФССП (task: %s)' % task_id), staff_name))
        check_id = cur.fetchone()[0]
        audit_log(cur, staff, 'create_check', 'member', member_id, esc('%s %s' % (last_name, first_name)), 'Проверка ФССП: ожидание ответа', ip)
        conn.commit()
        return {'check_id': check_id, 'task': task_id, 'status': 'pending', 'message': 'Запрос отправлен, ожидается ответ ФССП'}

    result_resp = final_result.get('response', {})
    result_list = result_resp.get('result', [])

    total_ip = 0
    total_debt = 0.0
    active_ip = 0
    ip_details = []

    if isinstance(result_list, list):
        for group in result_list:
            items = group.get('result', []) if isinstance(group, dict) else []
            if isinstance(items, list):
                for item in items:
                    total_ip += 1
                    debt = 0
                    try:
                        debt = float(item.get('ip_end', {}).get('debt_rest', 0) or 0) if isinstance(item.get('ip_end'), dict) else 0
                    except (ValueError, TypeError):
                        pass
                    total_debt += debt
                    exe_production = item.get('exe_production', '')
                    if not item.get('ip_end') or debt > 0:
                        active_ip += 1
                    ip_details.append({
                        'subject': item.get('name', ''),
                        'exe_production': exe_production,
                        'details': item.get('details', ''),
                        'debt_rest': debt,
                    })

    if total_ip == 0:
        check_status = 'ok'
        comment = 'Исполнительные производства не найдены'
    elif active_ip == 0:
        check_status = 'ok'
        comment = 'Найдено %d ИП, все завершены' % total_ip
    elif total_debt > 0:
        check_status = 'fail'
        comment = 'Найдено %d ИП, активных: %d, остаток долга: %.2f руб.' % (total_ip, active_ip, total_debt)
    else:
        check_status = 'warning'
        comment = 'Найдено %d ИП, активных: %d' % (total_ip, active_ip)

    save_result = {
        'task': task_id,
        'total_ip': total_ip,
        'active_ip': active_ip,
        'total_debt': total_debt,
        'details': ip_details[:20],
    }

    staff_name = esc(staff.get('name', ''))
    result_data = json.dumps(save_result, ensure_ascii=False, default=str).replace("'", "''")
    cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'fssp', '%s', '%s', '%s', '%s') RETURNING id" % (
        member_id, check_status, result_data, esc(comment), staff_name))
    check_id = cur.fetchone()[0]
    audit_log(cur, staff, 'create_check', 'member', member_id, esc('%s %s' % (last_name, first_name)), 'Проверка ФССП: %s' % comment, ip)
    conn.commit()

    return {'check_id': check_id, 'status': check_status, 'comment': comment, 'result': save_result}

def fssp_poll(task_id, member_id, check_id, cur, conn, staff, ip=''):
    """Повторный опрос результата проверки ФССП по task_id"""
    token = os.environ.get('FSSP_API_TOKEN', '')
    if not token:
        return {'error': 'Не настроен токен ФССП API'}

    status_qs = urllib.parse.urlencode({'token': token, 'task': task_id})
    try:
        req_st = urllib.request.Request('https://api-ip.fssp.gov.ru/api/v1.0/status?%s' % status_qs, method='GET')
        resp_st = urllib.request.urlopen(req_st, timeout=30)
        status_data = json.loads(resp_st.read().decode('utf-8'))
    except Exception as e:
        return {'error': 'Ошибка соединения: %s' % str(e)[:300]}

    progress = status_data.get('response', {}).get('status', -1)
    if progress != 0:
        if progress == 3:
            return {'status': 'warning', 'message': 'Ошибка обработки запроса на стороне ФССП'}
        return {'status': 'pending', 'message': 'Ответ ещё не готов (статус: %s)' % progress}

    result_qs = urllib.parse.urlencode({'token': token, 'task': task_id})
    try:
        req_res = urllib.request.Request('https://api-ip.fssp.gov.ru/api/v1.0/result?%s' % result_qs, method='GET')
        resp_res = urllib.request.urlopen(req_res, timeout=30)
        final_result = json.loads(resp_res.read().decode('utf-8'))
    except Exception as e:
        return {'error': 'Ошибка получения результата: %s' % str(e)[:300]}

    result_resp = final_result.get('response', {})
    result_list = result_resp.get('result', [])

    total_ip = 0
    total_debt = 0.0
    active_ip = 0
    ip_details = []

    if isinstance(result_list, list):
        for group in result_list:
            items = group.get('result', []) if isinstance(group, dict) else []
            if isinstance(items, list):
                for item in items:
                    total_ip += 1
                    debt = 0
                    try:
                        debt = float(item.get('ip_end', {}).get('debt_rest', 0) or 0) if isinstance(item.get('ip_end'), dict) else 0
                    except (ValueError, TypeError):
                        pass
                    total_debt += debt
                    if not item.get('ip_end') or debt > 0:
                        active_ip += 1
                    ip_details.append({
                        'subject': item.get('name', ''),
                        'exe_production': item.get('exe_production', ''),
                        'details': item.get('details', ''),
                        'debt_rest': debt,
                    })

    if total_ip == 0:
        check_status = 'ok'
        comment = 'Исполнительные производства не найдены'
    elif active_ip == 0:
        check_status = 'ok'
        comment = 'Найдено %d ИП, все завершены' % total_ip
    elif total_debt > 0:
        check_status = 'fail'
        comment = 'Найдено %d ИП, активных: %d, остаток долга: %.2f руб.' % (total_ip, active_ip, total_debt)
    else:
        check_status = 'warning'
        comment = 'Найдено %d ИП, активных: %d' % (total_ip, active_ip)

    save_result = {
        'task': task_id,
        'total_ip': total_ip,
        'active_ip': active_ip,
        'total_debt': total_debt,
        'details': ip_details[:20],
    }

    result_data = json.dumps(save_result, ensure_ascii=False, default=str).replace("'", "''")
    cur.execute("UPDATE member_checks SET status='%s', result='%s', comment='%s', checked_by_name='%s', updated_at=NOW() WHERE id=%s AND member_id=%s" % (
        check_status, result_data, esc(comment), esc(staff.get('name', '')), check_id, member_id))
    conn.commit()

    return {'check_id': check_id, 'status': check_status, 'comment': comment, 'result': save_result}

def handle_member_checks(method, params, body, cur, conn, staff, ip=''):
    """Управление проверками пайщиков (паспорт, ФССП и др.)"""
    member_id = params.get('member_id') or body.get('member_id')
    if not member_id:
        return {'error': 'Не указан member_id'}
    member_id = int(member_id)

    if method == 'GET':
        return query_rows(cur, "SELECT * FROM member_checks WHERE member_id = %s ORDER BY created_at DESC" % member_id)

    if method == 'POST':
        action = body.get('action', '')
        if action == 'passport_auto':
            return kvell_passport_check(member_id, cur, conn, staff, ip)
        if action == 'passport_poll':
            req_id = body.get('request_id', '')
            chk_id = body.get('check_id')
            if not req_id or not chk_id:
                return {'error': 'Не указан request_id или check_id'}
            return kvell_passport_poll(req_id, member_id, int(chk_id), cur, conn, staff, ip)

        check_type = body.get('check_type', '')
        if not check_type:
            return {'error': 'Не указан тип проверки'}
        status = body.get('status', 'pending')
        if status not in ('pending', 'ok', 'warning', 'fail'):
            return {'_status': 400, 'error': 'Недопустимый статус'}
        result_data = json.dumps(body.get('result', {}))
        comment = esc(body.get('comment', ''))
        staff_name = esc(staff.get('name', ''))
        cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, '%s', '%s', '%s', '%s', '%s') RETURNING id" % (
            member_id, esc(check_type), status, result_data.replace("'", "''"), comment, staff_name))
        check_id = cur.fetchone()[0]
        cur.execute("SELECT last_name, first_name, company_name FROM members WHERE id=%s" % member_id)
        mr = cur.fetchone()
        label = ('%s %s' % (mr[0] or '', mr[1] or '')).strip() if mr and mr[0] else (mr[2] if mr else '')
        audit_log(cur, staff, 'create_check', 'member', member_id, esc(label), 'Проверка: %s, статус: %s' % (check_type, status), ip)
        conn.commit()
        return {'id': check_id}

    if method == 'PUT':
        check_id = body.get('id')
        if not check_id:
            return {'error': 'Не указан id проверки'}
        updates = []
        if 'status' in body:
            if body['status'] not in ('pending', 'ok', 'warning', 'fail'):
                return {'_status': 400, 'error': 'Недопустимый статус'}
            updates.append("status='%s'" % body['status'])
        if 'comment' in body:
            updates.append("comment='%s'" % esc(body['comment']))
        if 'result' in body:
            updates.append("result='%s'" % json.dumps(body['result']).replace("'", "''"))
        if updates:
            updates.append("checked_by_name='%s'" % esc(staff.get('name', '')))
            updates.append("updated_at=NOW()")
            cur.execute("UPDATE member_checks SET %s WHERE id=%s AND member_id=%s" % (', '.join(updates), check_id, member_id))
            conn.commit()
        return {'success': True}

    if method == 'DELETE':
        check_id = params.get('check_id') or body.get('check_id')
        if not check_id:
            return {'error': 'Не указан check_id'}
        cur.execute("SELECT check_type FROM member_checks WHERE id=%s AND member_id=%s" % (check_id, member_id))
        row = cur.fetchone()
        if not row:
            return {'error': 'Проверка не найдена'}
        cur.execute("DELETE FROM member_checks WHERE id=%s" % check_id)
        audit_log(cur, staff, 'delete_check', 'member', member_id, '', 'Удалена проверка: %s' % row[0], ip)
        conn.commit()
        return {'success': True}

    return {'error': 'Метод не поддерживается'}

def handle_podft(method, params, body, cur, conn, staff, ip=''):
    """ПОД/ФТ — проверка пайщиков по спискам РФМ (террористы, МВК, ООН)"""
    action = params.get('action') or body.get('action', '')

    if method == 'GET' and action == 'history':
        return query_rows(cur, "SELECT id, check_date, total_members, checked_count, found_count, status, started_by, completed_at, created_at FROM rfm_checks ORDER BY created_at DESC LIMIT 50")

    if method == 'GET' and action == 'detail':
        check_id = params.get('id')
        if not check_id:
            return {'error': 'Не указан id'}
        row = query_one(cur, "SELECT * FROM rfm_checks WHERE id=%s" % check_id)
        if not row:
            return None
        if row.get('results') and isinstance(row['results'], str):
            row['results'] = json.loads(row['results'])
        return row

    if method == 'GET' and action == 'last':
        row = query_one(cur, "SELECT * FROM rfm_checks WHERE status='completed' ORDER BY created_at DESC LIMIT 1")
        if row and row.get('results') and isinstance(row['results'], str):
            row['results'] = json.loads(row['results'])
        return row or {'status': 'none'}

    if method == 'POST' and action == 'run':
        rfm_key = os.environ.get('RFM_API_KEY', '')
        if not rfm_key:
            return {'error': 'Не настроен ключ RFM_API_KEY'}

        cur.execute("SELECT id FROM rfm_checks WHERE status='running' LIMIT 1")
        if cur.fetchone():
            return {'error': 'Проверка уже запущена, дождитесь завершения'}

        cur.execute("SELECT id, last_name, first_name, middle_name, birth_date, inn, member_type, company_name, member_no FROM members WHERE status='active' ORDER BY id")
        members = cur.fetchall()
        cols = [d[0] for d in cur.description]
        members_list = [{cols[i]: serialize(m[i]) for i in range(len(cols))} for m in members]

        if not members_list:
            return {'error': 'Нет активных пайщиков для проверки'}

        cur.execute("INSERT INTO rfm_checks (total_members, checked_count, found_count, status, started_by) VALUES (%s, 0, 0, 'running', '%s') RETURNING id" % (
            len(members_list), esc(staff.get('name', ''))))
        check_id = cur.fetchone()[0]
        conn.commit()

        batch_size = 50
        all_found = []
        checked = 0

        for i in range(0, len(members_list), batch_size):
            batch = members_list[i:i+batch_size]
            clients = []
            for m in batch:
                client = {}
                if m.get('member_type') == 'FL':
                    parts = []
                    if m.get('last_name'):
                        parts.append(m['last_name'])
                    if m.get('first_name'):
                        parts.append(m['first_name'])
                    if m.get('middle_name'):
                        parts.append(m['middle_name'])
                    if parts:
                        client['full_name'] = ' '.join(parts)
                    if m.get('birth_date'):
                        client['birth_date'] = m['birth_date']
                else:
                    if m.get('company_name'):
                        client['full_name'] = m['company_name']
                if m.get('inn'):
                    client['inn'] = m['inn']
                if client:
                    client['_member_id'] = m['id']
                    client['_member_no'] = m.get('member_no', '')
                    client['_member_name'] = client.get('full_name', m.get('company_name', ''))
                    clients.append(client)

            if not clients:
                checked += len(batch)
                continue

            req_clients = []
            for c in clients:
                rc = {}
                if c.get('full_name'):
                    rc['full_name'] = c['full_name']
                if c.get('birth_date'):
                    rc['birth_date'] = c['birth_date']
                if c.get('inn'):
                    rc['inn'] = c['inn']
                req_clients.append(rc)

            req_body = json.dumps({'clients': req_clients}, ensure_ascii=False)
            req = urllib.request.Request(
                'https://rfm.loanapp.ru/check-batch',
                data=req_body.encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-API-Key': rfm_key},
                method='POST'
            )
            try:
                resp = urllib.request.urlopen(req, timeout=60)
                resp_data = json.loads(resp.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                err_body = e.read().decode('utf-8') if e.fp else ''
                checked += len(batch)
                cur.execute("UPDATE rfm_checks SET checked_count=%s WHERE id=%s" % (checked, check_id))
                conn.commit()
                continue
            except Exception:
                checked += len(batch)
                cur.execute("UPDATE rfm_checks SET checked_count=%s WHERE id=%s" % (checked, check_id))
                conn.commit()
                continue

            results = resp_data.get('results', [])
            for idx, res in enumerate(results):
                checked += 1
                if not res.get('found', False):
                    continue
                client_info = clients[idx] if idx < len(clients) else {}
                found_entry = {
                    'member_id': client_info.get('_member_id'),
                    'member_no': client_info.get('_member_no', ''),
                    'member_name': client_info.get('_member_name', ''),
                    'matches': res.get('matches', []),
                    'lists': res.get('lists', []),
                }
                all_found.append(found_entry)

                mid = client_info.get('_member_id')
                if mid:
                    match_lists = ', '.join(res.get('lists', []))
                    match_count = len(res.get('matches', []))
                    comment_text = 'Найден в перечнях: %s (%d совпадений)' % (match_lists, match_count)
                    result_json = json.dumps(res, ensure_ascii=False, default=str).replace("'", "''")
                    cur.execute("INSERT INTO member_checks (member_id, check_type, status, result, comment, checked_by_name) VALUES (%s, 'terrorist', 'fail', '%s', '%s', '%s')" % (
                        mid, result_json, esc(comment_text), esc(staff.get('name', ''))))

            if checked > (i + batch_size - 10):
                cur.execute("UPDATE rfm_checks SET checked_count=%s, found_count=%s WHERE id=%s" % (checked, len(all_found), check_id))
                conn.commit()

        results_json = json.dumps(all_found, ensure_ascii=False, default=str).replace("'", "''")
        cur.execute("UPDATE rfm_checks SET checked_count=%s, found_count=%s, status='completed', results='%s', completed_at=NOW() WHERE id=%s" % (
            checked, len(all_found), results_json, check_id))
        audit_log(cur, staff, 'podft_check', 'system', 0, '', 'ПОД/ФТ проверка: %d пайщиков, найдено совпадений: %d' % (checked, len(all_found)), ip)
        conn.commit()

        return {
            'check_id': check_id,
            'total_members': len(members_list),
            'checked': checked,
            'found': len(all_found),
            'found_details': all_found,
            'status': 'completed'
        }

    return {'error': 'Неизвестное действие'}

def handle_member_orgs(method, params, body, cur, conn, staff=None, ip=''):
    """CRUD для привязки пайщиков к организациям (членство)"""
    member_id = params.get('member_id') or body.get('member_id')
    if not member_id:
        return {'error': 'member_id обязателен'}

    if method == 'GET':
        return query_rows(cur, """
            SELECT mo.id, mo.member_id, mo.org_id, o.name as org_name, o.short_name as org_short_name,
                   mo.joined_at::text as joined_at, mo.excluded_at::text as excluded_at
            FROM member_organizations mo
            JOIN organizations o ON o.id = mo.org_id
            WHERE mo.member_id = %s
            ORDER BY mo.joined_at DESC
        """ % member_id)

    elif method == 'POST':
        org_id = body.get('org_id')
        joined_at = body.get('joined_at')
        excluded_at = body.get('excluded_at')
        if not org_id:
            return {'error': 'org_id обязателен'}
        if not joined_at:
            return {'error': 'Дата вступления обязательна'}
        excl_sql = "'%s'" % esc(excluded_at) if excluded_at else 'NULL'
        cur.execute("""
            INSERT INTO member_organizations (member_id, org_id, joined_at, excluded_at)
            VALUES (%s, %s, '%s', %s) RETURNING id
        """ % (member_id, org_id, esc(joined_at), excl_sql))
        row_id = cur.fetchone()[0]
        cur.execute("SELECT COALESCE(o.short_name, o.name) FROM organizations o WHERE o.id=%s" % org_id)
        org_label = cur.fetchone()[0] if cur.rowcount else ''
        audit_log(cur, staff, 'create', 'member_org', row_id, 'Пайщик %s → %s' % (member_id, org_label), '', ip)
        conn.commit()
        return {'id': row_id}

    elif method == 'PUT':
        row_id = body.get('id')
        if not row_id:
            return {'error': 'id обязателен'}
        updates = []
        if 'org_id' in body:
            updates.append("org_id=%s" % body['org_id'])
        if 'joined_at' in body and body['joined_at']:
            updates.append("joined_at='%s'" % esc(body['joined_at']))
        if 'excluded_at' in body:
            if body['excluded_at']:
                updates.append("excluded_at='%s'" % esc(body['excluded_at']))
            else:
                updates.append("excluded_at=NULL")
        if updates:
            updates.append("updated_at=NOW()")
            cur.execute("UPDATE member_organizations SET %s WHERE id=%s AND member_id=%s" % (', '.join(updates), row_id, member_id))
            audit_log(cur, staff, 'update', 'member_org', row_id, '', '', ip)
            conn.commit()
        return {'success': True}

    elif method == 'DELETE':
        row_id = params.get('id') or body.get('id')
        if not row_id:
            return {'error': 'id обязателен'}
        cur.execute("UPDATE member_organizations SET excluded_at=CURRENT_DATE, updated_at=NOW() WHERE id=%s AND member_id=%s AND excluded_at IS NULL" % (row_id, member_id))
        audit_log(cur, staff, 'exclude', 'member_org', row_id, '', '', ip)
        conn.commit()
        return {'success': True}

def save_nbki_collateral_flags(cur, row_id, body):
    for key in ('nbki_acquired','nbki_inhabited','nbki_insured','nbki_insurance_franchise','nbki_guarantee_no_payments','nbki_guarantee_no_debt'):
        if key in body:
            raw = body[key]
            if raw not in (None, '', 'true', 'false', True, False):
                raise ValueError('Некорректный признак обеспечения')
            value = None if raw in (None,'') else raw in ('true',True)
            cur.execute('UPDATE loan_collateral SET '+key+'=%s WHERE id=%s', (value,row_id))
    for key in ('nbki_insurance_start','nbki_insurance_end'):
        if key in body:
            value = date.fromisoformat(body[key]) if body[key] else None
            cur.execute('UPDATE loan_collateral SET '+key+'=%s WHERE id=%s',(value,row_id))
    if 'nbki_guarantor_accounting' in body:
        from nbki_lifecycle import validate_guarantor_accounting
        from psycopg2.extras import Json
        value = body['nbki_guarantor_accounting']
        if value is not None:
            validate_guarantor_accounting(value)
        cur.execute('UPDATE loan_collateral SET nbki_guarantor_accounting=%s WHERE id=%s', (Json(value) if value else None,row_id))
    if 'nbki_guarantor_member_id' in body:
        value = body['nbki_guarantor_member_id']
        cur.execute('UPDATE loan_collateral SET nbki_guarantor_member_id=%s WHERE id=%s',
                    (int(value) if value else None,row_id))
    if 'nbki_guarantee_contract_no' in body:
        cur.execute('UPDATE loan_collateral SET nbki_guarantee_contract_no=%s WHERE id=%s',
                    (body['nbki_guarantee_contract_no'] or None,row_id))


def handle_loan_collateral(method, params, body, cur, conn, staff=None, ip=''):
    """CRUD для обеспечения по договору займа (залоги/поручительства)"""
    if method == 'POST' and body.get('action') == 'resolve_fias_okato':
        if not staff or staff.get('role') not in ('admin', 'manager'):
            return {'error': 'Определение ОКАТО доступно администратору или менеджеру', '_status': 403}
        address = str(body.get('address') or '').strip()
        if not address or len(address) > 500:
            return {'error': 'Укажите адрес длиной не более 500 символов'}
        encryption_key = os.environ.get('APP_ENCRYPTION_KEY', '')
        if not encryption_key:
            return {'error': 'На сервере не настроено шифрование секретов', '_status': 503}
        cur.execute("SELECT pgp_sym_decrypt(encrypted_value,%s) FROM integration_secrets WHERE key='FIAS_MASTER_TOKEN'", (encryption_key,))
        token_row = cur.fetchone()
        token = token_row[0] if token_row else None
        if not token:
            return {'error': 'Не настроен токен ФИАС. Добавьте его в Администрирование → Интеграции'}
        try:
            return {'results': fias_resolve_okato(address, token)}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {'error': 'ФИАС отклонил токен. Проверьте его в Администрирование → Интеграции', '_status': 502}
            return {'error': 'Сервис ФИАС временно недоступен', '_status': 502}
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            return {'error': 'Не удалось получить адресные сведения из ФИАС', '_status': 502}
    loan_id = params.get('loan_id') or (body.get('loan_id') if body else None)
    if not loan_id:
        return {'error': 'loan_id обязателен'}

    before_nbki = None
    # Saving reporting metadata is not a legal change of collateral.
    # Only an explicitly confirmed change captures before/after evidence.
    if method in ('POST','PUT') and body.get('record_bki_change') is True:
        from nbki_lifecycle import capture, MSK
        cur.execute('SELECT org_id,bki_enabled FROM loans WHERE id=%s FOR UPDATE', (int(loan_id),))
        nbki_loan = cur.fetchone()
        if nbki_loan and nbki_loan[1]:
            before_nbki = capture(cur,int(loan_id),datetime.now(MSK))

    def queue_collateral_change():
        if before_nbki is None:
            return
        cur.execute("SELECT 1 FROM nbki_lifecycle_operations WHERE loan_id=%s AND kind='close'",(int(loan_id),))
        if cur.fetchone():
            return  # Metadata correction for an existing closure uses its revision action.
        from nbki_lifecycle import record_operation, MSK
        record_operation(cur,nbki_loan[0],int(loan_id),
                         {'kind':'collateral_change','occurred_at':datetime.now(MSK).isoformat(),
                          'basis':'Изменение карточки обеспечения CRM'}, before_snapshot=before_nbki)

    if method == 'GET':
        return query_rows(cur, """
            SELECT id, loan_id, collateral_type, pledger_name, description, collateral_value, identifier,
                   nbki_guarantee_uid, nbki_guarantee_amount, nbki_guarantee_currency,
                   nbki_guarantee_start, nbki_guarantee_end, nbki_event_source_id,
                   nbki_collateral_code, nbki_collateral_start, nbki_collateral_end,
                   nbki_collateral_sum, nbki_collateral_currency, nbki_assess_date,
                   nbki_price_code, nbki_actual_cost, nbki_calc_date,
                   nbki_actual_price_code, nbki_contract_total_sum, nbki_contract_count,
                   nbki_location, nbki_location_address, nbki_guarantor_member_id, nbki_guarantee_contract_no, nbki_guarantee_no_payments, nbki_guarantee_no_debt, nbki_guarantor_accounting, nbki_acquired, nbki_inhabited, nbki_insured, nbki_insurance_franchise, nbki_insurance_start, nbki_insurance_end,
                   source_facts.facts AS nbki_source_facts,
                   created_at, updated_at
            FROM loan_collateral
            LEFT JOIN LATERAL (
                SELECT jsonb_build_object(
                    'uid', f.uid, 'contract_no', f.contract_no,
                    'event_order', f.event_order, 'event_time', f.event_time,
                    'operation_code', f.operation_code, 'property_id', f.property_id,
                    'collateral_code', f.collateral_code, 'payload', f.payload,
                    'match_status', f.match_status, 'match_reason', f.match_reason,
                    'document_number', sf.reg_number, 'document_sha256', sf.xml_sha256
                ) AS facts
                FROM nbki_collateral_facts f
                JOIN nbki_source_files sf ON sf.id=f.source_file_id
                WHERE f.collateral_id=loan_collateral.id
                ORDER BY f.event_time DESC NULLS LAST, f.id DESC LIMIT 1
            ) source_facts ON TRUE
            WHERE loan_id=%s
            ORDER BY id
        """ % loan_id)

    elif method == 'POST':
        ctype = body.get('collateral_type')
        if not ctype:
            return {'error': 'Вид обеспечения обязателен'}
        pledger = "'%s'" % esc(body.get('pledger_name')) if body.get('pledger_name') else 'NULL'
        desc = "'%s'" % esc(body.get('description')) if body.get('description') else 'NULL'
        val = safe_float(body['collateral_value'], 'сумма залога') if body.get('collateral_value') not in (None, '') else None
        val_sql = str(val) if val is not None else 'NULL'
        ident = "'%s'" % esc(body.get('identifier')) if body.get('identifier') else 'NULL'
        # NBKI manual fields are independent of CRM valuation and imported XML facts.
        def text_sql(key): return "'%s'" % esc(body[key]) if body.get(key) not in (None, '') else 'NULL'
        def number_sql(key): return str(safe_float(body[key], key)) if body.get(key) not in (None, '') else 'NULL'
        def date_sql(key): return "'%s'::date" % esc(body[key]) if body.get(key) not in (None, '') else 'NULL'
        nbki_columns = ('nbki_guarantee_uid, nbki_guarantee_amount, nbki_guarantee_currency, nbki_guarantee_start, nbki_guarantee_end, '
            'nbki_collateral_code, nbki_collateral_start, nbki_collateral_end, nbki_collateral_sum, nbki_collateral_currency, '
            'nbki_assess_date, nbki_price_code, nbki_actual_cost, nbki_calc_date, nbki_actual_price_code, '
            'nbki_contract_total_sum, nbki_contract_count, nbki_location, nbki_location_address')
        nbki_values = ', '.join((
            text_sql('nbki_guarantee_uid'), number_sql('nbki_guarantee_amount'), text_sql('nbki_guarantee_currency'),
            date_sql('nbki_guarantee_start'), date_sql('nbki_guarantee_end'), text_sql('nbki_collateral_code'),
            date_sql('nbki_collateral_start'), date_sql('nbki_collateral_end'), number_sql('nbki_collateral_sum'),
            text_sql('nbki_collateral_currency'), date_sql('nbki_assess_date'), text_sql('nbki_price_code'),
            number_sql('nbki_actual_cost'), date_sql('nbki_calc_date'), text_sql('nbki_actual_price_code'),
            number_sql('nbki_contract_total_sum'), str(int(body['nbki_contract_count'])) if body.get('nbki_contract_count') not in (None, '') else 'NULL',
            text_sql('nbki_location'), text_sql('nbki_location_address')))
        cur.execute("""
            INSERT INTO loan_collateral (loan_id, collateral_type, pledger_name, description, collateral_value, identifier, %s)
            VALUES (%s, '%s', %s, %s, %s, %s, %s) RETURNING id
        """ % (nbki_columns, loan_id, esc(ctype), pledger, desc, val_sql, ident, nbki_values))
        row_id = cur.fetchone()[0]
        save_nbki_collateral_flags(cur, row_id, body)
        audit_log(cur, staff, 'create', 'loan_collateral', row_id, esc(ctype), '', ip)
        queue_collateral_change()
        conn.commit()
        return {'id': row_id}

    elif method == 'PUT':
        row_id = body.get('id')
        if not row_id:
            return {'error': 'id обязателен'}
        updates = []
        if 'collateral_type' in body and body['collateral_type']:
            updates.append("collateral_type='%s'" % esc(body['collateral_type']))
        if 'pledger_name' in body:
            updates.append("pledger_name='%s'" % esc(body['pledger_name']) if body['pledger_name'] else "pledger_name=NULL")
        if 'description' in body:
            updates.append("description='%s'" % esc(body['description']) if body['description'] else "description=NULL")
        if 'collateral_value' in body:
            if body['collateral_value'] not in (None, ''):
                updates.append("collateral_value=%s" % safe_float(body['collateral_value'], 'сумма залога'))
            else:
                updates.append("collateral_value=NULL")
        if 'identifier' in body:
            updates.append("identifier='%s'" % esc(body['identifier']) if body['identifier'] else "identifier=NULL")
        fields = {
            'nbki_guarantee_uid': ('text', 'nbki_guarantee_uid'), 'nbki_guarantee_amount': ('number', 'nbki_guarantee_amount'),
            'nbki_guarantee_currency': ('text', 'nbki_guarantee_currency'), 'nbki_guarantee_start': ('date', 'nbki_guarantee_start'),
            'nbki_guarantee_end': ('date', 'nbki_guarantee_end'), 'nbki_collateral_code': ('text', 'nbki_collateral_code'),
            'nbki_collateral_start': ('date', 'nbki_collateral_start'), 'nbki_collateral_end': ('date', 'nbki_collateral_end'),
            'nbki_collateral_sum': ('number', 'nbki_collateral_sum'), 'nbki_collateral_currency': ('text', 'nbki_collateral_currency'),
            'nbki_assess_date': ('date', 'nbki_assess_date'), 'nbki_price_code': ('text', 'nbki_price_code'),
            'nbki_actual_cost': ('number', 'nbki_actual_cost'), 'nbki_calc_date': ('date', 'nbki_calc_date'),
            'nbki_actual_price_code': ('text', 'nbki_actual_price_code'), 'nbki_contract_total_sum': ('number', 'nbki_contract_total_sum'),
            'nbki_contract_count': ('int', 'nbki_contract_count'), 'nbki_location': ('text', 'nbki_location'),
            'nbki_location_address': ('text', 'nbki_location_address'),
        }
        for key, (kind, column) in fields.items():
            if key not in body: continue
            value = body[key]
            if value in (None, ''): updates.append(column + '=NULL')
            elif kind == 'number': updates.append(column + '=%s' % safe_float(value, key))
            elif kind == 'int': updates.append(column + '=%s' % int(value))
            elif kind == 'date': updates.append(column + "='%s'::date" % esc(value))
            else: updates.append(column + "='%s'" % esc(value))
        if updates or any(k in body for k in ('nbki_acquired','nbki_inhabited','nbki_insured','nbki_insurance_franchise','nbki_guarantee_no_payments','nbki_guarantee_no_debt','nbki_guarantee_contract_no','nbki_guarantor_member_id','nbki_guarantor_accounting','nbki_insurance_start','nbki_insurance_end')):
            updates.append("updated_at=NOW()")
            cur.execute("UPDATE loan_collateral SET %s WHERE id=%s AND loan_id=%s" % (', '.join(updates), row_id, loan_id))
            save_nbki_collateral_flags(cur, row_id, body)
            audit_log(cur, staff, 'update', 'loan_collateral', row_id, '', '', ip)
            queue_collateral_change()
            conn.commit()
        return {'success': True}

    elif method == 'DELETE':
        row_id = params.get('id') or (body.get('id') if body else None)
        if not row_id:
            return {'error': 'id обязателен'}
        cur.execute('SELECT bki_enabled FROM loans WHERE id=%s', (int(loan_id),))
        bki_row = cur.fetchone()
        if bki_row and bki_row[0]:
            return {'error':'Обеспечение договора БКИ сохраняется для истории. Его прекращение фиксируется при закрытии займа.', '_status':409}
        cur.execute("DELETE FROM loan_collateral WHERE id=%s AND loan_id=%s" % (row_id, loan_id))
        audit_log(cur, staff, 'delete', 'loan_collateral', row_id, '', '', ip)
        conn.commit()
        return {'success': True}

def handle_chat(method, params, body, headers, cur, conn):
    """Онлайн-чат: пайщик ↔ менеджер, с опциональным ИИ-агентом"""
    action = params.get('action') or body.get('action', 'list')

    token = params.get('token') or body.get('token', '')
    if not token:
        token = (headers or {}).get('X-Auth-Token') or (headers or {}).get('x-auth-token', '')

    cur.execute("SELECT u.id, u.member_id, u.role FROM users u JOIN client_sessions cs ON cs.user_id=u.id WHERE cs.token='%s' AND cs.expires_at > NOW()" % esc(token))
    row = cur.fetchone()
    if not row:
        return {'_status': 401, 'error': 'Не авторизован'}
    user_id = row[0]
    member_id = row[1]
    role = row[2] or 'client'
    is_staff = role in ('admin', 'manager')

    if action == 'list':
        if is_staff:
            rows = query_rows(cur, """
                SELECT c.id, c.member_id, c.subject, c.status, c.ai_enabled, c.assigned_staff_id, c.created_at, c.updated_at,
                       CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name) ELSE m.company_name END as member_name,
                       m.member_no,
                       (SELECT body FROM chat_messages WHERE conversation_id=c.id ORDER BY created_at DESC LIMIT 1) as last_message,
                       (SELECT created_at FROM chat_messages WHERE conversation_id=c.id ORDER BY created_at DESC LIMIT 1) as last_message_at,
                       (SELECT COUNT(*) FROM chat_messages WHERE conversation_id=c.id AND sender_type='client' AND read_at IS NULL) as unread_count
                FROM chat_conversations c
                JOIN members m ON m.id=c.member_id
                ORDER BY c.updated_at DESC
            """)
        else:
            rows = query_rows(cur, """
                SELECT c.id, c.subject, c.status, c.ai_enabled, c.created_at, c.updated_at,
                       (SELECT body FROM chat_messages WHERE conversation_id=c.id ORDER BY created_at DESC LIMIT 1) as last_message,
                       (SELECT created_at FROM chat_messages WHERE conversation_id=c.id ORDER BY created_at DESC LIMIT 1) as last_message_at,
                       (SELECT COUNT(*) FROM chat_messages WHERE conversation_id=c.id AND sender_type IN ('staff','ai') AND read_at IS NULL) as unread_count
                FROM chat_conversations c
                WHERE c.member_id=%s
                ORDER BY c.updated_at DESC
            """ % member_id)
        return rows

    elif action == 'create':
        subject = esc(body.get('subject', ''))
        cur.execute("INSERT INTO chat_conversations (member_id, subject) VALUES (%s, '%s') RETURNING id, created_at" % (member_id, subject))
        r = cur.fetchone()
        conn.commit()
        return {'id': r[0], 'created_at': serialize(r[1])}

    elif action == 'messages':
        conv_id = params.get('conversation_id') or body.get('conversation_id')
        if not conv_id:
            return {'error': 'conversation_id обязателен'}
        if is_staff:
            cur.execute("SELECT id FROM chat_conversations WHERE id=%s" % conv_id)
        else:
            cur.execute("SELECT id FROM chat_conversations WHERE id=%s AND member_id=%s" % (conv_id, member_id))
        if not cur.fetchone():
            return {'_status': 403, 'error': 'Нет доступа к этому чату'}

        if is_staff:
            cur.execute("UPDATE chat_messages SET read_at=NOW() WHERE conversation_id=%s AND sender_type='client' AND read_at IS NULL" % conv_id)
        else:
            cur.execute("UPDATE chat_messages SET read_at=NOW() WHERE conversation_id=%s AND sender_type IN ('staff','ai') AND read_at IS NULL" % conv_id)
        conn.commit()

        msgs = query_rows(cur, """
            SELECT m.id, m.sender_type, m.sender_id, m.body, m.read_at, m.created_at,
                   COALESCE(u.name, '') as sender_name
            FROM chat_messages m LEFT JOIN users u ON u.id=m.sender_id
            WHERE m.conversation_id=%s
            ORDER BY m.created_at ASC
        """ % conv_id)
        return msgs

    elif action == 'send':
        conv_id = body.get('conversation_id')
        text = body.get('body', '').strip()
        if not conv_id or not text:
            return {'error': 'conversation_id и body обязательны'}

        if is_staff:
            cur.execute("SELECT id, ai_enabled, member_id, assigned_staff_id FROM chat_conversations WHERE id=%s" % conv_id)
        else:
            cur.execute("SELECT id, ai_enabled, member_id, assigned_staff_id FROM chat_conversations WHERE id=%s AND member_id=%s" % (conv_id, member_id))
        conv = cur.fetchone()
        if not conv:
            return {'_status': 403, 'error': 'Нет доступа к этому чату'}

        conv_member_id = conv[2]
        conv_staff_id = conv[3]

        sender_type = 'staff' if is_staff else 'client'
        cur.execute("INSERT INTO chat_messages (conversation_id, sender_type, sender_id, body) VALUES (%s, '%s', %s, '%s') RETURNING id, created_at" % (conv_id, sender_type, user_id, esc(text)))
        msg = cur.fetchone()
        cur.execute("UPDATE chat_conversations SET updated_at=NOW() WHERE id=%s" % conv_id)
        conn.commit()

        result = {'id': msg[0], 'created_at': serialize(msg[1]), 'ai_reply': None}

        cur.execute("SELECT name FROM users WHERE id=%s" % user_id)
        sender_row = cur.fetchone()
        sender_display = sender_row[0] if sender_row else 'Пользователь'

        if is_staff:
            cur.execute("SELECT u.id FROM users u WHERE u.member_id=%s LIMIT 1" % conv_member_id)
            client_user = cur.fetchone()
            if client_user:
                try:
                    _notify_chat_message(cur, conn, client_user[0], sender_display, text, conv_id)
                except Exception:
                    pass
        else:
            if conv_staff_id:
                try:
                    _notify_chat_message(cur, conn, conv_staff_id, sender_display, text, conv_id)
                except Exception:
                    pass

        ai_enabled = conv[1]
        if not is_staff and ai_enabled:
            try:
                ai_text = _call_ai_agent(conv_id, text, cur)
                if ai_text:
                    cur.execute("INSERT INTO chat_messages (conversation_id, sender_type, sender_id, body) VALUES (%s, 'ai', NULL, '%s') RETURNING id, created_at" % (conv_id, esc(ai_text)))
                    ai_msg = cur.fetchone()
                    cur.execute("UPDATE chat_conversations SET updated_at=NOW() WHERE id=%s" % conv_id)
                    conn.commit()
                    result['ai_reply'] = {'id': ai_msg[0], 'body': ai_text, 'created_at': serialize(ai_msg[1])}
            except Exception:
                pass

        return result

    elif action == 'close':
        conv_id = body.get('conversation_id')
        if not conv_id:
            return {'error': 'conversation_id обязателен'}
        if is_staff:
            cur.execute("UPDATE chat_conversations SET status='closed', updated_at=NOW() WHERE id=%s" % conv_id)
        else:
            cur.execute("UPDATE chat_conversations SET status='closed', updated_at=NOW() WHERE id=%s AND member_id=%s" % (conv_id, member_id))
        conn.commit()
        return {'success': True}

    elif action == 'reopen':
        conv_id = body.get('conversation_id')
        if not conv_id:
            return {'error': 'conversation_id обязателен'}
        if is_staff:
            cur.execute("UPDATE chat_conversations SET status='open', updated_at=NOW() WHERE id=%s" % conv_id)
        else:
            cur.execute("UPDATE chat_conversations SET status='open', updated_at=NOW() WHERE id=%s AND member_id=%s" % (conv_id, member_id))
        conn.commit()
        return {'success': True}

    elif action == 'toggle_ai':
        if not is_staff:
            return {'_status': 403, 'error': 'Только для сотрудников'}
        conv_id = body.get('conversation_id')
        enabled = body.get('enabled', False)
        if not conv_id:
            return {'error': 'conversation_id обязателен'}
        cur.execute("UPDATE chat_conversations SET ai_enabled=%s, updated_at=NOW() WHERE id=%s" % ('true' if enabled else 'false', conv_id))
        conn.commit()
        return {'success': True, 'ai_enabled': enabled}

    elif action == 'assign':
        if not is_staff:
            return {'_status': 403, 'error': 'Только для сотрудников'}
        conv_id = body.get('conversation_id')
        staff_id = body.get('staff_id')
        if not conv_id:
            return {'error': 'conversation_id обязателен'}
        cur.execute("UPDATE chat_conversations SET assigned_staff_id=%s, updated_at=NOW() WHERE id=%s" % (staff_id or 'NULL', conv_id))
        conn.commit()
        return {'success': True}

    elif action == 'edit_message':
        msg_id = body.get('message_id')
        new_body = body.get('body', '').strip()
        if not msg_id or not new_body:
            return {'error': 'message_id и body обязательны'}
        if is_staff:
            cur.execute("SELECT id, sender_id, sender_type FROM chat_messages WHERE id=%s" % msg_id)
        else:
            cur.execute("SELECT id, sender_id, sender_type FROM chat_messages m JOIN chat_conversations c ON c.id=m.conversation_id WHERE m.id=%s AND c.member_id=%s" % (msg_id, member_id))
        msg_row = cur.fetchone()
        if not msg_row:
            return {'_status': 403, 'error': 'Нет доступа или сообщение не найдено'}
        if not is_staff and msg_row[1] != user_id:
            return {'_status': 403, 'error': 'Можно редактировать только свои сообщения'}
        if msg_row[2] == 'ai':
            return {'_status': 403, 'error': 'Нельзя редактировать сообщения ИИ'}
        cur.execute("UPDATE chat_messages SET body='%s', edited_at=NOW() WHERE id=%s" % (esc(new_body), msg_id))
        conn.commit()
        return {'success': True}

    elif action == 'delete_message':
        msg_id = body.get('message_id')
        if not msg_id:
            return {'error': 'message_id обязателен'}
        if is_staff:
            cur.execute("SELECT id, sender_id FROM chat_messages WHERE id=%s" % msg_id)
        else:
            cur.execute("SELECT m.id, m.sender_id FROM chat_messages m JOIN chat_conversations c ON c.id=m.conversation_id WHERE m.id=%s AND c.member_id=%s" % (msg_id, member_id))
        msg_row = cur.fetchone()
        if not msg_row:
            return {'_status': 403, 'error': 'Нет доступа или сообщение не найдено'}
        if not is_staff and msg_row[1] != user_id:
            return {'_status': 403, 'error': 'Можно удалять только свои сообщения'}
        cur.execute("DELETE FROM chat_messages WHERE id=%s" % msg_id)
        conn.commit()
        return {'success': True}

    return {'error': 'Неизвестное действие: %s' % action}


def _call_ai_agent(conv_id, last_message, cur):
    api_key = os.environ.get('ANTHROPIC_API_KEY', '')
    if not api_key:
        return None
    history = query_rows(cur, "SELECT sender_type, body FROM chat_messages WHERE conversation_id=%s ORDER BY created_at ASC LIMIT 20" % conv_id)
    messages = []
    for h in history:
        role = 'assistant' if h['sender_type'] in ('staff', 'ai') else 'user'
        messages.append({'role': role, 'content': h['body']})
    if not messages or messages[-1]['role'] != 'user':
        messages.append({'role': 'user', 'content': last_message})

    req_body = json.dumps({
        'model': 'claude-sonnet-4-20250514',
        'max_tokens': 1024,
        'system': 'Ты — вежливый помощник кредитного потребительского кооператива. Отвечай кратко и по существу на русском языке. Ты помогаешь пайщикам с вопросами о займах, сбережениях, паевых взносах и работе кооператива. Если вопрос выходит за рамки — предложи связаться с менеджером.',
        'messages': messages
    }).encode('utf-8')

    req = urllib.request.Request(
        'https://api.anthropic.com/v1/messages',
        data=req_body,
        headers={
            'Content-Type': 'application/json',
            'x-api-key': api_key,
            'anthropic-version': '2023-06-01'
        },
        method='POST'
    )
    resp = urllib.request.urlopen(req, timeout=25)
    data = json.loads(resp.read().decode('utf-8'))
    if data.get('content') and len(data['content']) > 0:
        return data['content'][0].get('text', '')
    return None


def _notify_chat_message(cur, conn, recipient_user_id, sender_name, message_text, conv_id):
    preview = message_text[:100] + ('...' if len(message_text) > 100 else '')
    title = 'Новое сообщение в чате'

    try:
        from pywebpush import webpush
        vapid_private = os.environ.get('VAPID_PRIVATE_KEY', '')
        vapid_email = os.environ.get('VAPID_EMAIL', 'mailto:admin@example.com')
        if vapid_private:
            cur.execute("SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id=%s AND user_agent NOT IN ('unsubscribed','expired','reset')" % recipient_user_id)
            for sub in cur.fetchall():
                try:
                    payload = json.dumps({'title': title, 'body': '%s: %s' % (sender_name, preview), 'url': '/cabinet', 'conversation_id': conv_id})
                    webpush(
                        subscription_info={'endpoint': sub[1], 'keys': {'p256dh': sub[2], 'auth': sub[3]}},
                        data=payload,
                        vapid_private_key=vapid_private,
                        vapid_claims={'sub': vapid_email}
                    )
                except Exception:
                    pass
    except ImportError:
        pass

    try:
        cur.execute("SELECT settings FROM notification_channels WHERE channel='telegram'")
        ch = cur.fetchone()
        if ch:
            ch_settings = ch[0] if isinstance(ch[0], dict) else json.loads(ch[0])
            bot_token = ch_settings.get('bot_token', '')
            if bot_token:
                cur.execute("SELECT chat_id FROM telegram_subscribers WHERE user_id=%s AND active=true" % recipient_user_id)
                for row in cur.fetchall():
                    try:
                        tg_text = '<b>%s</b>\n%s: %s' % (title, sender_name, preview)
                        tg_url = 'https://api.telegram.org/bot%s/sendMessage' % bot_token
                        tg_data = json.dumps({'chat_id': row[0], 'text': tg_text, 'parse_mode': 'HTML'}).encode('utf-8')
                        tg_req = urllib.request.Request(tg_url, data=tg_data, headers={'Content-Type': 'application/json'})
                        urllib.request.urlopen(tg_req, timeout=10).read()
                    except Exception:
                        pass
    except Exception:
        pass

    try:
        max_token = os.environ.get('MAX_BOT_TOKEN', '')
        if max_token:
            cur.execute("SELECT chat_id FROM max_subscribers WHERE user_id=%s AND active=true" % recipient_user_id)
            for row in cur.fetchall():
                try:
                    max_text = '<b>%s</b>\n%s: %s' % (title, sender_name, preview)
                    max_url = 'https://botapi.max.ru/messages?access_token=%s&chat_id=%s' % (urllib.parse.quote(max_token), row[0])
                    max_data = json.dumps({'text': max_text, 'format': 'html'}).encode('utf-8')
                    max_req = urllib.request.Request(max_url, data=max_data, headers={'Content-Type': 'application/json'})
                    urllib.request.urlopen(max_req, timeout=10).read()
                except Exception:
                    pass
    except Exception:
        pass


def _get_s3_client():
    return boto3.client(
        's3',
        endpoint_url='https://bucket.poehali.dev',
        aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
        aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'],
    )

_CERT_S3_KEYS = {
    2: 'sber_cert_org2.pem',
    3: 'sber_cert_org3.pem',
}

def _split_pem_bundle(pem_data):
    text = pem_data.decode('utf-8') if isinstance(pem_data, bytes) else pem_data
    cert_parts = []
    key_part = None
    current = []
    for line in text.splitlines(True):
        current.append(line)
        if '-----END' in line:
            block = ''.join(current)
            if 'PRIVATE KEY' in block:
                key_part = block
            else:
                cert_parts.append(block)
            current = []
    return ''.join(cert_parts), key_part

def _download_cert_from_s3(org_id):
    s3_key = _CERT_S3_KEYS.get(int(org_id))
    if not s3_key:
        return None, None
    s3 = _get_s3_client()
    obj = s3.get_object(Bucket='files', Key=s3_key)
    data = obj['Body'].read()
    cert_text, key_text = _split_pem_bundle(data)
    if not cert_text or not key_text:
        return None, None
    cf = tempfile.NamedTemporaryFile(mode='w', suffix='.pem', delete=False)
    cf.write(cert_text)
    cf.close()
    kf = tempfile.NamedTemporaryFile(mode='w', suffix='.key', delete=False)
    kf.write(key_text)
    kf.close()
    return cf.name, kf.name

def handle_sber_test(params, body):
    results = {}
    results['secrets'] = {}
    for key in ['SBER_CLIENT_ID_ORG2', 'SBER_CLIENT_SECRET_ORG2', 'SBER_CLIENT_ID_ORG3', 'SBER_CLIENT_SECRET_ORG3']:
        val = os.environ.get(key, '')
        results['secrets'][key] = {'present': bool(val), 'length': len(val)}

    org_id = int(params.get('org_id', body.get('org_id', 2)))
    results['cert_valid'] = False
    results['cert_error'] = None

    cf_name = None
    kf_name = None
    try:
        cf_name, kf_name = _download_cert_from_s3(org_id)
        if cf_name and kf_name:
            ctx = ssl.create_default_context()
            ctx.load_cert_chain(cf_name, kf_name)
            results['cert_valid'] = True
            results['s3_cert'] = _CERT_S3_KEYS.get(org_id, 'not_configured')
        else:
            results['cert_error'] = 'Cert/key not found in S3 for org%s' % org_id
    except Exception as e:
        results['cert_valid'] = False
        results['cert_error'] = str(e)

    cid_key = 'SBER_CLIENT_ID_ORG%s' % org_id
    csecret_key = 'SBER_CLIENT_SECRET_ORG%s' % org_id
    cid = os.environ.get(cid_key, '')
    csecret = os.environ.get(csecret_key, '')
    results['api_test'] = {'org_id': org_id, 'client_id_present': bool(cid), 'client_secret_present': bool(csecret)}

    if cid and csecret and results.get('cert_valid') and cf_name and kf_name:
        try:
            ctx2 = ssl.create_default_context()
            ctx2.check_hostname = False
            ctx2.verify_mode = ssl.CERT_NONE
            ctx2.load_cert_chain(cf_name, kf_name)
            post_data = urllib.parse.urlencode({
                'grant_type': 'client_credentials',
                'client_id': cid,
                'client_secret': csecret,
                'scope': 'openid',
            }).encode('utf-8')
            handler_ctx = urllib.request.HTTPSHandler(context=ctx2)
            opener = urllib.request.build_opener(handler_ctx)
            req = urllib.request.Request(
                'https://fintech.sberbank.ru:9443/ic/sso/api/v2/oauth/token',
                data=post_data,
                method='POST'
            )
            req.add_header('Content-Type', 'application/x-www-form-urlencoded')
            resp = opener.open(req, timeout=15)
            resp_body = resp.read().decode('utf-8')
            results['api_test']['status_code'] = resp.status
            results['api_test']['response'] = resp_body[:500]
            results['api_test']['success'] = resp.status == 200
        except urllib.error.HTTPError as e:
            results['api_test']['status_code'] = e.code
            results['api_test']['response'] = e.read().decode('utf-8', errors='replace')[:500]
            results['api_test']['success'] = False
        except Exception as e:
            results['api_test']['error'] = str(e)
            results['api_test']['success'] = False
    else:
        results['api_test']['skipped'] = True
        results['api_test']['reason'] = 'Missing credentials or invalid cert'

    if cf_name:
        try: os.unlink(cf_name)
        except: pass
    if kf_name:
        try: os.unlink(kf_name)
        except: pass

    return results


PROTECTED_ENTITIES = {'collections', 'dashboard', 'members', 'loans', 'savings', 'shares', 'export', 'users', 'audit', 'org_settings', 'organizations', 'member_checks', 'podft', 'member_orgs', 'api_keys', 'integration_secrets', 'loan_applications', 'saving_applications', 'agents', 'agent_leads', 'agent_rewards', 'loan_collateral', 'nbki', 'okb', 'bki_fields'}

def hash_api_key(key):
    return hashlib.sha256(key.encode()).hexdigest()

def check_api_key(headers, cur, conn, ip=''):
    key = (headers or {}).get('X-Api-Key') or (headers or {}).get('x-api-key') or ''
    if not key:
        return None
    kh = hash_api_key(key)
    cur.execute("SELECT id, name FROM api_keys WHERE key_hash='%s' AND is_active=TRUE" % esc(kh))
    row = cur.fetchone()
    if not row:
        return None
    cur.execute("UPDATE api_keys SET last_used_at=NOW(), last_used_ip='%s', usage_count=usage_count+1 WHERE id=%s" % (esc(ip), row[0]))
    conn.commit()
    return {'id': row[0], 'name': row[1]}

def handle_api_keys(method, params, body, staff, cur, conn):
    if not staff or staff.get('role') != 'admin':
        return {'_status': 403, 'error': 'Только для администраторов'}

    action = params.get('action') or body.get('action', '')

    if method == 'GET' or action == 'list':
        rows = query_rows(cur, "SELECT id, key_prefix, name, is_active, created_at, last_used_at, last_used_ip, usage_count FROM api_keys ORDER BY created_at DESC")
        return rows

    if action == 'create':
        name = body.get('name', '').strip()
        if not name:
            return {'error': 'Укажите название ключа'}
        raw = secrets.token_urlsafe(32)
        full_key = 'sk_' + raw
        kh = hash_api_key(full_key)
        prefix = full_key[:12]
        cur.execute("INSERT INTO api_keys (key_hash, key_prefix, name, created_by) VALUES ('%s','%s','%s',%s) RETURNING id" % (kh, esc(prefix), esc(name), staff.get('user_id') or 'NULL'))
        new_id = cur.fetchone()[0]
        conn.commit()
        return {'id': new_id, 'key': full_key, 'key_prefix': prefix, 'name': name, 'warning': 'Сохраните ключ — он больше не будет показан'}

    if action == 'toggle':
        key_id = body.get('id')
        if not key_id:
            return {'error': 'Укажите id ключа'}
        cur.execute("UPDATE api_keys SET is_active = NOT is_active WHERE id=%s RETURNING is_active" % int(key_id))
        r = cur.fetchone()
        conn.commit()
        return {'success': True, 'is_active': r[0] if r else False}

    if action == 'delete':
        key_id = body.get('id')
        if not key_id:
            return {'error': 'Укажите id ключа'}
        cur.execute("DELETE FROM api_keys WHERE id=%s" % int(key_id))
        conn.commit()
        return {'success': True}

    return {'error': 'Неизвестное действие'}

def handle_external(method, params, body, headers, cur, conn, ip=''):
    api_ctx = check_api_key(headers, cur, conn, ip)
    if not api_ctx:
        return {'_status': 401, 'error': 'Требуется API-ключ в заголовке X-Api-Key'}

    resource = params.get('resource') or body.get('resource', '')
    entity_id = params.get('id') or body.get('id')

    try:
        page = int(params.get('page', '1') or 1)
    except Exception:
        page = 1
    try:
        limit = int(params.get('limit', '100') or 100)
    except Exception:
        limit = 100
    limit = max(1, min(limit, 500))
    offset = (page - 1) * limit

    if resource == 'members':
        if entity_id:
            m = query_one(cur, "SELECT * FROM members WHERE id=%s" % int(entity_id))
            if not m:
                return {'_status': 404, 'error': 'Пайщик не найден'}
            return m
        where = "WHERE 1=1"
        status_f = params.get('status')
        if status_f:
            where += " AND status='%s'" % esc(status_f)
        total = query_one(cur, "SELECT COUNT(*) as cnt FROM members %s" % where)['cnt']
        rows = query_rows(cur, "SELECT * FROM members %s ORDER BY id LIMIT %s OFFSET %s" % (where, limit, offset))
        return {'data': rows, 'page': page, 'limit': limit, 'total': total}

    if resource == 'loans':
        if entity_id:
            loan = query_one(cur, "SELECT * FROM loans WHERE id=%s" % int(entity_id))
            if not loan:
                return {'_status': 404, 'error': 'Договор займа не найден'}
            loan['schedule'] = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % int(entity_id))
            loan['payments'] = query_rows(cur, "SELECT * FROM loan_payments WHERE loan_id=%s ORDER BY payment_date" % int(entity_id))
            return loan
        where = "WHERE 1=1"
        status_f = params.get('status')
        if status_f:
            where += " AND status='%s'" % esc(status_f)
        mid = params.get('member_id')
        if mid:
            where += " AND member_id=%s" % int(mid)
        total = query_one(cur, "SELECT COUNT(*) as cnt FROM loans %s" % where)['cnt']
        rows = query_rows(cur, "SELECT * FROM loans %s ORDER BY id LIMIT %s OFFSET %s" % (where, limit, offset))
        return {'data': rows, 'page': page, 'limit': limit, 'total': total}

    if resource == 'savings':
        if entity_id:
            s = query_one(cur, "SELECT * FROM savings WHERE id=%s" % int(entity_id))
            if not s:
                return {'_status': 404, 'error': 'Договор сбережения не найден'}
            s['accruals'] = query_rows(cur, "SELECT * FROM savings_daily_accruals WHERE saving_id=%s ORDER BY accrual_date" % int(entity_id))
            s['schedule'] = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY payment_no" % int(entity_id))
            s['transactions'] = query_rows(cur, "SELECT * FROM savings_transactions WHERE saving_id=%s ORDER BY id" % int(entity_id))
            return s
        where = "WHERE 1=1"
        status_f = params.get('status')
        if status_f:
            where += " AND status='%s'" % esc(status_f)
        mid = params.get('member_id')
        if mid:
            where += " AND member_id=%s" % int(mid)
        total = query_one(cur, "SELECT COUNT(*) as cnt FROM savings %s" % where)['cnt']
        rows = query_rows(cur, "SELECT * FROM savings %s ORDER BY id LIMIT %s OFFSET %s" % (where, limit, offset))
        return {'data': rows, 'page': page, 'limit': limit, 'total': total}

    if resource == 'schedule':
        loan_id = params.get('loan_id') or body.get('loan_id')
        saving_id = params.get('saving_id') or body.get('saving_id')
        member_id = params.get('member_id') or body.get('member_id')

        if loan_id:
            rows = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % int(loan_id))
            return {'loan_id': int(loan_id), 'type': 'loan', 'schedule': rows}
        if saving_id:
            rows = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY period_no" % int(saving_id))
            return {'saving_id': int(saving_id), 'type': 'saving', 'schedule': rows}
        if member_id:
            loans = query_rows(cur, "SELECT id, contract_no FROM loans WHERE member_id=%s AND status IN ('active','overdue')" % int(member_id))
            savings = query_rows(cur, "SELECT id, contract_no FROM savings WHERE member_id=%s AND status='active'" % int(member_id))
            loan_sched = []
            for l in loans:
                sch = query_rows(cur, "SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no" % int(l['id']))
                loan_sched.append({'loan_id': l['id'], 'contract_no': l['contract_no'], 'schedule': sch})
            saving_sched = []
            for s in savings:
                sch = query_rows(cur, "SELECT * FROM savings_schedule WHERE saving_id=%s ORDER BY period_no" % int(s['id']))
                saving_sched.append({'saving_id': s['id'], 'contract_no': s['contract_no'], 'schedule': sch})
            return {'member_id': int(member_id), 'loans': loan_sched, 'savings': saving_sched}
        return {'_status': 400, 'error': 'Укажите loan_id, saving_id или member_id'}

    if resource == 'balance':
        member_id = params.get('member_id') or body.get('member_id')
        if not member_id:
            return {'_status': 400, 'error': 'Укажите member_id'}
        mid = int(member_id)
        member = query_one(cur, "SELECT id, member_no, CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',COALESCE(middle_name,'')) ELSE company_name END as name, phone, email, status FROM members WHERE id=%s" % mid)
        if not member:
            return {'_status': 404, 'error': 'Пайщик не найден'}

        loans = query_rows(cur, "SELECT id, contract_no, amount, balance, rate, monthly_payment, status, start_date, end_date, org_id FROM loans WHERE member_id=%s" % mid)
        loan_active_balance = 0.0
        loan_overdue_balance = 0.0
        for l in loans:
            if l.get('status') == 'active':
                loan_active_balance += float(l.get('balance') or 0)
            elif l.get('status') == 'overdue':
                loan_overdue_balance += float(l.get('balance') or 0)

        overdue = query_rows(cur, """
            SELECT ls.loan_id, l.contract_no, ls.payment_no, ls.payment_date, ls.payment_amount,
                   ls.paid_amount, ls.overdue_days, ls.penalty_amount
            FROM loan_schedule ls
            JOIN loans l ON l.id = ls.loan_id
            WHERE l.member_id=%s AND ls.status='overdue'
            ORDER BY ls.payment_date
        """ % mid)

        next_payments = query_rows(cur, """
            SELECT ls.loan_id, l.contract_no, ls.payment_date, ls.payment_amount
            FROM loan_schedule ls
            JOIN loans l ON l.id = ls.loan_id
            WHERE l.member_id=%s AND ls.status='pending'
            AND ls.payment_no = (SELECT MIN(payment_no) FROM loan_schedule WHERE loan_id=ls.loan_id AND status='pending')
            ORDER BY ls.payment_date
        """ % mid)

        savings = query_rows(cur, """
            SELECT s.id, s.contract_no, s.amount, s.current_balance, s.rate, s.accrued_interest, s.paid_interest,
                   s.status, s.start_date, s.end_date, s.payout_type, s.org_id,
                   COALESCE((SELECT SUM(da.daily_amount) FROM savings_daily_accruals da WHERE da.saving_id=s.id), 0) as total_daily_accrued
            FROM savings s WHERE s.member_id=%s
        """ % mid)
        savings_balance = 0.0
        savings_pending_interest = 0.0
        for s in savings:
            s['total_daily_accrued'] = float(s.get('total_daily_accrued') or 0)
            if s.get('status') == 'active':
                savings_balance += float(s.get('current_balance') or s.get('amount') or 0)
                savings_pending_interest += s['total_daily_accrued'] - float(s.get('paid_interest') or 0)

        shares = query_rows(cur, "SELECT id, account_no, balance, total_in, total_out, status FROM share_accounts WHERE member_id=%s" % mid)
        shares_balance = sum(float(s.get('balance') or 0) for s in shares)

        return {
            'member': member,
            'summary': {
                'loan_active_balance': round(loan_active_balance, 2),
                'loan_overdue_balance': round(loan_overdue_balance, 2),
                'loan_total_debt': round(loan_active_balance + loan_overdue_balance, 2),
                'overdue_payments_count': len(overdue),
                'overdue_total': round(sum(float(o.get('payment_amount') or 0) - float(o.get('paid_amount') or 0) for o in overdue), 2),
                'savings_balance': round(savings_balance, 2),
                'savings_pending_interest': round(savings_pending_interest, 2),
                'shares_balance': round(shares_balance, 2),
                'net_position': round(savings_balance + shares_balance - loan_active_balance - loan_overdue_balance, 2),
            },
            'loans': loans,
            'savings': savings,
            'shares': shares,
            'overdue_payments': overdue,
            'next_payments': next_payments,
        }

    if resource == 'stats':
        member_id = params.get('member_id') or body.get('member_id')
        if member_id:
            mid = int(member_id)
            member = query_one(cur, "SELECT id, member_no, CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',COALESCE(middle_name,'')) ELSE company_name END as name, created_at FROM members WHERE id=%s" % mid)
            if not member:
                return {'_status': 404, 'error': 'Пайщик не найден'}

            loan_stats = query_one(cur, """
                SELECT COUNT(*) as total_count,
                  COUNT(*) FILTER (WHERE status='active') as active_count,
                  COUNT(*) FILTER (WHERE status='closed') as closed_count,
                  COUNT(*) FILTER (WHERE status='overdue') as overdue_count,
                  COALESCE(SUM(amount),0) as total_issued,
                  COALESCE(SUM(balance) FILTER (WHERE status IN ('active','overdue')),0) as current_debt
                FROM loans WHERE member_id=%s
            """ % mid)

            paid_stats = query_one(cur, """
                SELECT COALESCE(SUM(lp.amount),0) as total_paid,
                  COALESCE(SUM(lp.principal_amount),0) as total_principal_paid,
                  COALESCE(SUM(lp.interest_amount),0) as total_interest_paid,
                  COUNT(*) as payments_count,
                  MAX(lp.payment_date) as last_payment_date
                FROM loan_payments lp
                JOIN loans l ON l.id = lp.loan_id
                WHERE l.member_id=%s
            """ % mid)

            saving_stats = query_one(cur, """
                SELECT COUNT(*) as total_count,
                  COUNT(*) FILTER (WHERE status='active') as active_count,
                  COUNT(*) FILTER (WHERE status='closed') as closed_count,
                  COALESCE(SUM(amount) FILTER (WHERE status='active'),0) as active_principal,
                  COALESCE(SUM(current_balance) FILTER (WHERE status='active'),0) as current_balance,
                  COALESCE(SUM(paid_interest),0) as total_interest_paid,
                  COALESCE(SUM(accrued_interest),0) as total_accrued
                FROM savings WHERE member_id=%s
            """ % mid)

            return {
                'member': member,
                'loans': loan_stats,
                'loan_payments': paid_stats,
                'savings': saving_stats,
            }

        # Общая статистика по всей системе
        members_stats = query_one(cur, """
            SELECT COUNT(*) as total,
              COUNT(*) FILTER (WHERE status='active') as active,
              COUNT(*) FILTER (WHERE status='inactive') as inactive,
              COUNT(*) FILTER (WHERE member_type='FL') as individuals,
              COUNT(*) FILTER (WHERE member_type='UL') as companies
            FROM members
        """)
        loans_stats = query_one(cur, """
            SELECT COUNT(*) as total,
              COUNT(*) FILTER (WHERE status='active') as active,
              COUNT(*) FILTER (WHERE status='closed') as closed,
              COUNT(*) FILTER (WHERE status='overdue') as overdue,
              COALESCE(SUM(amount),0) as total_issued,
              COALESCE(SUM(balance) FILTER (WHERE status IN ('active','overdue')),0) as current_portfolio,
              COALESCE(AVG(rate) FILTER (WHERE status='active'),0) as avg_rate
            FROM loans
        """)
        savings_stats = query_one(cur, """
            SELECT COUNT(*) as total,
              COUNT(*) FILTER (WHERE status='active') as active,
              COUNT(*) FILTER (WHERE status='closed') as closed,
              COALESCE(SUM(current_balance) FILTER (WHERE status='active'),0) as current_balance,
              COALESCE(AVG(rate) FILTER (WHERE status='active'),0) as avg_rate
            FROM savings
        """)
        overdue_stats = query_one(cur, """
            SELECT COUNT(*) as overdue_payments_count,
              COALESCE(SUM(payment_amount - COALESCE(paid_amount,0)),0) as overdue_total
            FROM loan_schedule WHERE status='overdue'
        """)
        return {
            'members': members_stats,
            'loans': loans_stats,
            'savings': savings_stats,
            'overdue': overdue_stats,
        }

    return {'_status': 400, 'error': 'Укажите resource: members, loans, savings, schedule, balance или stats'}

LOAN_APP_FIELDS = [
    'member_id', 'org_id', 'amount', 'term_months', 'loan_program', 'collateral_types',
    'full_name', 'birth_date', 'birth_place', 'passport_series_number', 'passport_issue_date',
    'passport_issued_by', 'passport_division_code', 'registration_address', 'mobile_phone',
    'email', 'inn', 'bank_account', 'bik', 'bank_name',
    'official_income', 'income_confirmation', 'employer_inn', 'employer_name', 'position',
    'additional_income_type', 'additional_income', 'additional_income_other',
    'current_loans_payments', 'mandatory_expenses', 'has_active_loans',
    'marital_status', 'has_minor_children', 'children_count', 'spouse_name', 'spouse_phone',
    'spouse_income', 'has_maternal_capital',
    'real_estate_type', 'cadastral_number', 'property_address', 'land_cadastral_number', 'land_address',
    'car_brand', 'car_model', 'car_year', 'car_market_value',
    'other_collateral_description',
    'contact_full_name', 'contact_phone',
    'passport_files', 'income_files', 'collateral_files', 'other_files', 'guarantor_files',
    'curator_user_id', 'agent_user_id', 'agent_name', 'commission_amount', 'specialist_comment',
    'rejection_reason',
]

NUMERIC_APP_FIELDS = {'member_id', 'org_id', 'term_months', 'children_count', 'car_year',
                      'curator_user_id', 'agent_user_id',
                      'amount', 'official_income', 'additional_income',
                      'current_loans_payments', 'mandatory_expenses', 'spouse_income',
                      'car_market_value', 'commission_amount'}

def _sql_val(field, value):
    if value is None or value == '':
        return 'NULL'
    if field in NUMERIC_APP_FIELDS:
        try:
            return str(float(str(value).replace(',', '.').replace(' ', '')))
        except Exception:
            return 'NULL'
    return "'%s'" % esc(str(value))

def handle_loan_applications(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        app_id = params.get('id')
        if app_id:
            app = query_one(cur, "SELECT * FROM loan_applications WHERE id=%s" % int(app_id))
            if not app:
                return None
            if app.get('member_id'):
                cur.execute("SELECT CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',COALESCE(middle_name,'')) ELSE company_name END FROM members WHERE id=%s" % app['member_id'])
                nr = cur.fetchone()
                app['member_name'] = nr[0] if nr else ''
            return app
        status_f = params.get('status')
        where = ''
        if status_f and status_f != 'all':
            where = " WHERE la.status='%s'" % esc(status_f)
        return query_rows(cur, """
            SELECT la.*,
                   CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',COALESCE(m.middle_name,''))
                        ELSE m.company_name END as member_name,
                   o.short_name as org_short_name
            FROM loan_applications la
            LEFT JOIN members m ON m.id=la.member_id
            LEFT JOIN organizations o ON o.id=la.org_id
            %s
            ORDER BY la.created_at DESC
        """ % where)

    if method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            user_id_val = str(staff['user_id']) if staff and staff.get('user_id') else 'NULL'
            cols = ['status', 'created_by']
            vals = ["'new'", user_id_val]
            for f in LOAN_APP_FIELDS:
                if f in body:
                    cols.append(f)
                    vals.append(_sql_val(f, body[f]))
            if 'curator_user_id' not in body and user_id_val != 'NULL':
                cols.append('curator_user_id')
                vals.append(user_id_val)
            cur.execute("INSERT INTO loan_applications (%s) VALUES (%s) RETURNING id" % (','.join(cols), ','.join(vals)))
            app_id = cur.fetchone()[0]
            app_no = 'ЗЗ-%06d' % app_id
            cur.execute("UPDATE loan_applications SET application_no='%s' WHERE id=%s" % (app_no, app_id))
            audit_log(cur, staff, 'create', 'loan_app', app_id, app_no, '', ip)
            conn.commit()
            return {'id': app_id, 'application_no': app_no}

        if action == 'update':
            app_id = int(body['id'])
            updates = []
            for f in LOAN_APP_FIELDS + ['status']:
                if f in body:
                    updates.append("%s=%s" % (f, _sql_val(f, body[f])))
            if updates:
                updates.append("updated_at=NOW()")
                cur.execute("UPDATE loan_applications SET %s WHERE id=%s" % (','.join(updates), app_id))
            audit_log(cur, staff, 'update', 'loan_app', app_id, '', '', ip)
            conn.commit()
            return {'success': True}

        if action == 'approve':
            app_id = int(body['id'])
            rate = float(str(body.get('rate', '0')).replace(',', '.'))
            start_date = body.get('start_date', date.today().isoformat())
            schedule_type = body.get('schedule_type', 'annuity')
            cur.execute("SELECT member_id, amount, term_months, full_name, mobile_phone, inn, registration_address, org_id, status, created_loan_id FROM loan_applications WHERE id=%s" % app_id)
            app = cur.fetchone()
            if not app:
                return {'error': 'Заявка не найдена'}
            mid, amt, term, fio, phone, inn_v, addr, org_id, app_status, created_loan_id = app
            if app_status == 'approved' and created_loan_id:
                return {'error': 'Заявка уже одобрена и договор займа создан (#%s)' % created_loan_id}
            if not mid:
                if not fio:
                    return {'error': 'Для одобрения укажите ФИО заявителя либо привяжите пайщика'}
                parts = (fio or '').strip().split()
                ln = parts[0] if len(parts) > 0 else fio
                fn = parts[1] if len(parts) > 1 else ''
                mn = parts[2] if len(parts) > 2 else ''
                cur.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(member_no FROM '[0-9]+$') AS INTEGER)),0)+1 FROM members WHERE member_no ~ '[0-9]+$'")
                mno = 'П-%06d' % (cur.fetchone()[0] or 1)
                cur.execute("INSERT INTO members (member_no, member_type, last_name, first_name, middle_name, phone, inn, registration_address, status) VALUES ('%s','FL','%s','%s','%s','%s','%s','%s','active') RETURNING id" % (mno, esc(ln), esc(fn), esc(mn), esc(phone or ''), esc(inn_v or ''), esc(addr or '')))
                mid = cur.fetchone()[0]
                cur.execute("UPDATE loan_applications SET member_id=%s WHERE id=%s" % (mid, app_id))
            if not amt or not term or rate <= 0:
                return {'error': 'Для одобрения заполните сумму, срок и ставку'}
            sd = date.fromisoformat(start_date)
            cur.execute("SELECT application_no FROM loan_applications WHERE id=%s" % app_id)
            _app_no_row = cur.fetchone()
            cn = _app_no_row[0] if _app_no_row and _app_no_row[0] else ('ЗЗ-%06d' % app_id)
            sched, monthly = (calc_annuity_schedule if schedule_type == 'annuity' else calc_end_of_term_schedule)(float(amt), rate, int(term), sd)
            ed = add_months(sd, int(term))
            cur.execute("INSERT INTO loans (contract_no, member_id, amount, balance, rate, term_months, schedule_type, start_date, end_date, monthly_payment, status, org_id) VALUES ('%s',%s,%s,%s,%s,%s,'%s','%s','%s',%s,'active',%s) RETURNING id" % (esc(cn), mid, float(amt), float(amt), rate, int(term), schedule_type, sd.isoformat(), ed.isoformat(), float(monthly), org_id if org_id else 'NULL'))
            lid = cur.fetchone()[0]
            for item in sched:
                cur.execute("INSERT INTO loan_schedule (loan_id, payment_no, payment_date, payment_amount, principal_amount, interest_amount, balance_after) VALUES (%s,%s,'%s',%s,%s,%s,%s)" % (lid, item['payment_no'], item['payment_date'], item['payment_amount'], item['principal_amount'], item['interest_amount'], item['balance_after']))
            cur.execute("UPDATE loan_applications SET status='approved', created_loan_id=%s, updated_at=NOW() WHERE id=%s" % (lid, app_id))
            audit_log(cur, staff, 'approve', 'loan_app', app_id, '', 'Создан займ #%s' % lid, ip)
            conn.commit()
            return {'success': True, 'loan_id': lid, 'contract_no': cn, 'monthly_payment': float(monthly)}

        if action == 'reject':
            app_id = int(body['id'])
            reason = body.get('reason', '')
            cur.execute("UPDATE loan_applications SET status='rejected', rejection_reason='%s', updated_at=NOW() WHERE id=%s" % (esc(reason), app_id))
            audit_log(cur, staff, 'reject', 'loan_app', app_id, '', reason, ip)
            conn.commit()
            return {'success': True}

        if action == 'delete':
            app_id = int(body['id'])
            cur.execute("UPDATE loan_applications SET status='archived', updated_at=NOW() WHERE id=%s" % app_id)
            audit_log(cur, staff, 'archive', 'loan_app', app_id, '', '', ip)
            conn.commit()
            return {'success': True}

    return {'error': 'Метод не поддерживается'}

SAVING_APP_FIELDS = [
    'member_id', 'org_id', 'amount', 'term_months', 'rate', 'payout_type',
    'last_name', 'first_name', 'middle_name', 'birth_date', 'birth_place',
    'inn', 'passport_series', 'passport_number', 'passport_dept_code',
    'passport_issue_date', 'passport_issued_by', 'registration_address',
    'phone', 'email', 'telegram', 'bank_bik', 'bank_account',
    'marital_status', 'spouse_fio', 'spouse_phone', 'extra_phone', 'extra_contact_fio',
    'curator_user_id', 'agent_name', 'commission_amount', 'specialist_comment',
    'rejection_reason',
]

NUMERIC_SAVING_APP_FIELDS = {'member_id', 'org_id', 'term_months', 'curator_user_id',
                              'amount', 'rate', 'commission_amount'}
BOOL_SAVING_APP_FIELDS = {'is_curator_personal'}

def _sav_sql_val(field, value):
    if value is None or value == '':
        return 'NULL'
    if field in BOOL_SAVING_APP_FIELDS:
        return 'TRUE' if str(value).lower() in ('true', '1', 'yes') else 'FALSE'
    if field in NUMERIC_SAVING_APP_FIELDS:
        try:
            return str(float(str(value).replace(',', '.').replace(' ', '')))
        except Exception:
            return 'NULL'
    return "'%s'" % esc(str(value))

def handle_saving_applications(method, params, body, cur, conn, staff=None, ip=''):
    if method == 'GET':
        app_id = params.get('id')
        if app_id:
            app = query_one(cur, "SELECT * FROM saving_applications WHERE id=%s" % int(app_id))
            if not app:
                return None
            if app.get('member_id'):
                cur.execute("SELECT CASE WHEN member_type='FL' THEN CONCAT(last_name,' ',first_name,' ',COALESCE(middle_name,'')) ELSE company_name END FROM members WHERE id=%s" % app['member_id'])
                nr = cur.fetchone()
                app['member_name'] = nr[0] if nr else ''
            return app
        status_f = params.get('status')
        where = ''
        if status_f and status_f != 'all':
            where = " WHERE sa.status='%s'" % esc(status_f)
        return query_rows(cur, """
            SELECT sa.*,
                   CASE WHEN m.member_type='FL' THEN CONCAT(m.last_name,' ',m.first_name,' ',COALESCE(m.middle_name,''))
                        ELSE m.company_name END as member_name,
                   o.short_name as org_short_name,
                   u.name as curator_name
            FROM saving_applications sa
            LEFT JOIN members m ON m.id=sa.member_id
            LEFT JOIN organizations o ON o.id=sa.org_id
            LEFT JOIN users u ON u.id=sa.curator_user_id
            %s
            ORDER BY sa.created_at DESC
        """ % where)

    if method == 'POST':
        action = body.get('action', 'create')

        if action == 'create':
            user_id_val = str(staff['user_id']) if staff and staff.get('user_id') else 'NULL'
            cols = ['status', 'created_by']
            vals = ["'new'", user_id_val]
            for f in SAVING_APP_FIELDS:
                if f in body:
                    cols.append(f)
                    vals.append(_sav_sql_val(f, body[f]))
            if 'is_curator_personal' in body:
                cols.append('is_curator_personal')
                vals.append(_sav_sql_val('is_curator_personal', body['is_curator_personal']))
            if 'curator_user_id' not in body and user_id_val != 'NULL':
                cols.append('curator_user_id')
                vals.append(user_id_val)
            cur.execute("INSERT INTO saving_applications (%s) VALUES (%s) RETURNING id" % (','.join(cols), ','.join(vals)))
            app_id = cur.fetchone()[0]
            app_no = 'ЗС-%06d' % app_id
            cur.execute("UPDATE saving_applications SET application_no='%s' WHERE id=%s" % (app_no, app_id))
            audit_log(cur, staff, 'create', 'saving_app', app_id, app_no, '', ip)
            conn.commit()
            return {'id': app_id, 'application_no': app_no}

        if action == 'update':
            app_id = int(body['id'])
            updates = []
            for f in SAVING_APP_FIELDS + ['status']:
                if f in body:
                    updates.append("%s=%s" % (f, _sav_sql_val(f, body[f])))
            if 'is_curator_personal' in body:
                updates.append("is_curator_personal=%s" % _sav_sql_val('is_curator_personal', body['is_curator_personal']))
            if updates:
                updates.append("updated_at=NOW()")
                cur.execute("UPDATE saving_applications SET %s WHERE id=%s" % (','.join(updates), app_id))
            audit_log(cur, staff, 'update', 'saving_app', app_id, '', '', ip)
            conn.commit()
            return {'success': True}

        if action == 'conclude':
            app_id = int(body['id'])
            cur.execute("SELECT * FROM saving_applications WHERE id=%s" % app_id)
            app = cur.fetchone()
            if not app:
                return {'error': 'Заявка не найдена'}
            row = dict(zip([d[0] for d in cur.description], app)) if not isinstance(app, dict) else app
            mid = row.get('member_id')
            if not mid:
                ln = (row.get('last_name') or '').strip()
                fn = (row.get('first_name') or '').strip()
                mn = (row.get('middle_name') or '').strip()
                if not ln:
                    return {'error': 'Для заключения договора укажите Фамилию вкладчика'}
                inn_v = (row.get('inn') or '').strip()
                ps = (row.get('passport_series') or '').strip()
                pn = (row.get('passport_number') or '').strip()
                phn = (row.get('phone') or '').strip()
                existing_mid = None
                if inn_v:
                    cur.execute("SELECT id FROM members WHERE inn='%s' LIMIT 1" % esc(inn_v))
                    r = cur.fetchone()
                    if r:
                        existing_mid = r[0]
                if not existing_mid and ps and pn:
                    cur.execute("SELECT id FROM members WHERE passport_series='%s' AND passport_number='%s' LIMIT 1" % (esc(ps), esc(pn)))
                    r = cur.fetchone()
                    if r:
                        existing_mid = r[0]
                if not existing_mid and phn and ln and fn:
                    cur.execute("SELECT id FROM members WHERE phone='%s' AND lower(last_name)=lower('%s') AND lower(first_name)=lower('%s') LIMIT 1" % (esc(phn), esc(ln), esc(fn)))
                    r = cur.fetchone()
                    if r:
                        existing_mid = r[0]
                if existing_mid:
                    mid = existing_mid
                    m_fields = ['last_name', 'first_name', 'middle_name', 'birth_date', 'birth_place',
                                'passport_series', 'passport_number', 'passport_dept_code',
                                'passport_issue_date', 'passport_issued_by', 'registration_address',
                                'phone', 'email', 'telegram', 'bank_bik', 'bank_account',
                                'marital_status', 'spouse_fio', 'spouse_phone',
                                'extra_phone', 'extra_contact_fio']
                    if inn_v:
                        m_fields.append('inn')
                    sets = []
                    for f in m_fields:
                        v = row.get(f)
                        if v is None or (isinstance(v, str) and not v.strip()):
                            continue
                        if f in ('birth_date', 'passport_issue_date'):
                            sets.append("%s=COALESCE(%s, '%s')" % (f, f, esc(str(v))))
                        else:
                            sets.append("%s=CASE WHEN COALESCE(NULLIF(TRIM(%s), ''), '') = '' THEN '%s' ELSE %s END" % (f, f, esc(str(v)), f))
                    if sets:
                        cur.execute("UPDATE members SET %s, updated_at=NOW() WHERE id=%s" % (','.join(sets), mid))
                else:
                    cur.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(member_no FROM '[0-9]+$') AS INTEGER)),0)+1 FROM members WHERE member_no ~ '[0-9]+$'")
                    mno = 'П-%06d' % (cur.fetchone()[0] or 1)
                    if not inn_v:
                        inn_v = ''
                    m_cols = ['member_no', 'member_type', 'status', 'last_name', 'first_name', 'middle_name', 'inn']
                    m_vals = ["'%s'" % mno, "'FL'", "'active'", "'%s'" % esc(ln), "'%s'" % esc(fn), "'%s'" % esc(mn), "'%s'" % esc(inn_v)]
                    optional = ['birth_date', 'birth_place', 'passport_series', 'passport_number',
                                'passport_dept_code', 'passport_issue_date', 'passport_issued_by',
                                'registration_address', 'phone', 'email', 'telegram',
                                'bank_bik', 'bank_account', 'marital_status', 'spouse_fio',
                                'spouse_phone', 'extra_phone', 'extra_contact_fio']
                    for f in optional:
                        v = row.get(f)
                        if v is None:
                            continue
                        if isinstance(v, str) and not v.strip():
                            continue
                        m_cols.append(f)
                        m_vals.append("'%s'" % esc(str(v)))
                    cur.execute("INSERT INTO members (%s) VALUES (%s) RETURNING id" % (','.join(m_cols), ','.join(m_vals)))
                    mid = cur.fetchone()[0]
                cur.execute("UPDATE saving_applications SET member_id=%s WHERE id=%s" % (mid, app_id))
            amt = float(row.get('amount') or 0)
            term = int(row.get('term_months') or 0)
            rt = float(row.get('rate') or 0)
            pt = row.get('payout_type') or 'monthly'
            org_id = row.get('org_id')
            if not amt or not term or not rt:
                return {'error': 'Для заключения договора заполните сумму, срок и ставку'}
            sd = date.today()
            cur.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(contract_no FROM '^([0-9]+)-') AS BIGINT)),0)+1 FROM savings WHERE contract_no ~ '^[0-9]+-'")
            nn = cur.fetchone()[0] or 1
            cn = '%s-%s' % (nn, sd.strftime('%d%m%Y'))
            schedule = calc_savings_schedule(amt, rt, term, sd, pt)
            ed = add_months(sd, term)
            cur.execute("INSERT INTO savings (contract_no,member_id,amount,rate,term_months,payout_type,start_date,end_date,current_balance,status,min_balance_pct,org_id) VALUES ('%s',%s,%s,%s,%s,'%s','%s','%s',0,'awaiting_funds',0,%s) RETURNING id" % (esc(cn), mid, amt, rt, term, pt, sd.isoformat(), ed.isoformat(), org_id if org_id else 'NULL'))
            sid = cur.fetchone()[0]
            for item in schedule:
                cur.execute("INSERT INTO savings_schedule (saving_id,period_no,period_start,period_end,interest_amount,cumulative_interest,balance_after) VALUES (%s,%s,'%s','%s',%s,%s,%s)" % (sid, item['period_no'], item['period_start'], item['period_end'], item['interest_amount'], item['cumulative_interest'], item['balance_after']))
            cur.execute("UPDATE saving_applications SET status='concluded', created_saving_id=%s, updated_at=NOW() WHERE id=%s" % (sid, app_id))
            audit_log(cur, staff, 'conclude', 'saving_app', app_id, '', 'Создан договор сбережений #%s (ожидает первый взнос)' % sid, ip)
            conn.commit()
            return {'success': True, 'saving_id': sid, 'contract_no': cn}

        if action == 'annul':
            app_id = int(body['id'])
            reason = body.get('reason', '')
            cur.execute("UPDATE saving_applications SET status='annulled', rejection_reason='%s', updated_at=NOW() WHERE id=%s" % (esc(reason), app_id))
            audit_log(cur, staff, 'annul', 'saving_app', app_id, '', reason, ip)
            conn.commit()
            return {'success': True}

    return {'error': 'Метод не поддерживается'}

def calc_agent_bonus(members_count):
    """Расчёт бонуса агента за количество пайщиков в месяц."""
    if members_count >= 20:
        return 20000
    elif members_count >= 10:
        return 10000
    elif members_count >= 5:
        return 5000
    return 0

def get_agent_session(params, headers, cur, body=None):
    """Проверка сессии агента по токену."""
    token = (headers or {}).get('X-Agent-Token') or (headers or {}).get('x-agent-token', '')
    if not token:
        token = params.get('token', '') or params.get('agent_token', '')
    if not token and body:
        token = body.get('token', '')
    if not token:
        return None
    cur.execute(
        "SELECT s.agent_id, a.name, a.login FROM agent_sessions s "
        "JOIN agents a ON a.id=s.agent_id "
        "WHERE s.token=%s AND s.expires_at > NOW() AND a.status='active'",
        (token,)
    )
    row = cur.fetchone()
    if not row:
        return None
    return {'agent_id': row[0], 'name': row[1], 'login': row[2]}

def handle_agent_auth(body, cur, conn, ip):
    """Авторизация агента в личном кабинете."""
    login = body.get('login', '').strip()
    password = body.get('password', '')
    if not login or not password:
        return {'_status': 400, 'error': 'Укажите логин и пароль'}
    cur.execute("SELECT id, name, password_hash, status FROM agents WHERE login='%s'" % esc(login))
    row = cur.fetchone()
    if not row:
        return {'_status': 400, 'error': 'Неверный логин или пароль'}
    agent_id, name, pw_hash, status = row
    if status != 'active':
        return {'_status': 400, 'error': 'Аккаунт заблокирован'}
    if not verify_password(password, pw_hash):
        return {'_status': 400, 'error': 'Неверный логин или пароль'}
    token = generate_token()
    expires = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
    cur.execute(
        "INSERT INTO agent_sessions (agent_id, token, expires_at) VALUES (%s, %s, %s)",
        (agent_id, token, expires)
    )
    conn.commit()
    return {'success': True, 'token': token, 'agent': {'id': agent_id, 'name': name, 'login': login}}

def handle_agents(method, params, body, cur, conn, staff, ip=''):
    """Управление агентами (только для admin/manager)."""
    if method == 'GET':
        agent_id = params.get('id')
        if agent_id:
            cur.execute(
                "SELECT a.id, a.name, a.phone, a.email, a.login, a.status, a.created_at, "
                "COUNT(DISTINCT al.id) FILTER (WHERE al.status='member') as members_count, "
                "COALESCE(SUM(ar.total_amount) FILTER (WHERE ar.status='paid'), 0) as total_paid "
                "FROM agents a "
                "LEFT JOIN agent_leads al ON al.agent_id=a.id "
                "LEFT JOIN agent_rewards ar ON ar.agent_id=a.id "
                "WHERE a.id=%s GROUP BY a.id" % int(agent_id)
            )
        else:
            cur.execute(
                "SELECT a.id, a.name, a.phone, a.email, a.login, a.status, a.created_at, "
                "COUNT(DISTINCT al.id) FILTER (WHERE al.status='member') as members_count, "
                "COALESCE(SUM(ar.total_amount) FILTER (WHERE ar.status='paid'), 0) as total_paid "
                "FROM agents a "
                "LEFT JOIN agent_leads al ON al.agent_id=a.id "
                "LEFT JOIN agent_rewards ar ON ar.agent_id=a.id "
                "GROUP BY a.id ORDER BY a.created_at DESC"
            )
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        if params.get('id'):
            if not rows:
                return None
            return {cols[i]: serialize(rows[0][i]) for i in range(len(cols))}
        return [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in rows]

    elif method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            name = body.get('name', '').strip()
            phone = body.get('phone', '').strip()
            email = body.get('email', '').strip()
            login = body.get('login', '').strip()
            password = body.get('password', '')
            if not name or not login or not password:
                return {'error': 'Укажите ФИО, логин и пароль'}
            if len(password) < 8:
                return {'error': 'Пароль должен содержать минимум 8 символов'}
            pw_hash = hash_password(password)
            cur.execute(
                "INSERT INTO agents (name, phone, email, login, password_hash) "
                "VALUES ('%s', '%s', '%s', '%s', '%s') RETURNING id" % (
                    esc(name), esc(phone), esc(email), esc(login), esc(pw_hash)
                )
            )
            agent_id = cur.fetchone()[0]
            audit_log(cur, staff, 'create', 'agent', agent_id, name, '', ip)
            conn.commit()
            return {'id': agent_id, 'name': name}

        elif action == 'update':
            agent_id = int(body.get('id', 0))
            fields = []
            for f in ('name', 'phone', 'email', 'login', 'status'):
                if f in body:
                    fields.append("%s='%s'" % (f, esc(str(body[f]))))
            if 'password' in body and body['password']:
                if len(body['password']) < 8:
                    return {'error': 'Пароль должен содержать минимум 8 символов'}
                fields.append("password_hash='%s'" % esc(hash_password(body['password'])))
            if not fields:
                return {'error': 'Нет данных для обновления'}
            cur.execute("UPDATE agents SET %s, updated_at=NOW() WHERE id=%s" % (', '.join(fields), agent_id))
            audit_log(cur, staff, 'update', 'agent', agent_id, '', ', '.join(fields), ip)
            conn.commit()
            return {'success': True}

        elif action == 'delete':
            agent_id = int(body.get('id', 0))
            cur.execute("UPDATE agents SET status='blocked', updated_at=NOW() WHERE id=%s" % agent_id)
            audit_log(cur, staff, 'block', 'agent', agent_id, '', '', ip)
            conn.commit()
            return {'success': True}

    return {'error': 'Метод не поддерживается'}

def handle_agent_leads(method, params, body, cur, conn, staff, ip=''):
    """Управление заявками агентов."""
    if method == 'GET':
        agent_id = params.get('agent_id')
        status = params.get('status')
        conditions = []
        if agent_id:
            conditions.append("al.agent_id=%s" % int(agent_id))
        if status:
            conditions.append("al.status='%s'" % esc(status))
        where = ('WHERE ' + ' AND '.join(conditions)) if conditions else ''
        cur.execute(
            "SELECT al.id, al.agent_id, a.name as agent_name, al.org_name, al.inn, "
            "al.phone, al.email, al.contact_name, al.comment, al.status, "
            "al.member_id, al.reject_reason, al.created_at, al.processed_at, "
            "al.updated_at "
            "FROM agent_leads al JOIN agents a ON a.id=al.agent_id %s ORDER BY al.created_at DESC" % where
        )
        cols = [d[0] for d in cur.description]
        return [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]

    elif method == 'POST':
        action = body.get('action', 'create')
        if action == 'create':
            agent_id = int(body.get('agent_id', 0))
            org_name = body.get('org_name', '').strip()
            inn = body.get('inn', '').strip()
            phone = body.get('phone', '').strip()
            email = body.get('email', '').strip()
            contact_name = body.get('contact_name', '').strip()
            comment = body.get('comment', '').strip()
            if not org_name or not inn:
                return {'error': 'Укажите наименование и ИНН'}
            cur.execute(
                "INSERT INTO agent_leads (agent_id, org_name, inn, phone, email, contact_name, comment) "
                "VALUES (%s, '%s', '%s', '%s', '%s', '%s', '%s') RETURNING id" % (
                    agent_id, esc(org_name), esc(inn), esc(phone), esc(email), esc(contact_name), esc(comment)
                )
            )
            lead_id = cur.fetchone()[0]
            audit_log(cur, staff, 'create', 'agent_lead', lead_id, org_name, 'agent_id: %s' % agent_id, ip)
            conn.commit()
            return {'id': lead_id}

        elif action == 'process':
            lead_id = int(body.get('id', 0))
            status = body.get('status', '')
            if status not in ('processing', 'member', 'rejected'):
                return {'error': 'Недопустимый статус'}
            member_id = body.get('member_id')
            reject_reason = body.get('reject_reason', '')
            if status == 'member' and not member_id:
                return {'error': 'Укажите ID пайщика'}
            cur.execute("SELECT agent_id, org_name FROM agent_leads WHERE id=%s" % lead_id)
            lead_row = cur.fetchone()
            if not lead_row:
                return {'error': 'Заявка не найдена'}
            agent_id, org_name = lead_row
            mid_clause = ('member_id=%s, ' % int(member_id)) if member_id else ''
            rr_clause = ("reject_reason='%s', " % esc(reject_reason)) if reject_reason else ''
            cur.execute(
                "UPDATE agent_leads SET status='%s', %s%s"
                "processed_by_user_id=%s, processed_at=NOW(), updated_at=NOW() WHERE id=%s" % (
                    esc(status), mid_clause, rr_clause,
                    staff['user_id'] if staff else 'NULL', lead_id
                )
            )
            if status == 'member' and member_id:
                reward_month = date.today().replace(day=1)
                cur.execute(
                    "SELECT COUNT(*) FROM agent_leads "
                    "WHERE agent_id=%s AND status='member' "
                    "AND DATE_TRUNC('month', processed_at)=DATE_TRUNC('month', NOW())" % agent_id
                )
                month_count = cur.fetchone()[0]
                base = 5000
                bonus = calc_agent_bonus(month_count)
                total = base + (bonus if month_count in (5, 10, 20) else 0)
                cur.execute(
                    "INSERT INTO agent_rewards (agent_id, lead_id, member_id, reward_month, base_amount, bonus_amount, total_amount) "
                    "VALUES (%s, %s, %s, '%s', %s, %s, %s) RETURNING id" % (
                        agent_id, lead_id, int(member_id),
                        reward_month.isoformat(), base, bonus if month_count in (5, 10, 20) else 0, total
                    )
                )
                reward_id = cur.fetchone()[0]
                audit_log(cur, staff, 'create', 'agent_reward', reward_id,
                          'agent_id:%s lead_id:%s' % (agent_id, lead_id),
                          'total:%s' % total, ip)
            audit_log(cur, staff, 'update', 'agent_lead', lead_id, org_name, 'status->%s' % status, ip)
            conn.commit()
            return {'success': True}

    return {'error': 'Метод не поддерживается'}

def handle_agent_rewards(method, params, body, cur, conn, staff, ip=''):
    """Управление вознаграждениями агентов."""
    if method == 'GET':
        agent_id = params.get('agent_id')
        reward_month = params.get('month')
        conditions = []
        if agent_id:
            conditions.append("ar.agent_id=%s" % int(agent_id))
        if reward_month:
            conditions.append("ar.reward_month='%s'" % esc(reward_month))
        where = ('WHERE ' + ' AND '.join(conditions)) if conditions else ''
        cur.execute(
            "SELECT ar.id, ar.agent_id, a.name as agent_name, ar.lead_id, ar.member_id, "
            "ar.reward_month, ar.base_amount, ar.bonus_amount, ar.total_amount, "
            "ar.status, ar.paid_at, ar.note, ar.created_at, "
            "al.org_name as lead_org_name "
            "FROM agent_rewards ar "
            "JOIN agents a ON a.id=ar.agent_id "
            "LEFT JOIN agent_leads al ON al.id=ar.lead_id "
            "%s ORDER BY ar.reward_month DESC, ar.created_at DESC" % where
        )
        cols = [d[0] for d in cur.description]
        return [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]

    elif method == 'POST':
        action = body.get('action', '')
        if action == 'mark_paid':
            reward_id = int(body.get('id', 0))
            note = body.get('note', '')
            cur.execute(
                "UPDATE agent_rewards SET status='paid', paid_at=NOW(), note='%s' WHERE id=%s" % (esc(note), reward_id)
            )
            audit_log(cur, staff, 'update', 'agent_reward', reward_id, '', 'status->paid', ip)
            conn.commit()
            return {'success': True}

        elif action == 'month_report':
            agent_id = int(body.get('agent_id', 0))
            month = body.get('month', date.today().replace(day=1).isoformat())
            cur.execute(
                "SELECT ar.id, ar.lead_id, ar.member_id, ar.base_amount, ar.bonus_amount, "
                "ar.total_amount, ar.status, ar.paid_at, al.org_name, al.inn "
                "FROM agent_rewards ar "
                "LEFT JOIN agent_leads al ON al.id=ar.lead_id "
                "WHERE ar.agent_id=%s AND ar.reward_month='%s' "
                "ORDER BY ar.created_at" % (agent_id, esc(month))
            )
            cols = [d[0] for d in cur.description]
            rows = [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]
            total_base = sum(float(r['base_amount']) for r in rows)
            total_bonus = sum(float(r['bonus_amount']) for r in rows)
            total = sum(float(r['total_amount']) for r in rows)
            return {
                'rows': rows,
                'members_count': len(rows),
                'total_base': total_base,
                'total_bonus': total_bonus,
                'total': total
            }

    return {'error': 'Метод не поддерживается'}

def handle_agent_cabinet(method, params, body, ev_headers, cur, conn):
    """Личный кабинет агента."""
    agent = get_agent_session(params, ev_headers, cur, body)
    action = body.get('action') or params.get('action', '')

    if action == 'login':
        return handle_agent_auth(body, cur, conn, '')

    if not agent:
        return {'_status': 401, 'error': 'Требуется авторизация агента'}

    agent_id = agent['agent_id']

    if action == 'profile':
        cur.execute("SELECT id, name, phone, email, login, status, created_at FROM agents WHERE id=%s" % agent_id)
        cols = [d[0] for d in cur.description]
        row = cur.fetchone()
        return {cols[i]: serialize(row[i]) for i in range(len(cols))} if row else None

    elif action == 'my_leads' or method == 'GET':
        status = params.get('status') or body.get('status')
        cond = "WHERE al.agent_id=%s" % agent_id
        if status:
            cond += " AND al.status='%s'" % esc(status)
        cur.execute(
            "SELECT al.id, al.org_name, al.inn, al.phone, al.email, al.contact_name, "
            "al.comment, al.status, al.reject_reason, al.created_at, al.updated_at "
            "FROM agent_leads al %s ORDER BY al.created_at DESC" % cond
        )
        cols = [d[0] for d in cur.description]
        return [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]

    elif action == 'create_lead':
        org_name = body.get('org_name', '').strip()
        inn = body.get('inn', '').strip()
        phone = body.get('phone', '').strip()
        email = body.get('email', '').strip()
        contact_name = body.get('contact_name', '').strip()
        comment = body.get('comment', '').strip()
        if not org_name or not inn:
            return {'error': 'Укажите наименование и ИНН'}
        cur.execute(
            "INSERT INTO agent_leads (agent_id, org_name, inn, phone, email, contact_name, comment) "
            "VALUES (%s, '%s', '%s', '%s', '%s', '%s', '%s') RETURNING id" % (
                agent_id, esc(org_name), esc(inn), esc(phone), esc(email), esc(contact_name), esc(comment)
            )
        )
        lead_id = cur.fetchone()[0]
        conn.commit()
        return {'id': lead_id, 'success': True}

    elif action == 'month_report':
        month = body.get('month') or params.get('month') or date.today().replace(day=1).isoformat()
        cur.execute(
            "SELECT ar.id, ar.base_amount, ar.bonus_amount, ar.total_amount, "
            "ar.status, ar.paid_at, al.org_name, al.inn, ar.reward_month "
            "FROM agent_rewards ar "
            "LEFT JOIN agent_leads al ON al.id=ar.lead_id "
            "WHERE ar.agent_id=%s AND ar.reward_month='%s' "
            "ORDER BY ar.created_at" % (agent_id, esc(month))
        )
        cols = [d[0] for d in cur.description]
        rows = [{cols[i]: serialize(r[i]) for i in range(len(cols))} for r in cur.fetchall()]
        total = sum(float(r['total_amount']) for r in rows)
        total_bonus = sum(float(r['bonus_amount']) for r in rows)
        cur.execute(
            "SELECT DATE_TRUNC('month', processed_at) as m, COUNT(*) as cnt "
            "FROM agent_leads WHERE agent_id=%s AND status='member' "
            "AND processed_at IS NOT NULL "
            "GROUP BY m ORDER BY m DESC LIMIT 12" % agent_id
        )
        history = [{'month': r[0].isoformat() if r[0] else None, 'count': r[1]} for r in cur.fetchall()]
        return {
            'rows': rows,
            'members_count': len(rows),
            'total': total,
            'total_bonus': total_bonus,
            'history': history
        }

    elif action == 'stats':
        cur.execute(
            "SELECT COUNT(*) as total, "
            "COUNT(*) FILTER (WHERE status='new') as new_count, "
            "COUNT(*) FILTER (WHERE status='processing') as processing_count, "
            "COUNT(*) FILTER (WHERE status='member') as member_count, "
            "COUNT(*) FILTER (WHERE status='rejected') as rejected_count "
            "FROM agent_leads WHERE agent_id=%s" % agent_id
        )
        row = cur.fetchone()
        cur.execute(
            "SELECT COALESCE(SUM(total_amount),0) as total_earned, "
            "COALESCE(SUM(total_amount) FILTER (WHERE status='pending'),0) as pending_amount "
            "FROM agent_rewards WHERE agent_id=%s" % agent_id
        )
        rrow = cur.fetchone()
        return {
            'total_leads': row[0], 'new': row[1], 'processing': row[2],
            'members': row[3], 'rejected': row[4],
            'total_earned': float(rrow[0]),
            'pending_amount': float(rrow[1])
        }

    return {'error': 'Неизвестное действие'}


def handle_nbki(method, params, body, staff, cur, conn):
    """Historical NBKI imports and contract reconciliation."""
    action = params.get('action') or body.get('action', 'summary')
    if staff.get('role') != 'admin' and not (staff.get('role') == 'manager' and action == 'manual_contract_fields'):
        return {'_status': 403, 'error': 'Раздел НБКИ доступен только администратору'}
    try:
        requested_org = params.get("org_id", body.get("org_id"))
        org_id = resolve_source_org_id(cur, requested_org) if requested_org is not None else resolve_source_org_id(cur)
    except ValueError as exc:
        return {'_status': 409, 'error': str(exc)}
    if action.startswith('exchange_'):
        try:
            from nbki_exchange import admin
        except ImportError:
            from backend.nbki_exchange import admin
        try:
            return admin(cur, conn, org_id, method, dict(body, action=action), staff.get('user_id'))
        except (ValueError, TypeError, KeyError, binascii.Error) as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:1000]}
    if action == 'manual_contract_fields':
        loan_id = body.get('loan_id') or params.get('loan_id')
        if not loan_id:
            return {'_status': 400, 'error': 'loan_id обязателен'}
        cur.execute("SELECT id FROM loans WHERE id=%s AND org_id=%s", (loan_id, org_id))
        loan_row = cur.fetchone()
        if not loan_row:
            return {'_status': 404, 'error': 'Договор не найден'}
        if method == 'GET':
            cur.execute("SELECT loan_uid,deal_code,kind_code,purpose_code,note,updated_at FROM loan_bki_fields WHERE loan_id=%s AND org_id=%s", (loan_id, org_id))
            row = cur.fetchone()
            keys = ('loan_uid','deal_code','kind_code','purpose_code','note','updated_at')
            result = dict(zip(keys, (serialize(value) for value in row))) if row else {}
            return result
        if method != 'PUT':
            return {'_status': 405, 'error': 'Неверный метод'}
        keys = ('deal_code','kind_code','purpose_code','note')
        values = [body.get(key) or None for key in keys]
        cur.execute("""INSERT INTO loan_bki_fields
            (loan_id,org_id,deal_code,kind_code,purpose_code,note,updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,NOW())
            ON CONFLICT (loan_id) DO UPDATE SET org_id=EXCLUDED.org_id,deal_code=EXCLUDED.deal_code,
            kind_code=EXCLUDED.kind_code,purpose_code=EXCLUDED.purpose_code,
            note=EXCLUDED.note,updated_at=NOW()""", (loan_id,org_id,*values))
        audit_log(cur, staff, 'update', 'loan_bki_fields', loan_id, '', '', '')
        conn.commit()
        return {'success': True}
    if action == 'outbox':
        return {'rows': list_drafts(cur, org_id)}
    if action == 'change_candidates':
        return list_change_candidates(cur, org_id)
    if action == 'readiness_report':
        return readiness_report(cur, org_id)
    if action == 'reconciliation_report':
        return reconciliation_report(cur, org_id)
    if action == 'payment_candidates':
        return list_payment_candidates(cur, org_id)
    if action == 'crm_events':
        try:
            return list_crm_events(cur, org_id, date_from=params.get('date_from'),
                                   date_to=params.get('date_to'))
        except ValueError as exc:
            return {'_status': 400, 'error': str(exc)}
    if action == 'collateral_readiness':
        return collateral_readiness(cur, org_id)
    if action == 'crm_event_facts':
        try:
            return payment_event_facts(cur, org_id, int(params.get('event_id')))
        except (ValueError, TypeError) as exc:
            return {'_status': 400, 'error': str(exc)[:180]}
    if action == 'event23_xml':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            try:
                from nbki_exchange import reserved
            except ImportError:
                from backend.nbki_exchange import reserved
            reserved(cur, org_id, [int(body.get('event_id'))])
            return build_event23_xml(cur, org_id, int(body.get('event_id')))
        except (ValueError, TypeError) as exc:
            return {'_status': 422, 'error': str(exc)[:300]}
    if action == 'event23_batch_xml':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            try:
                from nbki_exchange import reserved
            except ImportError:
                from backend.nbki_exchange import reserved
            reserved(cur, org_id, body.get('event_ids') or [])
            return build_event23_batch_xml(cur, org_id, body.get('event_ids') or [])
        except (ValueError, TypeError) as exc:
            return {'_status': 422, 'error': str(exc)[:500]}
    if action == 'sync_1c_facts':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            cur.execute('SELECT id FROM nbki_event_sources WHERE org_id=%s ORDER BY last_event_time DESC,id DESC LIMIT 1', (org_id,))
            source = cur.fetchone()
            if not source:
                raise ValueError('Сначала загрузите отчет событий 1С')
            result = sync_1c_facts(cur, org_id, source[0], apply=True)
            conn.commit()
            return result
        except ValueError as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:180]}
    if action == 'create_drafts_all':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            result = create_all_drafts(cur, org_id, staff.get('id'))
            conn.commit()
            return result
        except ValueError as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:180]}
    if action in ('inspect_loan', 'create_draft'):
        if action == 'create_draft' and method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            loan_id = int(body.get('loan_id') if method == 'POST' else params.get('loan_id'))
            if loan_id <= 0:
                raise ValueError('Неверный идентификатор договора')
            if action == 'inspect_loan':
                inspected = inspect_loan(cur, org_id, loan_id)
                return {**{key: inspected[key] for key in ('loan_id', 'contract_no', 'uid', 'checks', 'readiness')},
                        'historical_context': historical_context(cur, org_id, inspected['uid'])}
            result = create_draft(cur, org_id, loan_id, staff.get('id'))
            conn.commit()
            return result
        except (ValueError, TypeError) as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:180]}
    if action == 'export_registry':
        status = params.get('status', 'review')
        if status not in ('review', 'not_in_crm', 'missing_uid', 'readiness', 'reconciliation'):
            return {'_status': 400, 'error': 'Неверный статус выгрузки'}
        content = (make_1c_reconciliation_xlsx(reconciliation_report(cur, org_id)) if status == 'reconciliation'
                   else make_missing_uid_xlsx(cur, org_id) if status == 'missing_uid'
                   else make_readiness_xlsx(readiness_report(cur, org_id)) if status == 'readiness'
                   else make_registry_xlsx(cur, org_id, status))
        return {'file_name': f'nbki_{status}_{date.today().isoformat()}.xlsx',
                'content_base64': base64.b64encode(content).decode('ascii')}
    if action == 'import_events':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            packed = base64.b64decode(body.get('mxl_gzip_base64', ''), validate=True)
            if len(packed) > 4 * 1024 * 1024:
                raise ValueError('Сжатый MXL превышает 4 МБ')
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = decoder.decompress(packed, 20 * 1024 * 1024 + 1)
            if len(raw) > 20 * 1024 * 1024 or not decoder.eof or decoder.unused_data:
                raise ValueError('MXL превышает 20 МБ или поврежден')
            result = import_mxl(conn, raw, str(body.get('file_name', 'events.mxl')), org_id=org_id)
            result['facts_sync'] = sync_1c_facts(cur, org_id, result['source_id'], apply=True)
            conn.commit()
            return {'success': True, **result}
        except (ValueError, TypeError, zlib.error, binascii.Error) as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:180]}
    if action == 'import':
        if method != 'POST':
            return {'_status': 405, 'error': 'Неверный метод'}
        try:
            xml_items = body.get('xml_gzip_base64') or []
            receipt_items = body.get('receipt_zip_base64') or []
            if not isinstance(xml_items, list) or len(xml_items) > 10:
                raise ValueError('Можно загрузить не более 10 XML-файлов')
            if not isinstance(receipt_items, list) or len(receipt_items) > 20:
                raise ValueError('Слишком много квитанций')
            if not xml_items and not receipt_items:
                raise ValueError('Выберите отправленный XML или квитанцию')
            xml_payloads = []
            for item in xml_items:
                packed = base64.b64decode(item, validate=True)
                if len(packed) > 2 * 1024 * 1024:
                    raise ValueError('Сжатый XML превышает 2 МБ')
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                raw = decoder.decompress(packed, 25 * 1024 * 1024 + 1)
                if len(raw) > 25 * 1024 * 1024 or not decoder.eof or decoder.unused_data:
                    raise ValueError('XML превышает 25 МБ или поврежден')
                xml_payloads.append(raw)
            receipts = []
            for item in receipt_items:
                raw = base64.b64decode(item, validate=True)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError('Квитанция превышает 2 МБ')
                receipts.append(raw)
            if __package__:
                from backend.nbki_delivery import import_delivery_payloads
            else:
                from nbki_delivery import import_delivery_payloads
            result = import_delivery_payloads(conn, xml_payloads, receipts, org_id)
            conn.commit()
            return {'success': True, **result}
        except (ValueError, TypeError, zlib.error, binascii.Error) as exc:
            conn.rollback()
            return {'_status': 400, 'error': str(exc)[:180]}
    if action == 'summary':
        cur.execute("""SELECT COUNT(*),
            COUNT(*) FILTER (WHERE match_status='matched'),
            COUNT(*) FILTER (WHERE match_status='review'),
            COUNT(*) FILTER (WHERE match_status='not_in_crm'),
            COUNT(*) FILTER (WHERE reported_accepted),
            COUNT(*) FILTER (WHERE reported_accepted AND match_status='matched'),
            COUNT(*) FILTER (WHERE deal_role='guarantor')
            FROM nbki_deals WHERE org_id=%s""", (org_id,))
        row = cur.fetchone()
        cur.execute("""SELECT f.reg_number, f.schema_version, f.document_time, f.subjects_count,
            f.events_count, f.receipt_status, f.events_accepted, f.events_rejected,
            f.receipt_signature_verified, f.acceptance_basis,
            (SELECT json_agg(json_build_object(
                'receipt_kind', e.receipt_kind, 'error_code', e.error_code,
                'error_message', e.error_message, 'uid', e.uid,
                'event_name', e.event_name, 'block_name', e.block_name,
                'field_name', e.field_name, 'field_value', e.field_value
             ) ORDER BY e.id) FROM nbki_receipt_errors e WHERE e.source_file_id=f.id) AS errors
            FROM nbki_source_files f
            WHERE f.org_id=%s AND f.archived_at IS NULL ORDER BY f.document_time DESC""", (org_id,))
        files = []
        for item in cur.fetchall():
            *values, errors = item
            file_row = dict(zip(('reg_number', 'schema_version', 'document_time', 'subjects_count',
                           'events_count', 'receipt_status', 'events_accepted', 'events_rejected',
                           'receipt_signature_verified', 'acceptance_basis'), (serialize(v) for v in values)))
            file_row['errors'] = errors or []
            files.append(file_row)
        cur.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE role='borrower'),
            COUNT(*) FILTER (WHERE role='guarantor'),
            COUNT(*) FILTER (WHERE role='borrower' AND match_status='matched'),
            COUNT(*) FILTER (WHERE role='borrower' AND match_status='review'),
            COUNT(*) FILTER (WHERE role='borrower' AND match_status='not_in_crm')
            FROM nbki_event_deals WHERE org_id=%s""", (org_id,))
        event_counts = cur.fetchone()
        cur.execute("""SELECT COALESCE(SUM(row_count),0), COUNT(*) FROM nbki_event_sources
                       WHERE org_id=%s""", (org_id,))
        event_rows, event_files = cur.fetchone()
        return {'total': row[0], 'matched': row[1], 'review': row[2],
                'not_in_crm': row[3], 'reported_accepted': row[4],
                'accepted_and_matched': row[5], 'guarantors': row[6], 'files': files,
                'event_uids': event_counts[0], 'event_borrower_uids': event_counts[1],
                'event_guarantor_uids': event_counts[2], 'event_matched': event_counts[3],
                'event_review': event_counts[4], 'event_not_in_crm': event_counts[5],
                'event_rows': event_rows, 'event_files': event_files}
    if action == 'event_deals':
        status = params.get('status', 'all')
        if status not in ('all', 'matched', 'review', 'not_in_crm', 'guarantor'):
            return {'_status': 400, 'error': 'Неверный статус'}
        limit = min(max(int(params.get('limit', 100)), 1), 200)
        offset = max(int(params.get('offset', 0)), 0)
        where = 'org_id=%s'
        values = [org_id]
        if status != 'all':
            where += ' AND match_status=%s'
            values.append(status)
        cur.execute('SELECT COUNT(*) FROM nbki_event_deals WHERE ' + where, values)
        total = cur.fetchone()[0]
        cur.execute("""SELECT uid,contract_no,nbki_contract_no,role,subject_name,
            deal_date,original_amount,loan_id,match_status,match_reason,
            first_event_time,last_event_time FROM nbki_event_deals WHERE """ + where +
            ' ORDER BY match_status,contract_no LIMIT %s OFFSET %s', values + [limit, offset])
        columns = ('uid','contract_no','nbki_contract_no','role','subject_name',
                   'deal_date','original_amount','loan_id','match_status','match_reason',
                   'first_event_time','last_event_time')
        return {'total': total, 'rows': [dict(zip(columns, (serialize(v) for v in item))) for item in cur.fetchall()]}
    if action == 'deals':
        status = params.get('status', 'all')
        if status not in ('all', 'matched', 'review', 'not_in_crm', 'unmatched', 'guarantor'):
            return {'error': 'Неверный статус'}
        limit = min(max(int(params.get('limit', 100)), 1), 200)
        offset = max(int(params.get('offset', 0)), 0)
        where = 'd.org_id=%s'
        values = [org_id]
        if status != 'all':
            where += ' AND d.match_status=%s'
            values.append(status)
        cur.execute('SELECT COUNT(*) FROM nbki_deals d WHERE ' + where, values)
        total = cur.fetchone()[0]
        cur.execute("""SELECT d.id, d.contract_no, d.uid, d.subject_type, d.deal_role, d.subject_name,
            d.deal_date, d.original_amount, d.loan_id, d.match_status, d.match_reason,
            d.reported_accepted, d.last_event_time, f.reg_number AS accepted_file
            FROM nbki_deals d LEFT JOIN nbki_source_files f ON f.id=d.accepted_file_id
            WHERE """ + where + " ORDER BY d.match_status, d.contract_no LIMIT %s OFFSET %s",
            values + [limit, offset])
        columns = ('id', 'contract_no', 'uid', 'subject_type', 'deal_role', 'subject_name', 'deal_date',
                   'original_amount', 'loan_id', 'match_status', 'match_reason',
                   'reported_accepted', 'last_event_time', 'accepted_file')
        rows = [dict(zip(columns, (serialize(v) for v in item))) for item in cur.fetchall()]
        return {'total': total, 'rows': rows}
    return {'error': 'Неизвестное действие'}


def handle_bki_fields(method, params, body, staff, cur, conn, ip=''):
    """Store one shared set of credit-information codes per loan."""
    if staff.get('role') not in ('admin', 'manager'):
        return {'_status': 403, 'error': 'Недостаточно прав'}
    loan_id = params.get('loan_id') or body.get('loan_id')
    if not loan_id:
        return {'_status': 400, 'error': 'loan_id обязателен'}
    try:
        cur.execute('SELECT org_id FROM loans WHERE id=%s', (loan_id,))
        owner = cur.fetchone()
        if not owner: raise ValueError('Договор не найден')
        org_id = owner[0]
    except ValueError as exc:
        return {'_status': 409, 'error': str(exc)}
    cur.execute("SELECT id,contract_no FROM loans WHERE id=%s AND org_id=%s", (loan_id, org_id))
    loan_row = cur.fetchone()
    if not loan_row:
        return {'_status': 404, 'error': 'Договор не найден'}
    if method == 'GET':
        cur.execute("""SELECT loan_uid,deal_code,kind_code,purpose_code,note,updated_at FROM loan_bki_fields
            WHERE loan_id=%s AND org_id=%s""", (loan_id,org_id))
        row = cur.fetchone()
        if not row: row = (None, None, None, None, None, None)
        uid, uid_basis = authoritative_borrower_uid(
            cur, org_id, loan_id, loan_row[1], row[0])
        row = (uid, *row[1:])
        keys = ('loan_uid','deal_code','kind_code','purpose_code','note','updated_at')
        return dict(zip(keys, (serialize(value) for value in row)))
    if method != 'PUT':
        return {'_status': 405, 'error': 'Неверный метод'}
    imported_uid, _uid_basis = authoritative_borrower_uid(
        cur, org_id, loan_id, loan_row[1], None)
    loan_uid = imported_uid or (body.get('loan_uid') or '').strip() or None
    if loan_uid and len(loan_uid) > 100:
        return {'_status': 400, 'error': 'УИД займа не должен превышать 100 символов'}
    keys = ('deal_code','kind_code','purpose_code','note')
    values = [body.get(key) or None for key in keys]
    cur.execute("""INSERT INTO loan_bki_fields
        (loan_id,org_id,deal_code,kind_code,purpose_code,note,loan_uid,updated_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,NOW())
        ON CONFLICT (loan_id) DO UPDATE SET org_id=EXCLUDED.org_id,
        deal_code=EXCLUDED.deal_code,kind_code=EXCLUDED.kind_code,purpose_code=EXCLUDED.purpose_code,
        note=EXCLUDED.note,loan_uid=EXCLUDED.loan_uid,updated_at=NOW()""", (loan_id,org_id,*values,loan_uid))
    audit_log(cur, staff, 'update', 'loan_bki_fields', loan_id, '', '', ip)
    conn.commit()
    return {'success': True}


def handler(event, context):
    """API ERP: пайщики, займы, сбережения, паи, ЛК, авторизация, банк v4"""
    if event.get('httpMethod') == 'OPTIONS':
        return {'statusCode': 200, 'headers': {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS', 'Access-Control-Allow-Headers': 'Content-Type, X-Auth-Token, X-Api-Key', 'Access-Control-Max-Age': '86400'}, 'body': ''}

    headers = {'Access-Control-Allow-Origin': '*', 'Content-Type': 'application/json'}
    method = event.get('httpMethod', 'GET')
    params = event.get('queryStringParameters') or {}
    body = json.loads(event.get('body', '{}')) if event.get('body') else {}
    ev_headers = event.get('headers') or {}

    entity = params.get('entity') or body.get('entity', 'dashboard')

    src_ip = (event.get('requestContext') or {}).get('identity', {}).get('sourceIp', '')

    conn = get_conn()
    cur = conn.cursor()

    try:
        staff = None
        if entity in PROTECTED_ENTITIES:
            staff = get_staff_session(params, ev_headers, cur)
            if not staff:
                return {'statusCode': 401, 'headers': headers, 'body': json.dumps({'error': 'Требуется авторизация'})}
        elif entity in ('push', 'notifications'):
            staff = get_staff_session(params, ev_headers, cur)

        # Lawyers can only access the scoped workspace, never accounting/admin endpoints.
        session_staff = staff or get_staff_session(params, ev_headers, cur)
        if session_staff and session_staff.get('role') == 'lawyer' and entity not in ('collections','staff_auth'):
            return {'statusCode': 403, 'headers': headers, 'body': json.dumps({'error': 'Доступ юриста ограничен разделом взыскания'})}

        if entity == 'collections':
            try:
                try:
                    from collections_api import handle as collection_handle
                except ImportError:
                    from backend.collections_api import handle as collection_handle
                result = collection_handle(method, params, body, staff, cur, conn)
            except PermissionError as exc:
                conn.rollback(); result = {'_status':403,'error':str(exc)}
            except (ValueError, TypeError, KeyError, binascii.Error) as exc:
                conn.rollback(); result = {'_status':400,'error':str(exc)}
        elif entity in ('okb','okb_agent'):
            try:
                try:
                    from okb_exchange import admin as okb_admin, agent as okb_agent
                except ImportError:
                    from backend.okb_exchange import admin as okb_admin, agent as okb_agent
                if entity == 'okb_agent':
                    result = okb_agent(cur,conn,ev_headers.get('x-okb-agent-key') or ev_headers.get('X-Okb-Agent-Key'),method,body)
                elif staff.get('role') != 'admin':
                    result = {'_status':403,'error':'Раздел ОКБ доступен только администратору'}
                else:
                    result = okb_admin(cur,conn,resolve_source_org_id(cur),method,dict(params,**body),staff.get('user_id'))
            except PermissionError as exc:
                conn.rollback(); result = {'_status':401,'error':str(exc)}
            except (ValueError,TypeError,KeyError,binascii.Error) as exc:
                conn.rollback(); result = {'_status':400,'error':str(exc)[:1000]}
        elif entity == 'nbki_agent':
            try:
                from nbki_exchange import agent
            except ImportError:
                from backend.nbki_exchange import agent
            try:
                result = agent(cur, conn, ev_headers.get('x-nbki-agent-key') or ev_headers.get('X-Nbki-Agent-Key'), method, body)
            except PermissionError as exc:
                conn.rollback()
                result = {'_status': 401, 'error': str(exc)}
            except (ValueError, TypeError, KeyError, binascii.Error) as exc:
                conn.rollback()
                result = {'_status': 400, 'error': str(exc)[:1000]}
        elif entity == 'dashboard':
            result = handle_dashboard(cur, params)
        elif entity == 'members':
            result = handle_members(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'member_checks':
            result = handle_member_checks(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'podft':
            result = handle_podft(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'member_orgs':
            result = handle_member_orgs(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'loans':
            result = handle_loans(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'loan_collateral':
            result = handle_loan_collateral(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'savings':
            result = handle_savings(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'shares':
            result = handle_shares(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'loan_applications':
            result = handle_loan_applications(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'saving_applications':
            result = handle_saving_applications(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'export':
            result = handle_export(params, cur)
        elif entity == 'users':
            result = handle_users(method, params, body, staff, cur, conn)
        elif entity == 'audit':
            result = handle_audit(params, staff, cur)
        elif entity == 'org_settings':
            result = handle_org_settings(method, body, staff, cur, conn)
        elif entity == 'organizations':
            result = handle_organizations(method, params, body, staff, cur, conn, src_ip)
        elif entity == 'public_orgs':
            result = query_rows(cur, "SELECT name, short_name, inn FROM organizations WHERE is_active=true ORDER BY name")
        elif entity == 'staff_auth':
            result = handle_staff_auth(body, cur, conn, src_ip)
        elif entity == 'auth':
            result = handle_auth(method, body, cur, conn, src_ip)
        elif entity == 'cabinet':
            result = handle_cabinet(method, params, body, ev_headers, cur, conn)
        elif entity == 'push':
            result = handle_push(method, params, body, staff, cur, conn, src_ip)
        elif entity == 'notifications':
            result = handle_notifications(method, params, body, staff, cur, conn)
        elif entity == 'telegram_bot':
            result = handle_telegram_bot(method, body, cur, conn)
        elif entity == 'max_bot':
            result = handle_max_bot(method, body, cur, conn)
        elif entity == 'chat':
            result = handle_chat(method, params, body, ev_headers, cur, conn)
        elif entity == 'dadata':
            result = handle_dadata(body)
        elif entity == 'sber_test':
            result = handle_sber_test(params, body)
        elif entity == 'api_keys':
            result = handle_api_keys(method, params, body, staff, cur, conn)
        elif entity == 'integration_secrets':
            result = handle_integration_secrets(method, body, staff, cur, conn)
        elif entity == 'nbki':
            result = handle_nbki(method, params, body, staff, cur, conn)
        elif entity == 'bki_fields':
            result = handle_bki_fields(method, params, body, staff, cur, conn, src_ip)
        elif entity == 'external':
            result = handle_external(method, params, body, ev_headers, cur, conn, src_ip)
        elif entity == 'agents':
            result = handle_agents(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'agent_leads':
            result = handle_agent_leads(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'agent_rewards':
            result = handle_agent_rewards(method, params, body, cur, conn, staff, src_ip)
        elif entity == 'agent_cabinet':
            result = handle_agent_cabinet(method, params, body, ev_headers, cur, conn)
        elif entity == 'agent_auth':
            result = handle_agent_auth(body, cur, conn, src_ip)
        else:
            return {'statusCode': 400, 'headers': headers, 'body': json.dumps({'error': 'Unknown entity: %s' % entity})}

        if isinstance(result, dict) and '_status' in result:
            st = result.pop('_status')
            return {'statusCode': st, 'headers': headers, 'body': json.dumps(result)}

        if result is None:
            return {'statusCode': 404, 'headers': headers, 'body': json.dumps({'error': 'Не найдено'})}

        if isinstance(result, dict) and 'error' in result:
            return {'statusCode': 400, 'headers': headers, 'body': json.dumps(result)}

        code = 201 if method == 'POST' else 200
        return {'statusCode': code, 'headers': headers, 'body': json.dumps(result)}
    except Exception as e:
        conn.rollback()
        msg = humanize_db_error(e)
        return {'statusCode': 500, 'headers': headers, 'body': json.dumps({'error': msg})}
    finally:
        cur.close()
        conn.close()
