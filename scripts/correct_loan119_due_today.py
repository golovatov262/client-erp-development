"""Correct receipt 3141: include November's due-today installment before early principal.
Default dry run; original ledger and frozen evidence are archived before application.
"""
import argparse,copy,hashlib,json,os
from datetime import date
from decimal import Decimal as D
from pathlib import Path
import psycopg2
from psycopg2.extras import RealDictCursor,Json
from scripts.allocate_three_periods_exception_20261215 import capture
from scripts.correct_loan34_oct_nov2026 import canonical,check,amortize
from backend.nbki_lifecycle import checksum
from backend.nbki_payment_posting_snapshot import capture_loan_state
KEY='loan119-receipt3141-due-today-20261215'

def run(conn,args):
 c=conn.cursor(cursor_factory=RealDictCursor);c.execute("SET LOCAL lock_timeout='10s'")
 for table,where in [('loans','id=119'),('loan_payments','loan_id=119'),('loan_schedule','loan_id=119')]:
  c.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE');c.fetchall()
 b=capture(c,119);sha=hashlib.sha256(canonical(b).encode()).hexdigest();print('STATE_SHA',sha)
 if args.apply:check(sha==args.expected_state_sha,'State changed')
 c.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY,));check(not c.fetchone(),'Already applied')
 l=b['loan'][0];p=b['payments'][-1]
 check(l['contract_no']=='300-000041805082025' and l['balance']==D('600126.84') and not l['bki_enabled'] and not b['events'],'Loan changed')
 check(p['id']==3141 and p['payment_date']==date(2026,11,30) and p['amount']==D('86770') and p['principal_part']==D('47910.89') and p['interest_part']==D('38859.11') and p['penalty_part']==0,'Receipt changed')
 schedule=copy.deepcopy(b['schedule']);nov=next(s for s in schedule if s['id']==138693)
 check(nov['payment_date']==p['payment_date'] and nov['paid_amount']==0 and nov['payment_amount']==D('20617.03'),'November changed')
 oldearly=next(a for a in b['allocations'] if a['payment_id']==3141 and a['component']=='early_principal')
 check(oldearly['amount']==D('24918.91'),'Early allocation changed')
 early=oldearly['amount']-nov['payment_amount'];interest=p['interest_part']+nov['interest_amount'];principal=p['amount']-interest
 balance=l['balance']+nov['interest_amount']
 check((early,interest,principal,balance)==(D('4301.88'),D('51490.62'),D('35279.38'),D('612758.35')),'Unexpected corrected totals')
 penalties=[r for r in b['penalties'] if r['schedule_id']==nov['id'] and not r['voided_at']]
 check(len(penalties)==15 and all(r['accrual_date']>p['payment_date'] for r in penalties) and sum(r['amount'] for r in penalties)==nov['penalty_amount']==D('65.55'),'Penalties changed')
 nov.update(paid_amount=nov['payment_amount'],paid_date=p['payment_date'],payment_id=3141,status='paid',overdue_days=0,penalty_amount=D(0))
 future=[s for s in schedule if s['payment_date']>p['payment_date']];check(all(s['paid_amount']==0 for s in future),'Future payments exist')
 monthly=amortize(future,balance,l['rate']/1200)
 if args.apply:
  target=Path('/opt/backups/loan119-due-today-20261215/before.json');target.parent.mkdir(parents=True,exist_ok=True)
  with os.fdopen(os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as f:f.write(canonical(b))
 c.execute('UPDATE loan_payments SET interest_part=%s,principal_part=%s,manual_distribution=true WHERE id=3141',(interest,principal))
 c.execute("UPDATE loan_payment_allocations SET amount=%s,allocation_mode='manual' WHERE id=%s",(early,oldearly['id']))
 for part,amount in [('interest',nov['interest_amount']),('principal',nov['principal_amount'])]:
  c.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(3141,138693,%s,%s,'manual')",(part,amount))
 fields=['payment_amount','interest_amount','principal_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days','penalty_amount']
 for s in [nov]+future:c.execute('UPDATE loan_schedule SET '+','.join(f'{f}=%s' for f in fields)+' WHERE id=%s',tuple(s[f] for f in fields)+(s['id'],))
 c.execute("UPDATE loans SET balance=%s,monthly_payment=%s,status='active',updated_at=now() WHERE id=119",(balance,monthly))
 c.execute('UPDATE loan_penalty_daily_accruals SET voided_at=clock_timestamp(),void_reason=%s WHERE id=ANY(%s)',(KEY,[r['id'] for r in penalties]))
 original=next(s for s in b['snapshots'] if s['payment_id']==3141)
 check(checksum(original['evidence'])==original['evidence_sha256'].strip(),'Snapshot checksum invalid')
 e=copy.deepcopy(original['evidence'])
 with conn.cursor() as t:e['after']=capture_loan_state(t,119)
 e['basis']='Audited due-today allocation correction; original retained in correction audit'
 e['correction']={'audit_key':KEY,'original_sha256':original['evidence_sha256'].strip()}
 e=json.loads(canonical(e))
 c.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=3141',(Json(e),checksum(e)))
 a=capture(c,119)
 check(l['amount']-sum(x['principal_part'] for x in a['payments'])==balance,'Principal ledger mismatch')
 check(sum(s['principal_amount'] for s in future)==balance and future[-1]['balance_after']==0,'Future schedule mismatch')
 check(all(s['paid_amount']>=s['payment_amount'] for s in a['schedule'] if s['payment_date']<=p['payment_date']),'Unpaid due installment')
 check([x for x in b['payments'] if x['id']!=3141]==[x for x in a['payments'] if x['id']!=3141],'Other receipts changed')
 check([s for s in b['schedule'] if s['payment_date']<p['payment_date']]==[s for s in a['schedule'] if s['payment_date']<p['payment_date']],'Earlier schedule changed')
 for k in ['payment_date','amount','penalty_part','source','source_ref','created_at','nbki_recorded_at','nbki_event_occurred_at','nbki_event_time_basis']:check(p[k]==a['payments'][-1][k],f'Protected field {k}')
 alloc=[x for x in a['allocations'] if x['payment_id']==3141]
 check(sum(x['amount'] for x in alloc)==p['amount'],'Allocation sum mismatch')
 check(sum(x['amount'] for x in alloc if x['component']=='interest')==interest,'Interest mismatch')
 check(sum(x['amount'] for x in alloc if x['component'] in ('principal','early_principal'))==principal,'Principal allocation mismatch')
 c.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES(%s,119,3141,%s,%s,%s)',(KEY,'Fix historical due-today omission: receipt on 30 November must cover August through November before residual early principal. Current engine already includes due-today rows. Void only false November arrears penalties; keep all earlier assessed penalties, receipt dates and previous accounting.',Json(b,dumps=canonical),Json(a,dumps=canonical)))
 c.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',119,%s)",(KEY,))
 print(canonical(dict(interest=interest,principal=principal,early=early,balance=balance,monthly=monthly,penalty_voided='65.55')))

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--apply',action='store_true');ap.add_argument('--expected-state-sha');args=ap.parse_args();conn=psycopg2.connect(os.environ['DATABASE_URL'])
 try:
  run(conn,args)
  if args.apply:conn.commit()
  else:conn.rollback()
  print('APPLIED' if args.apply else 'DRY RUN rolled back')
 except BaseException:conn.rollback();raise
 finally:conn.close()
if __name__=='__main__':main()
