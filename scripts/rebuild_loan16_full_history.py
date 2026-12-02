"""Owner-authorized Aliev reconstruction from initial issue and first receipt.

Use original principal, contractual rate and all 60 preserved installment dates.
Default dry run; --apply requires the reviewed state hash. No bureau dispatch.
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
from scripts.correct_loan34_oct_nov2026 import canonical, check, amortize

KEY='loan16-full-due-date-correction-20261202-v1'
PIDS=list(range(44,92))+[1480,1817,1936,2032,2143,2275,2393,2495,2730,3227]
EIDS=[1024,1025,1302,1443,1444]
START=date(2022,1,27)


def capture(cur):
    result={}
    for key,table,where,order in [
        ('loan','loans','id=16','id'),('payments','loan_payments','loan_id=16','payment_date,id'),
        ('schedule','loan_schedule','loan_id=16','payment_no,id'),
        ('allocations','loan_payment_allocations','payment_id IN (SELECT id FROM loan_payments WHERE loan_id=16)','id'),
        ('snapshots','nbki_payment_posting_snapshots','loan_id=16','payment_id'),
        ('events','nbki_crm_events','loan_id=16','id'),
        ('penalty_ledger','loan_penalty_daily_accruals','loan_id=16','id'),
        ('prior_confirmation','loan_payment_correction_audit',"correction_key='loan16-owner-confirmed-ledger-principal-96772-08'",'correction_key'),
        ('observations','nbki_debt_reporting_observations','loan_id=16','loan_id')]:
        cur.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY {order}')
        result[key]=[dict(r) for r in cur.fetchall()]
    return result


def rebuild(before):
    check(len(before['prior_confirmation'])==1,'Previous confirmation missing')
    loan=before['loan'][0];payments=copy.deepcopy(before['payments']);schedule=copy.deepcopy(before['schedule'])
    check([p['id'] for p in payments]==PIDS,'Payment set changed')
    check(loan['contract_no']=='100-000000527012022' and loan['balance']==D('61822.89')
          and loan['rate']==D('14') and loan['amount']==D('1500000') and loan['schedule_type']=='annuity','Loan changed')
    check([(p['id'],p['penalty_part']) for p in payments if p['penalty_part']] == [(2730,D('15.46'))],'Paid penalty changed')
    check(len(schedule)==60,'Term changed')
    balance=loan['amount'];rate=loan['rate']/1200
    for r in schedule:r.update(pi=D(0),pp=D(0),paid_amount=D(0),paid_date=None,payment_id=None,status='pending',overdue_days=0)
    monthly=amortize(schedule,balance,rate)
    check(monthly==D('34902.38'),'Original annuity changed')
    stages=[];initial=copy.deepcopy(schedule);allocations=[]
    for p in payments:
        day=p['payment_date'];month=(day.year,day.month)
        eligible=[r for r in schedule if (r['payment_date'].year,r['payment_date'].month)<=month and r['paid_amount']<r['payment_amount']]
        overdue=any(r['payment_date']<day for r in eligible)
        if overdue:eligible=[r for r in eligible if r['payment_date']<=day]
        left=p['amount']-p['penalty_part'];totals={'interest':D(0),'principal':D(0)}
        for part,col,covered in [('interest','interest_amount','pi'),('principal','principal_amount','pp')]:
            for r in eligible:
                take=min(left,r[col]-r[covered]);check(take>=0,'Negative allocation')
                if take:
                    left-=take;r[covered]+=take;r['paid_amount']+=take;totals[part]+=take
                    r.update(paid_date=day,payment_id=p['id'])
                    allocations.append((p['id'],r['id'],part,take))
        if p['penalty_part']:
            allocations.extend((a['payment_id'],a['schedule_id'],a['component'],a['amount']) for a in before['allocations'] if a['payment_id']==p['id'] and a['component']=='penalty')
        early=left;balance=money(balance-totals['principal']-early)
        if early:allocations.append((p['id'],None,'early_principal',early))
        for r in eligible:
            r['status']='paid' if r['paid_amount']==r['payment_amount'] else ('overdue' if r['payment_date']<day else 'partial' if r['paid_amount'] else 'pending')
            r['overdue_days']=max(0,(day-r['payment_date']).days)
        p.update(interest_part=totals['interest'],principal_part=totals['principal']+early,
                 payment_type='early_partial' if early else 'regular',manual_distribution=True)
        if early:
            future=[r for r in schedule if r['paid_amount']==0 and (r['payment_date']>day if overdue else (r['payment_date'].year,r['payment_date'].month)>month)]
            if future:monthly=amortize(future,balance,rate)
        stages.append(dict(payment=copy.deepcopy(p),schedule=copy.deepcopy(schedule),balance=balance,
            monthly=monthly,scheduled_principal=totals['principal'],early=early,allocations=copy.deepcopy(allocations)))
    check(balance==loan['amount']-sum(p['principal_part'] for p in payments),'Ledger mismatch')
    check(sum(r['principal_amount']-r['pp'] for r in schedule)==balance,'Unpaid principal mismatch')
    check(balance==D('61054.93') and monthly==D('31062.73'),'Reviewed result changed')
    check(all(r['status']=='paid' for r in schedule if r['payment_date']<=date(2026,11,30)),'Due installment left unpaid')
    return stages,initial


def verify_engine(cur,before,stages,initial):
    from backend.loan_payment_engine import post_loan_payment
    cur.execute('SAVEPOINT verify_loan16')
    try:
        l=before['loan'][0];future=[s for s in initial if s['payment_date']>=START]
        cur.execute("""INSERT INTO loans(contract_no,member_id,org_id,amount,rate,term_months,schedule_type,
            start_date,end_date,monthly_payment,balance,status,bki_enabled)
            VALUES ('VERIFY-LOAN16-FULL-20261202',%s,2,1500000.00,14.00,60,'annuity',%s,%s,%s,1500000.00,'active',false) RETURNING id""",
            (l['member_id'],l['start_date'],l['end_date'],future[0]['payment_amount']))
        lid=cur.fetchone()['id']
        for s in future:
            cur.execute("""INSERT INTO loan_schedule(loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after,status,paid_amount,penalty_amount)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'pending',0,0)""",
                (lid,s['payment_no'],s['payment_date'],s['payment_amount'],s['principal_amount'],s['interest_amount'],s['balance_after']))
        for stage in stages:
            p=stage['payment']
            with cur.connection.cursor() as t:r=post_loan_payment(t,lid,p['amount']-p['penalty_part'],p['payment_date'])
            for key,expected in [('interest_part',p['interest_part']),('principal_part',p['principal_part']),('early_principal',stage['early']),('new_balance',stage['balance'])]:
                check(money(r[key])==expected,f'Engine mismatch: {p["id"]} {key}')
        cur.execute('SELECT payment_date,payment_amount,principal_amount,interest_amount,balance_after FROM loan_schedule WHERE loan_id=%s AND payment_no>58 ORDER BY payment_no',(lid,))
        expected=[{k:s[k] for k in ('payment_date','payment_amount','principal_amount','interest_amount','balance_after')} for s in stages[-1]['schedule'] if s['payment_no']>58]
        check([dict(r) for r in cur.fetchall()]==expected,'Future engine schedule differs')
        cur.execute('SELECT monthly_payment FROM loans WHERE id=%s',(lid,));check(cur.fetchone()['monthly_payment']==stages[-1]['monthly'],'Engine monthly payment differs')
        print('ENGINE_PARITY: all 58 payments and 2 future installments match')
    finally:
        cur.execute('ROLLBACK TO SAVEPOINT verify_loan16');cur.execute('RELEASE SAVEPOINT verify_loan16')


def write_stage(cur,stage):
    fields=('penalty_amount','payment_amount','principal_amount','interest_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days')
    for s in stage['schedule']:
        if s['payment_date']>=START:
            cur.execute('UPDATE loan_schedule SET '+','.join(f'{f}=%s' for f in fields)+' WHERE id=%s',tuple(s[f] for f in fields)+(s['id'],))
    cur.execute('UPDATE loans SET balance=%s,monthly_payment=%s,status=%s,updated_at=now() WHERE id=16',(stage['balance'],stage['monthly'],'active' if stage['payment']['id']==3227 else 'overdue'))


def write_payments(cur,stages):
    cur.execute('DELETE FROM loan_payment_allocations WHERE payment_id=ANY(%s)',(PIDS,))
    for stage in stages:
        p=stage['payment']
        cur.execute('UPDATE loan_payments SET interest_part=%s,principal_part=%s,payment_type=%s,manual_distribution=true WHERE id=%s',
                    (p['interest_part'],p['principal_part'],p['payment_type'],p['id']))
    for pid,sid,component,amount in stages[-1]['allocations']:
        cur.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES (%s,%s,%s,%s,'manual')",(pid,sid,component,amount))


def revise_payload(cur,event,stage,stages):
    payload=copy.deepcopy(event['event_payload']);check(checksum(payload)==event['evidence_sha256'].strip(),'Payload checksum mismatch')
    snapshot=payload['snapshot'];snapshot['loan'].update(balance=str(stage['balance']),monthly_payment=str(stage['monthly']),status='active' if stage['payment']['id']==3227 else 'overdue')
    mapped={s['id']:s for s in stage['schedule']}
    for row in snapshot['schedule']:
        if row['payment_no']>=1:
            for key in row:
                if key != 'penalty_amount' and key in mapped[row['id']]:row[key]=mapped[row['id']][key]
    payments={s['payment']['id']:s['payment'] for s in stages}
    for p in snapshot['payments']:
        if p['id'] in payments:
            for key in ('interest_part','principal_part','payment_type','manual_distribution'):p[key]=payments[p['id']][key]
    payload=json.loads(canonical(payload));snapshot=payload['snapshot']
    payload['facts'],principal=facts_from_snapshot(snapshot)
    payload['debt_evidence']=debt_evidence(cur,snapshot,principal)
    payload['correction']={'audit_key':KEY,'basis':'Audited reconstruction from original issuance; original payload archived'}
    return payload


def run(conn,args):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL lock_timeout='10s'")
        for key in ('nbki-exchange:2','okb-exchange:2'):cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(key,))
        for table,where in [('loans','id=16'),('loan_payments','loan_id=16'),('loan_schedule','loan_id=16'),('nbki_crm_events','loan_id=16')]:
            cur.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE');cur.fetchall()
        before=capture(cur);sha=hashlib.sha256(canonical(before).encode()).hexdigest();print('STATE_SHA',sha)
        if args.apply:check(args.expected_state_sha==sha,'State changed since preview')
        cur.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY,));check(cur.fetchone() is None,'Already applied')
        check([e['id'] for e in before['events'] if e['status']=='new']==EIDS,'Event set changed')
        with conn.cursor() as t:
            from backend.nbki_delivery import check_delivery
            from backend.okb_delivery import check_delivery as check_okb
            for eid in EIDS:check_delivery(t,2,eid);check_okb(t,2,eid)
            t.execute("SELECT id FROM nbki_exchange_packages WHERE org_id=2 AND event_ids && %s::bigint[] AND status NOT IN ('completed','cancelled','failed')",(EIDS,))
            check(not t.fetchall(),'NBKI events reserved')
        stages,initial=rebuild(before)
        if args.verify_engine:verify_engine(cur,before,stages,initial)
        if args.apply:
            target=Path(args.backup);target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('x') as f:f.write(canonical(before))
            target.chmod(0o600)
        write_payments(cur,stages)
        pre,post=stages[-2:]
        check(pre['balance']==D('94947.21'),'Superseding principal differs')
        write_stage(cur,pre)
        cur.execute('CREATE TEMP TABLE loan_payments ON COMMIT DROP AS SELECT * FROM loan_payments WHERE id<>3227')
        cur.execute('CREATE TEMP TABLE loan_payment_allocations ON COMMIT DROP AS SELECT * FROM loan_payment_allocations WHERE payment_id<>3227')
        events={e['id']:e for e in before['events']};revised={}
        with conn.cursor() as t:
            pre_state=capture_loan_state(t,16)
            for eid in (1024,1025,1302,1444):revised[eid]=revise_payload(t,events[eid],pre,stages)
        cur.execute('DROP TABLE pg_temp.loan_payment_allocations');cur.execute('DROP TABLE pg_temp.loan_payments')
        write_stage(cur,post)
        with conn.cursor() as t:post_state=capture_loan_state(t,16)
        original=next(s for s in before['snapshots'] if s['payment_id']==3227)
        check(checksum(original['evidence'])==original['evidence_sha256'].strip(),'Posting checksum mismatch')
        evidence=copy.deepcopy(original['evidence']);evidence.update(before=pre_state,after=post_state,
            basis='Audited reconstruction of CRM posting evidence; original archived in correction audit',
            correction={'audit_key':KEY,'original_sha256':original['evidence_sha256'].strip()})
        evidence=json.loads(canonical(evidence));digest=checksum(evidence)
        cur.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=3227',(Json(evidence),digest))
        cur.execute('UPDATE nbki_crm_events SET evidence_sha256=%s WHERE id=1443',(digest,))
        for eid,payload in revised.items():
            event=events[eid]
            cur.execute('INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES (%s,%s,%s)',(eid,Json(event['event_payload']),event['evidence_sha256']))
            cur.execute('UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s WHERE id=%s',(Json(payload),checksum(payload),eid))
        after=capture(cur)
        check(before['penalty_ledger']==after['penalty_ledger'],'Penalty ledger changed')
        check([x for x in before['snapshots'] if x['payment_id']==2730]==[x for x in after['snapshots'] if x['payment_id']==2730],'Accepted posting evidence changed')
        after['supersedes_confirmation']='loan16-owner-confirmed-ledger-principal-96772-08'
        after['revised_principal_after_2730']=str(pre['balance'])
        check([p for p in before['payments'] if p['payment_date']<START]==[p for p in after['payments'] if p['payment_date']<START],'Earlier payments changed')
        check([s for s in before['schedule'] if s['payment_date']<START]==[s for s in after['schedule'] if s['payment_date']<START],'Earlier schedule changed')
        check([(s['id'],s['payment_date']) for s in before['schedule']]==[(s['id'],s['payment_date']) for s in after['schedule']],'Contractual dates changed')
        check([e for e in before['events'] if e['id'] not in EIDS]==[e for e in after['events'] if e['id'] not in EIDS],'Accepted evidence changed')
        for old,new in zip(before['payments'],after['payments']):
            for key in ('id','payment_date','amount','penalty_part','source','source_ref','created_at',
                        'nbki_recorded_at','nbki_event_occurred_at','nbki_event_time_basis'):
                check(old[key]==new[key],f'Protected receipt field changed: {key}')
        check(after['loan'][0]['balance']==after['loan'][0]['amount']-sum(p['principal_part'] for p in after['payments']),'Persisted principal mismatch')
        check(sum(s['principal_amount'] for s in after['schedule'] if s['status']=='pending')==after['loan'][0]['balance'],'Persisted future principal mismatch')
        for p in after['payments']:
            if p['id'] in PIDS:
                alloc=[a for a in after['allocations'] if a['payment_id']==p['id']]
                check(sum(a['amount'] for a in alloc)==p['amount'],'Allocation total mismatch')
                check(p['principal_part']+p['interest_part']+p['penalty_part']==p['amount'],'Payment components mismatch')
                check(sum(a['amount'] for a in alloc if a['component']=='interest')==p['interest_part'],'Interest allocation mismatch')
                check(sum(a['amount'] for a in alloc if a['component']=='penalty')==p['penalty_part'],'Penalty allocation mismatch')
                check(sum(a['amount'] for a in alloc if a['component'] in ('principal','early_principal'))==p['principal_part'],'Principal mismatch')
        with conn.cursor() as t:
            from backend.nbki_event23_xml import build_event23_xml
            for eid in (1024,1025,1302,1443,1444):
                result=build_event23_xml(t,2,eid);check(result['xsd_valid'],'XSD failed');print('XML_VALID',eid)
        cur.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES (%s,16,3227,%s,%s,%s)',
            (KEY,'Owner explicitly authorized full reconstruction from issuance, replacing confirmation loan16-owner-confirmed-ledger-principal-96772-08. Original principal 1500000, rate 14%, 60 contractual periods; current scheduled-interest, overdue-priority and reduce-payment rules. Preserve received amounts, dates, assessed penalties, paid penalty 15.46 and accepted bureau evidence. Prior confirmation retained as superseded history.',Json(before,dumps=canonical),Json(after,dumps=canonical)))
        cur.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',16,%s)",(KEY,))
        print(canonical([dict(payment_id=s['payment']['id'],date=s['payment']['payment_date'],amount=s['payment']['amount'],interest=s['payment']['interest_part'],principal=s['payment']['principal_part'],scheduled_principal=s['scheduled_principal'],early=s['early'],balance=s['balance'],monthly=s['monthly']) for s in stages]))


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--apply',action='store_true');ap.add_argument('--verify-engine',action='store_true');ap.add_argument('--expected-state-sha');ap.add_argument('--backup',default='/opt/backups/loan16-full-20261202/before.json');args=ap.parse_args()
    conn=psycopg2.connect(os.environ['DATABASE_URL'])
    try:
        run(conn,args)
        if args.apply:conn.commit()
        else:conn.rollback()
        print('APPLIED' if args.apply else 'DRY RUN: rolled back')
    except BaseException:conn.rollback();raise
    finally:conn.close()


if __name__=='__main__':main()
