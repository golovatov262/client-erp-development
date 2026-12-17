"""Reconstruct dated reporting evidence in session-local tables; no ledger writes."""
import argparse,copy,json,os,sys
from datetime import date,datetime
from decimal import Decimal as D
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor,Json
from backend.nbki_lifecycle import capture,facts_from_snapshot,debt_evidence,checksum,obligation_event
from scripts.rebuild_loan16_full_history import rebuild as rebuild16
from scripts.rebuild_loan45_payment_history import rebuild as rebuild45
KEYS={16:'loan16-full-due-date-correction-20261202-v1',45:'loan-45-full-scheduled-history-20261120'}
TABLES={'loan':'loans','payments':'loan_payments','schedule':'loan_schedule','allocations':'loan_payment_allocations','snapshots':'nbki_payment_posting_snapshots','events':'nbki_crm_events'}

def canonical(v):return json.dumps(v,default=str,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def check(value,message):
    if not value:raise ValueError(message)


def typed_audit(conn,schema,data):
    result=copy.deepcopy(data)
    with conn.cursor(cursor_factory=RealDictCursor) as q:
        for key,table in TABLES.items():
            q.execute(sql.SQL('SELECT * FROM jsonb_populate_recordset(NULL::{},%s)').format(sql.Identifier(schema,table)),(Json(data[key]),))
            result[key]=[dict(r) for r in q.fetchall()]
    return result


def temporary_tables(cur,schema,lid):
    for table,where in [('loans','id'),('loan_payments','loan_id'),('loan_schedule','loan_id'),('loan_payment_allocations',None)]:
        cur.execute(sql.SQL('CREATE TEMP TABLE {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP').format(sql.Identifier(table),sql.Identifier(schema,table)))
        cur.execute(sql.SQL('ALTER TABLE {} ADD PRIMARY KEY(id)').format(sql.Identifier('pg_temp',table)))
        if where:
            cur.execute(sql.SQL('INSERT INTO {} SELECT * FROM {} WHERE {}=%s').format(sql.Identifier(table),sql.Identifier(schema,table),sql.Identifier(where)),(lid,))


def apply_stage(cur,stage,stages,schedule_evidence,day,loan_status):
    ids=[s['payment']['id'] for s in stages]
    cur.execute('DELETE FROM loan_payments WHERE NOT (id=ANY(%s))',(ids,))
    for step in stages:
        p=step['payment']
        cur.execute('UPDATE loan_payments SET principal_part=%s,interest_part=%s,penalty_part=%s WHERE id=%s',(p['principal_part'],p['interest_part'],p['penalty_part'],p['id']))
    cur.execute('UPDATE loans SET balance=%s,monthly_payment=%s,status=%s',(stage['balance'],stage['monthly'],loan_status))
    penalties={r['id']:r['penalty_amount'] for r in schedule_evidence}
    for row in stage['schedule']:
        check(row['id'] in penalties,'No historical penalty evidence for schedule row')
        paid=row['paid_amount'];full=paid>=row['payment_amount']
        status='paid' if full else ('overdue' if row['payment_date']<day else 'partial' if paid else 'pending')
        cur.execute('''UPDATE loan_schedule SET payment_amount=%s,principal_amount=%s,interest_amount=%s,
            balance_after=%s,paid_amount=%s,paid_date=%s,payment_id=%s,status=%s,overdue_days=%s,penalty_amount=%s WHERE id=%s''',
            (row['payment_amount'],row['principal_amount'],row['interest_amount'],row['balance_after'],paid,row.get('paid_date'),row.get('payment_id'),status,max(0,(day-row['payment_date']).days),penalties[row['id']],row['id']))
    cur.execute('DELETE FROM loan_payment_allocations')
    for i,(pid,sid,component,amount) in enumerate(stage['allocations'],1):
        cur.execute("INSERT INTO loan_payment_allocations(id,payment_id,schedule_id,component,amount,allocation_mode) VALUES(%s,%s,%s,%s,%s,'manual')",(-i,pid,sid,component,amount))


def prepare(conn,lid):
    cur=conn.cursor();cur.execute('SELECT current_schema()');schema=cur.fetchone()[0]
    cur.execute('SELECT before_state,after_state FROM loan_payment_correction_audit WHERE loan_id=%s AND correction_key=%s',(lid,KEYS[lid]));record=cur.fetchone();check(record,'Missing authorized reconstruction')
    original,after=record;before=typed_audit(conn,schema,original)
    if lid==16:stages,initial=rebuild16(before)
    else:_,stages,initial=rebuild45(before,capture_stages=True)
    by_pid={s['payment']['id']:i for i,s in enumerate(stages)}
    # Replayed amounts must equal both the authorized result and the actual ledger.
    for stage in stages:
        p=stage['payment'];cur.execute('SELECT amount,principal_part,interest_part,penalty_part FROM loan_payments WHERE id=%s AND loan_id=%s',(p['id'],lid))
        check(cur.fetchone()==tuple(p[k] for k in ('amount','principal_part','interest_part','penalty_part')),'Current ledger differs from authorized reconstruction')
    with conn.cursor(cursor_factory=RealDictCursor) as q:
        q.execute("SELECT * FROM nbki_crm_events WHERE loan_id=%s AND status!='excluded' ORDER BY event_occurred_at,CASE WHEN event_payload->>'reporting_kind' IN ('payment_accrual','due_accrual') THEN 0 ELSE 1 END,id",(lid,));events=[dict(r) for r in q.fetchall()]
    entries=[]
    for event in events:
        check(event['event_name'] in (None,'FL_Event_2_3'),'Unreviewed event type in correction interval')
        old=event['event_payload']
        cur.execute('SAVEPOINT model_event')
        try:
            temporary_tables(cur,schema,lid)
            if old:
                check(checksum(old)==event['evidence_sha256'].strip(),'Original lifecycle evidence hash mismatch')
                frozen=copy.deepcopy(old['snapshot'])
                existing=[p['id'] for p in frozen['payments']]
                chosen=[s for s in stages if s['payment']['id'] in existing]
                check(len(chosen)==len(existing),'Historical payment set differs')
                historical_schedule=frozen['schedule']
                day=date.fromisoformat(frozen.get('accounting_date') or old['facts']['payment']['date'])
            else:
                pid=event['source_id'];chosen=stages[:by_pid[pid]+1]
                cur.execute('SELECT evidence,evidence_sha256 FROM nbki_payment_posting_snapshots WHERE payment_id=%s',(pid,));posting,sha=cur.fetchone()
                check(checksum(posting)==sha.strip(),'Original posting evidence hash mismatch')
                historical_schedule=posting['after']['schedule'];day=date.fromisoformat(posting['payment_date'])
                frozen=capture(cur,lid,event['event_occurred_at'])
            check(chosen,'No payment stage for correction')
            stage=chosen[-1]
            apply_stage(cur,stage,chosen,historical_schedule,day,frozen['loan']['status'])
            # Keep master data/terms from the operation snapshot; refresh only approved accounting.
            modeled=capture(cur,lid,event['event_occurred_at'])
            for key in ('loan','schedule','payments'):
                if key=='loan':
                    frozen[key].update({k:modeled[key][k] for k in ('balance','monthly_payment','status')})
                else:frozen[key]=modeled[key]
            frozen['accounting_date']=str(day);frozen['occurred_at']=event['event_occurred_at'].isoformat()
            facts,principal=facts_from_snapshot(frozen)
            evidence=debt_evidence(cur,frozen,principal)
            payload=dict(snapshot=frozen,facts=facts,debt_evidence=evidence,event_name='FL_Event_2_3',include_due_today=(old or {}).get('include_due_today',False))
            node=obligation_event(payload)
            entries.append(dict(event_id=event['id'],source_type=event['source_type'],payload=json.loads(canonical(payload))))
            print(json.dumps(dict(loan=lid,event=event['id'],principal=str(principal),interest=evidence['preview']['term_interest_candidate'],payment=facts['payment']['principal']),ensure_ascii=False),flush=True)
        finally:cur.execute('ROLLBACK TO SAVEPOINT model_event');cur.execute('RELEASE SAVEPOINT model_event')
    return dict(loan_id=lid,audit_key=KEYS[lid],audit_sha256=checksum(original),entries=entries)

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--output',required=True);args=ap.parse_args()
    with psycopg2.connect(os.environ['DATABASE_URL']) as conn:
        result=[prepare(conn,lid) for lid in KEYS]
        fd=os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as output:output.write(canonical(result))
        os.chmod(args.output,0o600);conn.rollback()
        print('PREPARED',sum(len(r['entries']) for r in result))
