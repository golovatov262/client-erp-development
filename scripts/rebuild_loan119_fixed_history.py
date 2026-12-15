"""Authorized full replay: fixed 21279.71, arrears plus current month, reduce term.

No new receipts or invented posting timestamps. Default is a rolled-back preview.
"""
import argparse,copy,hashlib,importlib.util,json,os
from datetime import date
from decimal import Decimal as D
from pathlib import Path
import psycopg2
from psycopg2.extras import Json,RealDictCursor
from backend.loan_payment_engine import money
from backend.nbki_lifecycle import checksum
from backend.nbki_payment_posting_snapshot import capture_loan_state
from scripts.allocate_three_periods_exception_20261215 import capture
from scripts.correct_loan34_oct_nov2026 import canonical,check
KEY='loan119-full-fixed-current-month-20261215'
FIXED=D('21279.71')
PIDS=[1570,1571,1572,1573,1574,1670,1776,1922,2011,2126,2293,3141]

def amortize_fixed(rows,balance):
 used=[]
 for s in rows:
  if balance<=0:break
  interest=money(balance*D(25)/1200);principal=min(balance,FIXED-interest);check(principal>0,'Negative amortization')
  balance=money(balance-principal);s.update(payment_amount=principal+interest,interest_amount=interest,principal_amount=principal,balance_after=balance)
  used.append(s)
 check(balance==0,'Original term insufficient')
 return used

def replay(b):
 l=b['loan'][0];payments=copy.deepcopy(b['payments']);schedule=copy.deepcopy(b['schedule'])
 check(l['amount']==725000 and l['rate']==25 and l['contract_no']=='300-000041805082025' and not l['bki_enabled'] and not b['events'],'Loan changed')
 check([p['id'] for p in payments]==PIDS and all(p['penalty_part']==0 for p in payments),'Receipt set changed')
 check(len(schedule)==60,'Initial schedule changed')
 for s in schedule:s.update(paid_amount=D(0),paid_date=None,payment_id=None,status='pending',overdue_days=0,pi=D(0),pp=D(0))
 schedule=amortize_fixed(schedule,D('725000'));initial=copy.deepcopy(schedule);stages=[];alloc=[];balance=D('725000')
 for p in payments:
  day=p['payment_date'];month=(day.year,day.month)
  eligible=[s for s in schedule if (s['payment_date'].year,s['payment_date'].month)<=month and s['paid_amount']<s['payment_amount']]
  left=p['amount'];tot={'interest':D(0),'principal':D(0)}
  for part,col,paid in [('interest','interest_amount','pi'),('principal','principal_amount','pp')]:
   for s in eligible:
    take=min(left,s[col]-s[paid]);check(take>=0,'Negative component')
    if take:
     s[paid]+=take;s['paid_amount']+=take;left-=take;tot[part]+=take
     s.update(paid_date=day,payment_id=p['id']);alloc.append((p['id'],s['id'],part,take))
  balance=money(balance-tot['principal']-left)
  if left:alloc.append((p['id'],None,'early_principal',left))
  for s in eligible:
   s['status']='paid' if s['paid_amount']==s['payment_amount'] else 'partial'
   s['overdue_days']=max(0,(day-s['payment_date']).days)
  p.update(principal_part=tot['principal']+left,interest_part=tot['interest'],payment_type='early_partial' if left else 'regular',manual_distribution=True)
  if left:
   future=[s for s in schedule if (s['payment_date'].year,s['payment_date'].month)>month and s['paid_amount']==0]
   kept=amortize_fixed(future,balance);ids={s['id'] for s in kept};removed={s['id'] for s in future if s['id'] not in ids}
   schedule=[s for s in schedule if s['id'] not in removed]
  check(sum(s['principal_amount']-s['pp'] for s in schedule)==balance,'Stage schedule principal mismatch')
  stages.append(dict(payment=copy.deepcopy(p),schedule=copy.deepcopy(schedule),balance=balance,early=left))
 check(all(s['paid_amount']==s['payment_amount'] for s in schedule if s['payment_date']<=date(2026,11,30)),'Unpaid due periods')
 check(balance==l['amount']-sum(p['principal_part'] for p in payments),'Ledger mismatch')
 return stages,alloc,initial

def verify(c,b,stages,initial,engine_path):
 if engine_path:
  spec=importlib.util.spec_from_file_location('backend.loan_payment_engine_candidate',engine_path);mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
 else:
  import backend.loan_payment_engine as mod
 c.execute('SAVEPOINT parity')
 try:
  l=b['loan'][0]
  c.execute("INSERT INTO loans(contract_no,member_id,org_id,amount,rate,term_months,schedule_type,start_date,end_date,monthly_payment,balance,status,bki_enabled) VALUES('VERIFY119FIXED',%s,3,725000,25,60,'annuity',%s,%s,%s,725000,'active',false) RETURNING id",(l['member_id'],l['start_date'],l['end_date'],FIXED));lid=c.fetchone()['id']
  c.execute('INSERT INTO loan_payment_allocation_policies(loan_id,fixed_payment,reason) VALUES(%s,%s,%s)',(lid,FIXED,'Isolated verification'))
  for s in initial:c.execute("INSERT INTO loan_schedule(loan_id,payment_no,payment_date,payment_amount,principal_amount,interest_amount,balance_after,status,paid_amount,penalty_amount) VALUES(%s,%s,%s,%s,%s,%s,%s,'pending',0,0)",(lid,s['payment_no'],s['payment_date'],s['payment_amount'],s['principal_amount'],s['interest_amount'],s['balance_after']))
  for st in stages:
   p=st['payment']
   with c.connection.cursor() as t:r=mod.post_loan_payment(t,lid,p['amount'],p['payment_date'])
   for k,v in [('principal_part',p['principal_part']),('interest_part',p['interest_part']),('early_principal',st['early']),('new_balance',st['balance'])]:check(money(r[k])==v,f'Engine mismatch {p["id"]} {k}')
  fields=['payment_no','payment_date','payment_amount','principal_amount','interest_amount','balance_after','paid_amount']
  c.execute('SELECT '+','.join(fields)+' FROM loan_schedule WHERE loan_id=%s ORDER BY payment_no',(lid,))
  check([dict(x) for x in c.fetchall()]==[{k:s[k] for k in fields} for s in stages[-1]['schedule']],'Engine schedule differs')
  print('ENGINE_PARITY: all 12 payments and entire schedule match')
 finally:c.execute('ROLLBACK TO SAVEPOINT parity')

def run(conn,args):
 c=conn.cursor(cursor_factory=RealDictCursor);c.execute("SET LOCAL lock_timeout='10s'")
 for table,where in [('loans','id=119'),('loan_payments','loan_id=119'),('loan_schedule','loan_id=119')]:c.execute(f'SELECT id FROM {table} WHERE {where} ORDER BY id FOR UPDATE');c.fetchall()
 b=capture(c,119);c.execute('SELECT * FROM loan_payment_allocation_policies WHERE loan_id=119');b['policy']=[dict(x) for x in c.fetchall()]
 sha=hashlib.sha256(canonical(b).encode()).hexdigest();print('STATE_SHA',sha)
 if args.apply:check(sha==args.expected_state_sha,'State changed')
 check(not b['policy'],'Existing policy requires review')
 c.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY,));check(not c.fetchone(),'Already applied')
 stages,alloc,initial=replay(b);verify(c,b,stages,initial,args.engine_path)
 if args.apply:
  target=Path('/opt/backups/loan119-full-fixed-20261215/before.json');target.parent.mkdir(parents=True,exist_ok=True)
  with os.fdopen(os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:f.write(canonical(b))
 c.execute('INSERT INTO loan_payment_allocation_policies(loan_id,fixed_payment,reason) VALUES(119,%s,%s)',(FIXED,KEY))
 c.execute('DELETE FROM loan_payment_allocations WHERE payment_id=ANY(%s)',(PIDS,))
 for st in stages:
  p=st['payment'];c.execute('UPDATE loan_payments SET principal_part=%s,interest_part=%s,payment_type=%s,manual_distribution=true WHERE id=%s',(p['principal_part'],p['interest_part'],p['payment_type'],p['id']))
 for a in alloc:c.execute("INSERT INTO loan_payment_allocations(payment_id,schedule_id,component,amount,allocation_mode) VALUES(%s,%s,%s,%s,'manual')",a)
 final=stages[-1];ids=[s['id'] for s in final['schedule']]
 c.execute('DELETE FROM loan_schedule WHERE loan_id=119 AND NOT(id=ANY(%s))',(ids,))
 fields=['payment_amount','principal_amount','interest_amount','balance_after','paid_amount','paid_date','payment_id','status','overdue_days']
 for s in final['schedule']:c.execute('UPDATE loan_schedule SET '+','.join(f'{k}=%s' for k in fields)+' WHERE id=%s',tuple(s[k] for k in fields)+(s['id'],))
 c.execute("UPDATE loans SET balance=%s,monthly_payment=%s,term_months=%s,end_date=%s,status='active',updated_at=now() WHERE id=119",(final['balance'],FIXED,final['schedule'][-1]['payment_no'],final['schedule'][-1]['payment_date']))
 # Preserve original receipt evidence in audit; explicitly label reconstructed history.
 original=next(s for s in b['snapshots'] if s['payment_id']==3141);check(checksum(original['evidence'])==original['evidence_sha256'].strip(),'Snapshot checksum invalid')
 evidence=copy.deepcopy(original['evidence']);pre=stages[-2]
 pre_state=copy.deepcopy(evidence['before']);pre_state['loan'].update(balance=str(pre['balance']),monthly_payment=str(FIXED),term_months=pre['schedule'][-1]['payment_no'],end_date=str(pre['schedule'][-1]['payment_date']))
 mapped={s['id']:s for s in pre['schedule']};rows=[]
 for row in pre_state['schedule']:
  if row['id'] not in mapped:continue
  row=copy.deepcopy(row);s=mapped[row['id']]
  for k in row:
   if k in s:row[k]=s[k]
  row.update(covered_interest_v2=s['pi'],covered_principal_v2=s['pp'],covered_total_v2=s['paid_amount']);rows.append(row)
 pre_state['schedule']=rows;evidence['before']=pre_state
 with conn.cursor() as t:evidence['after']=capture_loan_state(t,119)
 evidence['basis']='Audited full reconstruction under owner-confirmed fixed-payment policy'
 evidence['correction']={'audit_key':KEY,'original_sha256':original['evidence_sha256'].strip()}
 evidence=json.loads(canonical(evidence));c.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=3141',(Json(evidence),checksum(evidence)))
 a=capture(c,119);check(b['penalties']==a['penalties'],'Historical penalty evidence changed')
 for old,new in zip(b['payments'],a['payments']):
  for k in ['id','amount','payment_date','penalty_part','source','source_ref','created_at','nbki_recorded_at','nbki_event_occurred_at','nbki_event_time_basis']:check(old[k]==new[k],f'Protected field {k}')
 check(a['loan'][0]['amount']-sum(x['principal_part'] for x in a['payments'])==final['balance'],'Persisted principal mismatch')
 for p in a['payments']:
  aa=[x for x in a['allocations'] if x['payment_id']==p['id']];check(sum(x['amount'] for x in aa)==p['amount'],'Allocation total differs')
 check(all(s['payment_amount']==FIXED for s in a['schedule'][:-1]),'Regular payment changed')
 c.execute('SELECT * FROM loan_payment_allocation_policies WHERE loan_id=119');a['policy']=[dict(x) for x in c.fetchall()]
 c.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES(%s,119,3141,%s,%s,%s)',(KEY,'Owner confirmed full historical replay: fixed 21279.71, all arrears plus current month included before early principal, reduce term only. Preserve actual receipts and historically assessed penalties; supersedes prior limited allocation correction.',Json(b,dumps=canonical),Json(a,dumps=canonical)))
 c.execute("INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(NULL,'payment_correction','loan',119,%s)",(KEY,))
 print(canonical(dict(balance=final['balance'],monthly=FIXED,end_date=final['schedule'][-1]['payment_date'],final_payment=final['schedule'][-1]['payment_amount'],payments=[dict(id=x['payment']['id'],principal=x['payment']['principal_part'],interest=x['payment']['interest_part'],early=x['early']) for x in stages])))

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--apply',action='store_true');ap.add_argument('--expected-state-sha');ap.add_argument('--engine-path');args=ap.parse_args();conn=psycopg2.connect(os.environ['DATABASE_URL'])
 try:
  run(conn,args)
  if args.apply:conn.commit()
  else:conn.rollback()
  print('APPLIED' if args.apply else 'DRY RUN rolled back')
 except BaseException:conn.rollback();raise
 finally:conn.close()
if __name__=='__main__':main()
