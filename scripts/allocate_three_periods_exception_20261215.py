"""Owner-requested exception: latest receipts cover Dec 2026–Feb 2027.

No payment engine changes. Both loans are corrected atomically, with hash-gated
application and full before/after evidence. Default invocation rolls back.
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
from backend.nbki_lifecycle import checksum
from backend.nbki_payment_posting_snapshot import capture_loan_state
from scripts.correct_loan34_oct_nov2026 import canonical, check, amortize

KEY='three-period-borrower-exceptions-20261215'
CONFIG=[(88,3424,1488,1489,'300-000005204062024',D('108000'),D('1907436.06')),
        (133,3425,1490,1491,'300-000043521102025',D('195000'),D('2431334.09'))]
DATES=[date(2026,12,31),date(2027,1,31),date(2027,2,28)]

def capture(c,lid):
    result={}
    for key,table,where,order in [
        ('loan','loans','id=%s','id'),('payments','loan_payments','loan_id=%s','payment_date,id'),
        ('schedule','loan_schedule','loan_id=%s','payment_no,id'),
        ('allocations','loan_payment_allocations','payment_id IN (SELECT id FROM loan_payments WHERE loan_id=%s)','id'),
        ('snapshots','nbki_payment_posting_snapshots','loan_id=%s','payment_id'),
        ('events','nbki_crm_events','loan_id=%s','id'),
        ('penalties','loan_penalty_daily_accruals','loan_id=%s','id')]:
        c.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY {order}',(lid,))
        result[key]=[dict(r) for r in c.fetchall()]
    return result

def plan(before,cfg):
    lid,pid,eid,accrual,contract,amount,opening=cfg
    l=before['loan'][0];p=before['payments'][-1]
    check(l['id']==lid and l['contract_no']==contract and l['org_id']==3 and l['schedule_type']=='annuity','Loan identity changed')
    check(p['id']==pid and p['amount']==amount and p['payment_date']==date(2026,12,14) and p['penalty_part']==0,'Latest receipt changed')
    original=next(x for x in before['snapshots'] if x['payment_id']==pid)
    check(checksum(original['evidence'])==original['evidence_sha256'].strip(),'Snapshot checksum invalid')
    check(D(original['evidence']['before']['loan']['balance'])==opening==l['balance']+p['principal_part'],'Opening principal differs')
    schedule=copy.deepcopy(before['schedule']);covered=[s for s in schedule if s['payment_date'] in DATES]
    check([s['payment_date'] for s in covered]==DATES,'Target dates missing')
    frozen={s['id']:s for s in original['evidence']['before']['schedule']}
    check(all(D(frozen[s['id']]['paid_amount'])==0 for s in covered),'Periods were already paid')
    check(covered[0]['payment_id']==pid and all(s['paid_amount']==0 for s in covered[1:]),'Target allocations changed')
    check(all(s['penalty_amount']==0 for s in covered),'Target penalties changed')
    balance=opening;rate=l['rate']/1200;part=amount/3;alloc=[]
    for s in covered:
        interest=money(balance*rate);principal=part-interest
        check(principal>0,'Negative principal');balance=money(balance-principal)
        s.update(payment_amount=part,interest_amount=interest,principal_amount=principal,balance_after=balance,
                 paid_amount=part,paid_date=p['payment_date'],payment_id=pid,status='paid',overdue_days=0)
        alloc.extend([(pid,s['id'],'interest',interest),(pid,s['id'],'principal',principal)])
    future=[s for s in schedule if s['payment_date']>DATES[-1]]
    check(future and all(s['paid_amount']==0 for s in future),'Future receipts exist')
    monthly=amortize(future,balance,rate)
    totals={part:sum(a[3] for a in alloc if a[2]==part) for part in ['principal','interest']}
    check(sum(totals.values())==amount and opening-totals['principal']==balance,'Receipt reconciliation failed')
    check(sum(s['principal_amount'] for s in future)==balance and future[-1]['balance_after']==0,'Future principal mismatch')
    return dict(schedule=schedule,covered=covered,future=future,alloc=alloc,balance=balance,monthly=monthly,totals=totals,original=original)

def run(conn,args):
    c=conn.cursor(cursor_factory=RealDictCursor);c.execute("SET LOCAL lock_timeout='10s'")
    for key in ['nbki-exchange:3','okb-exchange:3']:c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(key,))
    for lid,*_ in CONFIG:
        for table,where in [('loans','id=%s'),('loan_payments','loan_id=%s'),('loan_schedule','loan_id=%s'),('nbki_crm_events','loan_id=%s')]:
            c.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE',(lid,));c.fetchall()
    before={str(cfg[0]):capture(c,cfg[0]) for cfg in CONFIG}
    sha=hashlib.sha256(canonical(before).encode()).hexdigest();print('STATE_SHA',sha)
    if args.apply:check(sha==args.expected_state_sha,'State changed since preview')
    plans={str(cfg[0]):plan(before[str(cfg[0])],cfg) for cfg in CONFIG}
    for cfg in CONFIG:
        lid,pid,eid,accrual,*_=cfg
        c.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(f'{KEY}-{lid}',));check(not c.fetchone(),'Already applied')
        events={e['id']:e for e in before[str(lid)]['events']}
        check(events[eid]['status']=='new' and events[accrual]['status']=='new','Event status changed')
        with conn.cursor() as t:
            from backend.nbki_delivery import check_delivery
            from backend.okb_delivery import check_delivery as check_okb
            for target in [eid,accrual]:check_delivery(t,3,target);check_okb(t,3,target)
            t.execute("SELECT id FROM nbki_exchange_packages WHERE org_id=3 AND event_ids && %s::bigint[] AND status NOT IN ('completed','cancelled','failed')",([eid,accrual],));check(not t.fetchall(),'Package reserved')
    if args.apply:
        dest=Path('/opt/backups/three-period-exceptions-20261215/before.json');dest.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f:f.write(canonical(before))
    for cfg in CONFIG:
        lid,pid,eid,accrual,contract,amount,opening=cfg
        b=before[str(lid)];p=plans[str(lid)];tot=p['totals'];audit=f'{KEY}-{lid}'
        c.execute("UPDATE loan_payments SET principal_part=%s,interest_part=%s,payment_type='regular',manual_distribution=true,description=COALESCE(description,'') || %s WHERE id=%s",(tot['principal'],tot['interest'],'; По заявлению клиента: декабрь 2026, январь и февраль 2027; индивидуальное исключение '+audit,pid))
        c.execute('DELETE FROM loan_payment_allocations WHERE payment_id=%s',(pid,))
        for a in p['alloc']:
            c.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(%s,%s,%s,%s,'manual')",a)
        fields=['payment_amount','principal_amount','interest_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days']
        for s in p['covered']+p['future']:
            c.execute('UPDATE loan_schedule SET '+','.join(f'{f}=%s' for f in fields)+' WHERE id=%s',tuple(s[f] for f in fields)+(s['id'],))
        c.execute('UPDATE loans SET balance=%s,monthly_payment=%s,updated_at=now() WHERE id=%s',(p['balance'],p['monthly'],lid))
        with conn.cursor() as t:after_state=capture_loan_state(t,lid)
        evidence=copy.deepcopy(p['original']['evidence']);evidence['after']=after_state
        evidence['basis']='Audited borrower-requested three-period allocation; original posting evidence retained in correction audit'
        evidence['correction']={'audit_key':audit,'original_sha256':p['original']['evidence_sha256'].strip(),'periods':[d.isoformat() for d in DATES]}
        evidence=json.loads(canonical(evidence));digest=checksum(evidence)
        c.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=%s',(Json(evidence),digest,pid))
        c.execute('UPDATE nbki_crm_events SET evidence_sha256=%s WHERE id=%s',(digest,eid))
        a=capture(c,lid)
        check(b['penalties']==a['penalties'],'Penalties changed')
        check([x for x in b['payments'] if x['id']!=pid]==[x for x in a['payments'] if x['id']!=pid],'Other receipts changed')
        old=b['payments'][-1];new=a['payments'][-1]
        for k in ['amount','payment_date','penalty_part','source','source_ref','engine_version','created_at','nbki_recorded_at','nbki_event_occurred_at','nbki_event_time_basis']:
            check(old[k]==new[k],f'Protected receipt field: {k}')
        check([(s['id'],s['payment_date']) for s in b['schedule']]==[(s['id'],s['payment_date']) for s in a['schedule']],'Contract dates changed')
        check([s for s in b['schedule'] if s['payment_date']<DATES[0]]==[s for s in a['schedule'] if s['payment_date']<DATES[0]],'Earlier schedule changed')
        check([e for e in b['events'] if e['id']!=eid]==[e for e in a['events'] if e['id']!=eid],'Other events changed')
        check([s for s in b['snapshots'] if s['payment_id']!=pid]==[s for s in a['snapshots'] if s['payment_id']!=pid],'Other posting snapshots changed')
        check(evidence['before']==p['original']['evidence']['before'],'Prepayment evidence changed')
        check(a['loan'][0]['amount']-sum(x['principal_part'] for x in a['payments'])==p['balance'],'Principal ledger mismatch')
        with conn.cursor() as t:
            from backend.nbki_event23_xml import build_event23_xml
            for target in [accrual,eid]:
                result=build_event23_xml(t,3,target);check(result['xsd_valid'],'XSD invalid');print('XML_VALID',target)
        c.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES(%s,%s,%s,%s,%s,%s)',(audit,lid,pid,'Owner requested individual exception based on borrower application: split full receipt equally across December 2026, January and February 2027; scheduled monthly interest on opening principal each period, remainder scheduled principal. No early-principal allocation or global engine changes. Preserve receipt date, event timestamp, prepayment evidence, prior periods and final maturity.',Json(b,dumps=canonical),Json(a,dumps=canonical)))
        c.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',%s,%s)",(lid,audit))
        print(canonical(dict(contract=contract,amount=amount,periods=[{k:s[k] for k in ['payment_date','payment_amount','interest_amount','principal_amount']} for s in p['covered']],balance=p['balance'],next_payment=p['monthly'],next_date=p['future'][0]['payment_date'])))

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
