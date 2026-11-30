"""Audited correction authorized by owner: Pilosyan, October and November 2026.

Dry run by default; --apply requires the state hash printed by a reviewed dry run.
Retains received XML/receipts and accepted events. Rebuilds only unsent evidence.
"""
import argparse
import copy
import hashlib
import json
import os
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import psycopg2
from psycopg2.extras import Json, RealDictCursor
from backend.loan_payment_engine import money
from backend.nbki_lifecycle import checksum, facts_from_snapshot, debt_evidence
from backend.nbki_payment_posting_snapshot import capture_loan_state

KEY = 'loan34-oct-nov2026-scheduled-interest-v1'
PIDS = (2644, 3089)
EIDS = (1048, 1049, 1244, 1245)


def canonical(value):
    return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def check(ok, message):
    if not ok:
        raise ValueError(message)


def capture(cur):
    data = {}
    for key, table, where, order in (
        ('loan','loans','id=34','id'),
        ('payments','loan_payments','loan_id=34','payment_date,id'),
        ('schedule','loan_schedule','loan_id=34','payment_no,id'),
        ('allocations','loan_payment_allocations','payment_id IN (2644,3089)','id'),
        ('snapshots','nbki_payment_posting_snapshots','loan_id=34','payment_id'),
        ('events','nbki_crm_events','loan_id=34','id')):
        cur.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY {order}')
        data[key] = [dict(r) for r in cur.fetchall()]
    return data


def amortize(rows, balance, rate):
    factor = (1+rate)**len(rows)
    monthly = money(balance*rate*factor/(factor-1))
    for index, s in enumerate(rows):
        interest = money(balance*rate)
        principal = balance if index == len(rows)-1 else money(monthly-interest)
        check(principal > 0, 'Negative amortization')
        balance = money(balance-principal)
        s.update(interest_amount=interest, principal_amount=principal,
                 payment_amount=interest+principal, balance_after=balance)
    check(balance == 0, 'Schedule does not amortize')
    return monthly


def plan(before):
    loan = before['loan'][0]
    payments = copy.deepcopy(before['payments'])
    schedule = copy.deepcopy(before['schedule'])
    selected = [p for p in payments if p['payment_date'] >= date(2026,10,26)]
    check([p['id'] for p in selected] == list(PIDS), 'Payment set changed')
    check(loan['contract_no']=='100-000056711122023' and loan['rate']==D('19.10')
          and loan['schedule_type']=='annuity' and loan['balance']==D('1306116.17'), 'Loan changed')
    check([(p['amount'],p['interest_part'],p['principal_part']) for p in selected] ==
          [(D('22000'),D('17843.11'),D('4156.89')),(D('22000'),D('20807.99'),D('1192.01'))], 'Amounts changed')
    balance = loan['amount']-sum(p['principal_part'] for p in payments if p['id'] not in PIDS)
    check(balance == D('1311465.07'), 'Opening ledger balance changed')
    rate = loan['rate']/1200
    future = [s for s in schedule if s['payment_no'] >= 28]
    check(len(future)==205 and future[0]['principal_amount']==D('853.30'), 'Original schedule changed')
    # Reconstruct the September-generated annuity; unchanged October principal
    # is an independent check of the original installment and period interest.
    original_principal = future[0]['principal_amount']
    monthly = amortize(future,balance,rate)
    check(monthly==D('21727.45') and future[0]['principal_amount']==original_principal,
          'Reconstructed annuity differs from preserved October principal')
    stages=[]
    for p, no in zip(selected,(28,29)):
        s = next(s for s in schedule if s['payment_no']==no)
        interest, principal = s['interest_amount'],s['principal_amount']
        early = money(p['amount']-interest-principal)
        check(early>=0, 'Payment insufficient for corrected schedule')
        p.update(interest_part=interest,principal_part=principal+early,
                 payment_type='early_partial' if early else 'regular')
        balance=money(balance-p['principal_part'])
        s.update(paid_amount=s['payment_amount'],paid_date=p['payment_date'],payment_id=p['id'],
                 status='paid',overdue_days=0,balance_after=balance)
        remaining=[r for r in schedule if r['payment_no']>no]
        monthly=amortize(remaining,balance,rate)
        stages.append(dict(payment=copy.deepcopy(p),schedule=copy.deepcopy(schedule),
                           balance=balance,monthly=monthly,scheduled_principal=principal,early=early))
    check(balance==loan['amount']-sum(p['principal_part'] for p in payments), 'Ledger mismatch')
    check(sum(s['principal_amount'] for s in schedule if s['payment_no']>29)==balance, 'Future principal mismatch')
    return stages


def verify_engine(cur, before, stages):
    """Independently replay both payments through production v2, then roll back."""
    from backend.loan_payment_engine import post_loan_payment
    cur.execute('SAVEPOINT verify_loan34')
    try:
        loan=before['loan'][0]
        cur.execute("""INSERT INTO loans (contract_no,member_id,org_id,amount,rate,term_months,
            schedule_type,start_date,end_date,monthly_payment,balance,status,bki_enabled)
            VALUES ('VERIFY-LOAN34-20261130',%s,2,1311465.07,19.10,205,'annuity',%s,%s,
                    21727.45,1311465.07,'active',false) RETURNING id""",
                    (loan['member_id'],loan['start_date'],loan['end_date']))
        lid=cur.fetchone()['id']
        rows=copy.deepcopy([s for s in before['schedule'] if s['payment_no']>=28])
        amortize(rows,D('1311465.07'),D('19.10')/1200)
        for s in rows:
            cur.execute("""INSERT INTO loan_schedule(loan_id,payment_no,payment_date,payment_amount,
                principal_amount,interest_amount,balance_after,status,paid_amount,penalty_amount)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'pending',0,0)""",
                (lid,s['payment_no'],s['payment_date'],s['payment_amount'],s['principal_amount'],s['interest_amount'],s['balance_after']))
        for stage in stages:
            p=stage['payment']
            with cur.connection.cursor() as t:
                actual=post_loan_payment(t,lid,p['amount'],p['payment_date'])
            for key,expected in [('interest_part',p['interest_part']),('principal_part',p['principal_part']),
                                 ('early_principal',stage['early']),('new_balance',stage['balance']),('new_monthly',stage['monthly'])]:
                check(money(actual[key])==expected,f'Production engine differs: {p["id"]} {key}')
        cur.execute('SELECT payment_date,payment_amount,principal_amount,interest_amount,balance_after FROM loan_schedule WHERE loan_id=%s AND payment_no>29 ORDER BY payment_no',(lid,))
        expected=[{k:r[k] for k in ('payment_date','payment_amount','principal_amount','interest_amount','balance_after')} for r in stages[-1]['schedule'] if r['payment_no']>29]
        check([dict(r) for r in cur.fetchall()]==expected,'Engine future schedule differs')
        print('ENGINE_PARITY: both payments and all 203 future installments match')
    finally:
        cur.execute('ROLLBACK TO SAVEPOINT verify_loan34');cur.execute('RELEASE SAVEPOINT verify_loan34')


def update_schedule(cur, schedule, from_no):
    fields=('payment_amount','principal_amount','interest_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days')
    for s in schedule:
        if s['payment_no']>=from_no:
            cur.execute('UPDATE loan_schedule SET '+','.join(f'{f}=%s' for f in fields)+' WHERE id=%s',
                        tuple(s[f] for f in fields)+(s['id'],))


def update_payment(cur, stage):
    p=stage['payment']
    cur.execute('UPDATE loan_payments SET interest_part=%s,principal_part=%s,payment_type=%s WHERE id=%s',
                (p['interest_part'],p['principal_part'],p['payment_type'],p['id']))
    for component,amount in [('interest',p['interest_part']),('principal',stage['scheduled_principal']),('early_principal',stage['early'])]:
        cur.execute('UPDATE loan_payment_allocations SET amount=%s WHERE payment_id=%s AND component=%s', (amount,p['id'],component))
        check(cur.rowcount==1,'Expected exactly one allocation per component')
    cur.execute('UPDATE loans SET balance=%s,monthly_payment=%s,updated_at=now() WHERE id=34', (stage['balance'],stage['monthly']))


def run(conn, args):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL lock_timeout='10s'")
        for key in ('nbki-exchange:2','okb-exchange:2'):
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(key,))
        for table,where in [('loans','id=34'),('loan_payments','loan_id=34'),('loan_schedule','loan_id=34'),('nbki_crm_events','loan_id=34')]:
            cur.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE');cur.fetchall()
        before=capture(cur);sha=hashlib.sha256(canonical(before).encode()).hexdigest()
        print('STATE_SHA',sha)
        if args.apply:check(args.expected_state_sha==sha,'State changed since preview')
        cur.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY,));check(cur.fetchone() is None,'Already applied')
        check([e['id'] for e in before['events'] if e['status']!='accepted']==list(EIDS),'Event set changed')
        with conn.cursor() as t:
            from backend.nbki_delivery import check_delivery
            from backend.okb_delivery import check_delivery as check_okb
            for eid in EIDS:
                check_delivery(t,2,eid);check_okb(t,2,eid)
            t.execute("SELECT id FROM nbki_exchange_packages WHERE org_id=2 AND event_ids && %s::bigint[] AND status NOT IN ('completed','cancelled','failed')",(list(EIDS),))
            check(not t.fetchall(),'Events reserved in NBKI package')
        stages=plan(before)
        if args.verify_engine:verify_engine(cur,before,stages)
        if args.apply:
            target=Path(args.backup);target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('x') as f:f.write(canonical(before))
            target.chmod(0o600)
        october,november=stages
        # Restore the state immediately before November payment, in this transaction.
        for s in october['schedule']:
            if s['payment_no']>=29:
                s.update(paid_amount=D(0),paid_date=None,payment_id=None,status='pending',overdue_days=0)
        update_schedule(cur,october['schedule'],28);update_payment(cur,october)
        cur.execute('CREATE TEMP TABLE loan_payments ON COMMIT DROP AS SELECT * FROM loan_payments WHERE id<>3089')
        cur.execute('CREATE TEMP TABLE loan_payment_allocations ON COMMIT DROP AS SELECT * FROM loan_payment_allocations WHERE payment_id<>3089')
        revised={}
        with conn.cursor() as t:
            pre_state=capture_loan_state(t,34)
            for event in before['events']:
                if event['id'] not in (1048,1049,1245):continue
                payload=copy.deepcopy(event['event_payload']);check(checksum(payload)==event['evidence_sha256'].strip(),'Payload checksum changed')
                s=payload['snapshot']
                s['loan'].update(balance=str(october['balance']),monthly_payment=str(october['monthly']))
                corrected={row['id']:row for row in october['schedule']}
                for row in s['schedule']:
                    if row['payment_no']>=28:
                        for key in row:
                            if key in corrected[row['id']]:row[key]=corrected[row['id']][key]
                for p in s['payments']:
                    if p['id']==2644:
                        for key in ('interest_part','principal_part','payment_type'):p[key]=october['payment'][key]
                payload=json.loads(canonical(payload));s=payload['snapshot']
                payload['facts'],principal=facts_from_snapshot(s)
                payload['debt_evidence']=debt_evidence(t,s,principal)
                payload['correction']={'audit_key':KEY,'basis':'Audited reconstruction after correcting October allocation'}
                revised[event['id']]=payload
        cur.execute('DROP TABLE pg_temp.loan_payment_allocations');cur.execute('DROP TABLE pg_temp.loan_payments')
        update_schedule(cur,november['schedule'],28);update_payment(cur,november)
        with conn.cursor() as t:post_state=capture_loan_state(t,34)
        original=before['snapshots'][0]
        check(original['payment_id']==3089 and len(before['snapshots'])==1,'Posting snapshot changed')
        evidence=copy.deepcopy(original['evidence'])
        evidence.update(before=pre_state,after=post_state,
            basis='Audited reconstruction of CRM posting evidence; original archived in correction audit',
            correction={'audit_key':KEY,'original_sha256':original['evidence_sha256'].strip()})
        evidence=json.loads(canonical(evidence));digest=checksum(evidence)
        cur.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=3089',(Json(evidence),digest))
        cur.execute('UPDATE nbki_crm_events SET evidence_sha256=%s WHERE id=1244',(digest,))
        for event in before['events']:
            if event['id'] not in revised:continue
            payload=revised[event['id']]
            cur.execute('INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES (%s,%s,%s)',(event['id'],Json(event['event_payload']),event['evidence_sha256']))
            cur.execute('UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s WHERE id=%s',(Json(payload),checksum(payload),event['id']))
        after=capture(cur)
        check([p for p in before['payments'] if p['id'] not in PIDS]==[p for p in after['payments'] if p['id'] not in PIDS],'Earlier payments changed')
        check([s for s in before['schedule'] if s['payment_no']<28]==[s for s in after['schedule'] if s['payment_no']<28],'Earlier schedule changed')
        check([(s['id'],s['payment_date']) for s in before['schedule']]==[(s['id'],s['payment_date']) for s in after['schedule']],'Schedule dates changed')
        check(before['events'][0]==after['events'][0], 'Accepted event changed')
        for pid in PIDS:
            check(sum(a['amount'] for a in after['allocations'] if a['payment_id']==pid)==D('22000'),'Allocation mismatch')
        with conn.cursor() as t:
            from backend.nbki_event23_xml import build_event23_xml
            for eid in EIDS:
                result=build_event23_xml(t,2,eid)
                check(result['xsd_valid'],'XSD failed')
                print('XML_VALID',eid)
        cur.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES (%s,34,2644,%s,%s,%s)',
            (KEY,'Owner requested scheduled-interest allocation for 26.10 and 30.11.2026; excess to principal; unchanged term. Original evidence retained.',Json(before,dumps=canonical),Json(after,dumps=canonical)))
        cur.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',34,%s)",(KEY,))
        print(canonical([dict(payment_id=s['payment']['id'],interest=s['payment']['interest_part'],principal=s['payment']['principal_part'],scheduled_principal=s['scheduled_principal'],early=s['early'],balance=s['balance'],monthly=s['monthly']) for s in stages]))


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--apply',action='store_true');ap.add_argument('--verify-engine',action='store_true');ap.add_argument('--expected-state-sha');ap.add_argument('--backup',default='/opt/backups/loan34-20261130/before.json');args=ap.parse_args()
    conn=psycopg2.connect(os.environ['DATABASE_URL'])
    try:
        run(conn,args)
        if args.apply:conn.commit()
        else:conn.rollback()
        print('APPLIED' if args.apply else 'DRY RUN: rolled back')
    except BaseException:
        conn.rollback();raise
    finally:conn.close()


if __name__=='__main__':main()
