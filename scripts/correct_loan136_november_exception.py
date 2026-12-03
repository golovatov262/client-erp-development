"""Owner-authorized allocation of receipt 2640 to November by borrower request.

Dry run by default; an exact captured-state hash gates application. Accepted
bureau evidence stays immutable; unsent debt snapshots receive audited revisions.
"""
import argparse, copy, hashlib, json, os
from pathlib import Path
from decimal import Decimal as D
from datetime import date
import psycopg2
from psycopg2.extras import RealDictCursor, Json
from scripts.correct_loan34_oct_nov2026 import canonical, check, amortize
from backend.loan_payment_engine import money
from backend.nbki_lifecycle import checksum, facts_from_snapshot, debt_evidence

KEY='loan136-november-by-borrower-request-20261203'
EIDS=[794,1186,1187,1340]

def capture(c):
    result={}
    for name,table,where,order in [
        ('loan','loans','id=136','id'),('payments','loan_payments','loan_id=136','id'),
        ('schedule','loan_schedule','loan_id=136','payment_no'),
        ('allocations','loan_payment_allocations','payment_id IN (SELECT id FROM loan_payments WHERE loan_id=136)','id'),
        ('events','nbki_crm_events','loan_id=136','id'),
        ('snapshots','nbki_payment_posting_snapshots','loan_id=136','payment_id'),
        ('penalties','loan_penalty_daily_accruals','loan_id=136','id'),
        ('observations','nbki_debt_reporting_observations','loan_id=136','loan_id')]:
        c.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY {order}')
        result[name]=[dict(r) for r in c.fetchall()]
    return result

def run(conn,args):
    c=conn.cursor(cursor_factory=RealDictCursor)
    c.execute("SET LOCAL lock_timeout='10s'")
    for k in ['nbki-exchange:3','okb-exchange:3']:c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(k,))
    for table,where in [('loans','id=136'),('loan_payments','loan_id=136'),('loan_schedule','loan_id=136'),('nbki_crm_events','loan_id=136')]:
        c.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE');c.fetchall()
    before=capture(c);sha=hashlib.sha256(canonical(before).encode()).hexdigest();print('STATE_SHA',sha)
    if args.apply:check(sha==args.expected_state_sha,'State changed')
    c.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY,));check(not c.fetchone(),'Already applied')
    loan=before['loan'][0];p=next(p for p in before['payments'] if p['id']==2640)
    check(loan['contract_no']=='300-000044610122025' and loan['balance']==D('155545.95') and loan['rate']==39,'Loan changed')
    check(p['payment_date']==date(2026,10,25) and p['amount']==16000 and p['principal_part']==D('12939.56') and p['interest_part']==D('3060.44') and p['penalty_part']==0,'Receipt changed')
    check(max(x['payment_date'] for x in before['payments'])==p['payment_date'],'Later payment exists')
    check([e['id'] for e in before['events'] if e['status']=='new']==EIDS,'Pending event set changed')
    with conn.cursor() as t:
        from backend.nbki_delivery import check_delivery
        from backend.okb_delivery import check_delivery as check_okb
        for eid in EIDS:check_delivery(t,3,eid);check_okb(t,3,eid)
        t.execute("SELECT id FROM nbki_exchange_packages WHERE org_id=3 AND event_ids && %s::bigint[] AND status NOT IN ('completed','cancelled','failed')",(EIDS,));check(not t.fetchall(),'Reserved package')
    schedule=copy.deepcopy(before['schedule']);nov=next(s for s in schedule if s['payment_no']==11)
    check(nov['id']==154273 and nov['payment_date']==date(2026,11,30) and nov['paid_amount']==0,'November changed')
    base=loan['balance']+p['principal_part'];check(base==D('168485.51'),'Opening principal changed')
    interest=money(base*loan['rate']/1200);principal=p['amount']-interest;balance=base-principal
    nov.update(payment_amount=p['amount'],interest_amount=interest,principal_amount=principal,balance_after=balance,
               paid_amount=p['amount'],paid_date=p['payment_date'],payment_id=p['id'],status='paid',overdue_days=0,penalty_amount=D(0))
    future=[s for s in schedule if s['payment_no']>11]
    check(len(future)==13 and all(s['paid_amount']==0 for s in future),'Future payments changed')
    monthly=amortize(future,balance,loan['rate']/1200)
    check((interest,principal,balance,monthly)==(D('5475.78'),D('10524.22'),D('157961.29'),D('15091.50')),'Unexpected result')
    penalties=[r for r in before['penalties'] if r['schedule_id']==nov['id'] and not r['voided_at']]
    check(sum(r['amount'] for r in penalties)==nov_before_penalty(before)==D('14.70'),'Penalty changed')
    if args.apply:
        dest=Path('/opt/backups/loan136-november-20261203/before.json');dest.parent.mkdir(parents=True,exist_ok=True)
        with dest.open('x') as f:f.write(canonical(before))
        dest.chmod(0o600)
    c.execute("UPDATE loan_payments SET principal_part=%s,interest_part=%s,payment_type='regular',manual_distribution=true,description=COALESCE(description,'') || %s WHERE id=2640",(principal,interest,'; По заявлению клиента: зачёт в ноябрь 2026 вместо досрочного погашения; '+KEY))
    c.execute('DELETE FROM loan_payment_allocations WHERE payment_id=2640')
    for part,amount in [('interest',interest),('principal',principal)]:
        c.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(2640,154273,%s,%s,'manual')",(part,amount))
    fields=['payment_amount','principal_amount','interest_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days','penalty_amount']
    for s in [nov]+future:
        c.execute('UPDATE loan_schedule SET '+','.join(f'{f}=%s' for f in fields)+' WHERE id=%s',tuple(s[f] for f in fields)+(s['id'],))
    c.execute("UPDATE loans SET balance=%s,monthly_payment=%s,status='active',updated_at=now() WHERE id=136",(balance,monthly))
    c.execute('UPDATE loan_penalty_daily_accruals SET voided_at=clock_timestamp(),void_reason=%s WHERE id=ANY(%s)',(KEY,[r['id'] for r in penalties]))
    for event in before['events']:
        if event['id'] not in EIDS:continue
        payload=copy.deepcopy(event['event_payload']);check(checksum(payload)==event['evidence_sha256'].strip(),'Checksum changed')
        snap=payload['snapshot'];snap['loan'].update(balance=str(balance),monthly_payment=str(monthly),status='active')
        mapped={s['id']:s for s in [nov]+future}
        for row in snap['schedule']:
            if row['id'] in mapped:
                for key in fields:
                    if key in row:row[key]=mapped[row['id']][key]
        for pay in snap['payments']:
            if pay['id']==2640:pay.update(principal_part=principal,interest_part=interest,payment_type='regular',manual_distribution=True)
        payload=json.loads(canonical(payload));snap=payload['snapshot']
        with conn.cursor() as t:
            payload['facts'],pr=facts_from_snapshot(snap);payload['debt_evidence']=debt_evidence(t,snap,pr)
        payload['correction']={'audit_key':KEY,'basis':'Borrower-requested November allocation; actual receipt date preserved'}
        if event['id']==1340:payload['exclusion_reason']='Ноябрь оплачен платежом 25.10.2026 по заявлению клиента; просрочка отменена'
        c.execute('INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES(%s,%s,%s)',(event['id'],Json(event['event_payload']),event['evidence_sha256']))
        c.execute('UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s WHERE id=%s',(Json(payload),checksum(payload),event['id']))
        if event['id']==1340:
            from backend.nbki_reporting_policy import observation
            obs=observation(payload['debt_evidence']);check(not obs['overdue_dates'],'Arrears remain')
            c.execute("UPDATE nbki_crm_events SET status='excluded' WHERE id=1340")
    # Clear the false overdue flag while retaining the observation's actual date.
    c.execute("UPDATE nbki_debt_reporting_observations SET state=jsonb_set(jsonb_set(state,'{overdue_dates}','[]'::jsonb),'{over90}','false'::jsonb) WHERE loan_id=136")
    after=capture(c)
    check(before['snapshots']==after['snapshots'],'Accepted posting evidence changed')
    check([e for e in before['events'] if e['id'] not in EIDS]==[e for e in after['events'] if e['id'] not in EIDS],'Accepted event changed')
    for old,new in zip(before['payments'],after['payments']):
        if old['id']!=2640:check(old==new,'Other receipt changed')
        else:
            for k in ['payment_date','amount','penalty_part','source','source_ref','created_at','nbki_event_occurred_at','nbki_event_time_basis']:check(old[k]==new[k],f'Protected field {k}')
    check([s for s in before['schedule'] if s['payment_no']<11]==[s for s in after['schedule'] if s['payment_no']<11],'Earlier schedule changed')
    check(loan['amount']-sum(p['principal_part'] for p in after['payments'])==balance,'Ledger mismatch')
    check(sum(s['principal_amount'] for s in future)==balance,'Future principal mismatch')
    with conn.cursor() as t:
        from backend.nbki_event23_xml import build_event23_xml
        for eid in [794,1186,1187]:
            result=build_event23_xml(t,3,eid);check(result['xsd_valid'],'XSD failed');print('XML_VALID',eid)
    c.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES(%s,136,2640,%s,%s,%s)',(KEY,'Explicit owner exception based on borrower request: entire 25 October receipt covers November, not early principal. November scheduled interest calculated on opening principal at 39%/12; remainder is scheduled principal. Preserve actual receipt date, original accepted bureau evidence, previous periods and final maturity. Void November arrears penalties.',Json(before,dumps=canonical),Json(after,dumps=canonical)))
    c.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',136,%s)",(KEY,))
    print(canonical(dict(interest=interest,principal=principal,balance=balance,monthly=monthly,penalty_voided='14.70')))

def nov_before_penalty(before):
    return next(s['penalty_amount'] for s in before['schedule'] if s['id']==154273)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--apply',action='store_true');ap.add_argument('--expected-state-sha');args=ap.parse_args()
    conn=psycopg2.connect(os.environ['DATABASE_URL'])
    try:
        run(conn,args)
        if args.apply:conn.commit()
        else:conn.rollback()
        print('APPLIED' if args.apply else 'DRY RUN rolled back')
    except BaseException:conn.rollback();raise
    finally:conn.close()
if __name__=='__main__':main()
