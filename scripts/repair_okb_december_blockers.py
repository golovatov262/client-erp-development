"""Audited repair of untransmitted November postings; dry-run unless --apply.

No statement inference or payment amount changes. Original snapshots and events
are archived. Refuse any target already exported to either bureau.
"""
import argparse
import copy
import hashlib
import json
import os
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import psycopg2
from psycopg2.extras import Json, RealDictCursor
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.nbki_crm_debt import split_posting_snapshot_debt, estimate_posting_snapshot_interest
from backend.nbki_smp import preview_smp_from_posting_snapshot
from backend.nbki_debt_preview import preview_debt
from backend.nbki_lifecycle import facts_from_snapshot
from backend.nbki_event23_xml import build_event23_xml
from backend.nbki_delivery import delivery_state as nbki_state
from backend.okb_delivery import delivery_state as okb_state

KEY = 'okb-november-posting-repair-20261215-v1'
TARGETS = {110: (3069, 988, 989), 19: (3088, 1242, 1243), 96: (3147, 1282, 1283)}
HASHES = {3069:'543774eec63f572955107efdc990d14c838d4103442b58b14046c9d3f4df55f6',3088:'0a3a9004c03447bde376e9b64114291dbbe5818586bd4c9ba4e499e45d6e8730',3147:'55d13c00dd803ca87721aacbbcc877089774c3270b5e868f2f131f43030103d8'}
D = Decimal

def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str)
def digest(v):return hashlib.sha256(canonical(v).encode()).hexdigest()
def require(v,msg):
    if not v:raise ValueError(msg)
def fetch(cur,sql,args=()):
    with cur.connection.cursor(cursor_factory=RealDictCursor) as q:
        q.execute(sql,args);return json.loads(canonical(q.fetchall()))

def revised_posting(original,loan_id,delta):
    result=copy.deepcopy(original)
    for side in ('before','after'):
        state=result[side]
        if loan_id==110:
            row=next(r for r in state['schedule'] if r['id']==116951)
            require(D(row['penalty_amount'])==D('80.82'),'Penalty baseline changed')
            row['penalty_amount']='85.83'
        if loan_id==96:
            state['loan']['balance']=str(D(state['loan']['balance'])+delta)
    result['basis']='Audited correction of CRM posting evidence; original retained in loan_payment_correction_audit'
    result['correction']={'key':KEY,'original_sha256':digest(original),'principal_delta':str(delta)}
    return result

class BeforePostingCursor:
    """Interest replay before the target movement, retaining prior real postings."""
    def __init__(self,cur,pid):self.cur,self.pid=cur,pid
    def execute(self,sql,args):
        self.query=sql;self.cur.execute(sql,args)
    def fetchone(self):return self.cur.fetchone()
    def fetchall(self):
        rows=self.cur.fetchall()
        if 'SELECT p.id,p.payment_date,p.principal_part' in self.query:
            rows=[(r[0],r[1],D('0'),*r[3:]) if r[0]==self.pid else r for r in rows]
        return rows

def prepayment_payload(cur,payload,posting,at,delta):
    p=copy.deepcopy(payload);s=p['snapshot'];lid=posting['loan_id'];pid=posting['payment_id'];day=date.fromisoformat(posting['payment_date'])
    s['occurred_at']=at.isoformat();s['accounting_date']=day.isoformat()
    if lid==96:
        for r in s['payments']:
            if r['id']==2654:
                require(D(str(r['principal_part']))==D('6337.22'),'Frozen October principal changed')
                r['principal_part']='5613.46';r['interest_part']='9386.54'
        s['loan']['balance']=str(D(str(s['loan']['balance']))+delta)
    if lid==110:
        row=next(r for r in s['schedule'] if r['id']==116951)
        require(D(str(row['penalty_amount']))==D('80.82'),'Prepayment penalty changed');row['penalty_amount']='85.83'
    facts,principal=facts_from_snapshot(s)
    replay=copy.deepcopy(posting);replay['after']=copy.deepcopy(posting['before'])
    sha=digest(replay)
    debt=split_posting_snapshot_debt(replay,sha,lid,pid,day)
    interest=estimate_posting_snapshot_interest(BeforePostingCursor(cur,pid),replay,sha,lid,pid,day)
    accounting={'status':'checked','principal_after':str(principal)}
    preview=preview_debt(accounting,debt,interest)
    smp=preview_smp_from_posting_snapshot(replay,sha,lid,pid,day,debt)
    require(preview['status']=='candidate_from_crm_components',str((debt,interest,preview)))
    require(smp['status']=='candidate_from_posting_snapshot_schedule',str(smp))
    p.update(facts=facts,blockers=[],debt_evidence=dict(as_of=str(day),debt=debt,interest=interest,preview=preview,smp=smp,accounting=accounting))
    p['correction']={'key':KEY,'previous_payload_sha256':digest(payload),'basis':'Replayed from archived pre-payment state and verified ledger correction'}
    return p

def run(conn):
    cur=conn.cursor();cur.execute('SELECT pg_advisory_xact_lock(121526)')
    cur.execute('SELECT id FROM loans WHERE id IN (19,96,110) ORDER BY id FOR UPDATE');cur.fetchall()
    reports=[]
    for lid,(pid,eid,pair) in TARGETS.items():
        cur.execute('SELECT 1 FROM loan_payment_correction_audit WHERE correction_key=%s',(KEY+':'+str(lid),))
        require(not cur.fetchone(),'Repair already applied to '+str(lid))
        cur.execute('SELECT id FROM loan_payments WHERE id=%s FOR UPDATE',(pid,))
        cur.execute('SELECT id FROM nbki_crm_events WHERE id=ANY(%s) ORDER BY id FOR UPDATE',([eid,pair],));cur.fetchall()
        for event in (eid,pair):
            for provider,fn in [('nbki',nbki_state),('okb',okb_state)]:
                state=fn(cur,2,event);require(state['status'] not in ('accepted','exported'),f'{provider}: event {event} is already transmitted: {state}')
        before={
            'loan':fetch(cur,'SELECT * FROM loans WHERE id=%s',(lid,)),
            'payment':fetch(cur,'SELECT * FROM loan_payments WHERE id=%s',(pid,)),
            'schedule':fetch(cur,'SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY id',(lid,)),
            'snapshot':fetch(cur,'SELECT * FROM nbki_payment_posting_snapshots WHERE payment_id=%s',(pid,)),
            'events':fetch(cur,'SELECT * FROM nbki_crm_events WHERE id=ANY(%s) ORDER BY id',([eid,pair],))}
        original=before['snapshot'][0]['evidence'];require(digest(original)==HASHES[pid],'Snapshot changed')
        require(before['snapshot'][0]['evidence_sha256'].strip()==HASHES[pid],'Snapshot checksum mismatch')
        payment=before['payment'][0];delta=D('0')
        if lid==110:
            cur.execute('SELECT accepted_variance FROM nbki_penalty_reconciliation_decisions WHERE loan_id=110');require(cur.fetchone()[0]==D('5.01'),'No historical confirmation')
            cur.execute('SELECT sum(penalty_amount) FROM loan_schedule WHERE loan_id=110');require(cur.fetchone()[0]==D('209.63'),'Current assessed penalty changed')
            cur.execute('SELECT sum(penalty_part) FROM loan_payments WHERE loan_id=110');require(cur.fetchone()[0]==D('214.64'),'Paid penalty changed')
            cur.execute('UPDATE loan_schedule SET penalty_amount=penalty_amount+5.01 WHERE id=116951 AND loan_id=110 AND penalty_amount=80.82');require(cur.rowcount==1,'Penalty row changed')
        if lid==96:
            cur.execute('SELECT principal_part,interest_part FROM loan_payments WHERE id=2654 AND loan_id=96')
            require(cur.fetchone()==(D('5613.46'),D('9386.54')),'October correction changed')
            cur.execute("SELECT count(*) FROM audit_log WHERE entity='loan' AND entity_id=96 AND action='update_payment' AND details LIKE 'Платёж #2654:%%' AND created_at='2026-12-01 06:25:02.238776'")
            require(cur.fetchone()[0]==1,'October correction audit missing')
            cur.execute('SELECT amount-COALESCE((SELECT sum(principal_part) FROM loan_payments WHERE loan_id=96 AND (payment_date,id)<(%s,%s)),0) FROM loans WHERE id=96',(payment['payment_date'],pid))
            expected=cur.fetchone()[0];delta=expected-D(original['before']['loan']['balance'])
            require(delta==D('723.76'),'Unexpected principal correction')
            require(D(original['after']['loan']['balance'])+delta==D(before['loan'][0]['balance']),'Later payments or balance changes')
        corrected=revised_posting(original,lid,delta) if lid!=19 else original
        if lid!=19:
            cur.execute('UPDATE nbki_payment_posting_snapshots SET evidence=%s,evidence_sha256=%s WHERE payment_id=%s',(Json(corrected),digest(corrected),pid))
            cur.execute('UPDATE nbki_crm_events SET evidence_sha256=%s WHERE id=%s',(digest(corrected),eid))
        at=datetime.fromisoformat(payment['nbki_event_occurred_at'])
        if lid==19:
            at=datetime.fromisoformat(before['snapshot'][0]['captured_at'])
            require(at==datetime.fromisoformat('2026-11-30T07:15:56.282446+00:00'),'Unexpected actual posting time')
            cur.execute("UPDATE loan_payments SET nbki_event_occurred_at=%s,nbki_event_time_basis='crm_posted' WHERE id=%s",(at,pid))
            cur.execute('UPDATE nbki_crm_events SET event_occurred_at=%s WHERE id=%s',(at,eid))
        old=next(e for e in before['events'] if e['id']==pair)
        require(digest(old['event_payload'])==old['evidence_sha256'].strip(),'Prepayment checksum mismatch')
        p=prepayment_payload(cur,old['event_payload'],corrected,at,delta)
        cur.execute('INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES(%s,%s,%s)',(pair,Json(old['event_payload']),old['evidence_sha256']))
        cur.execute('UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s,event_occurred_at=%s WHERE id=%s',(Json(p),digest(p),at,pair))
        after={'snapshot':fetch(cur,'SELECT * FROM nbki_payment_posting_snapshots WHERE payment_id=%s',(pid,)), 'events':fetch(cur,'SELECT * FROM nbki_crm_events WHERE id=ANY(%s) ORDER BY id',([eid,pair],)), 'payment':fetch(cur,'SELECT * FROM loan_payments WHERE id=%s',(pid,)), 'schedule':fetch(cur,'SELECT * FROM loan_schedule WHERE loan_id=%s ORDER BY id',(lid,))}
        for field in ('amount','principal_part','interest_part','penalty_part','payment_date'):
            require(payment[field]==after['payment'][0][field],'Payment accounting changed')
        cur.execute('INSERT INTO loan_payment_correction_audit(correction_key,loan_id,payment_id,reason,before_state,after_state) VALUES(%s,%s,%s,%s,%s,%s)',(KEY+':'+str(lid),lid,pid,'Owner requested unblock OKB: authorized 5.01 historical penalty accrual; actual CRM posting timestamp; reconcile subsequent evidence with audited October payment correction',Json(before),Json(after)))
        for event in (eid,pair):
            xml=build_event23_xml(cur,2,event,bureau='okb');require(xml['xsd_valid'],'XSD failed')
        reports.append({'loan_id':lid,'events':[eid,pair],'principal_correction':str(delta),'xsd_valid':True})
    print(json.dumps(reports,ensure_ascii=False))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    conn=psycopg2.connect(os.environ['DATABASE_URL'])
    try:
        run(conn)
        if args.apply:conn.commit();print('APPLIED')
        else:conn.rollback();print('DRY RUN: rolled back')
    finally:conn.close()
