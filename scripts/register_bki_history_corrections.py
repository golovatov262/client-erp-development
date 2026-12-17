"""Audited, idempotent registration of the two owner-authorized history repairs.

Dry-run by default. Replays and compares the entire model under loan locks,
checks accepted archive coverage and active packages, validates both bureau
formats before commit. Never edits loans, payments, old events or receipts.
"""
import argparse,base64,copy,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg2
from psycopg2.extras import Json
from scripts.prepare_bki_history_corrections import prepare,canonical,check
from backend.nbki_lifecycle import checksum
from backend.nbki_event23_xml import build_event23_batch_xml
from backend.nbki_import import parse_source_xml
from backend.okb_xml import build as okb_build
from backend.okb_exchange import settings


def accounting_fingerprint(cur,lids,targets):
    state={}
    for table,key,ids in [('loans','id',lids),('loan_payments','loan_id',lids),
                          ('loan_schedule','loan_id',lids),('nbki_payment_posting_snapshots','loan_id',lids),
                          ('nbki_crm_events','id',targets)]:
        order='payment_id' if table=='nbki_payment_posting_snapshots' else 'id'
        cur.execute(f'SELECT row_to_json(t) FROM {table} t WHERE {key}=ANY(%s) ORDER BY {order}',(ids,))
        state[table]=cur.fetchall()
    return checksum(state)


def register(conn,plan,actor=None):
    cur=conn.cursor();org=2
    for bureau in ('nbki','okb'):
        cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(bureau+'-exchange:'+str(org),))
    lids=sorted(p['loan_id'] for p in plan)
    check(lids==[16,45],'Unexpected correction scope')
    cur.execute('SELECT id FROM loans WHERE org_id=%s AND id=ANY(%s) ORDER BY id FOR UPDATE',(org,lids))
    check([r[0] for r in cur.fetchall()]==lids,'Loan scope mismatch')
    cur.execute("SELECT id FROM nbki_crm_events WHERE loan_id=ANY(%s) AND event_kind='correction' AND status!='excluded'",(lids,))
    check(not cur.fetchall(),'Corrections already registered; inspect their delivery, do not duplicate')
    cur.execute('SELECT now()');at=cur.fetchone()[0].isoformat()
    targets_all=[e['event_id'] for p in plan for e in p['entries']]
    before_sha=accounting_fingerprint(cur,lids,targets_all)
    ids=[]
    for item in plan:
        check(checksum(prepare(conn,item['loan_id']))==checksum(item),'Model changed since preview')
        targets=[e['event_id'] for e in item['entries']]
        facts=copy.deepcopy(item['entries'][-1]['payload']['facts'])
        start=item['entries'][0]['payload']['facts']['event_occurred_at']
        uid=facts['uid']
        cur.execute('''SELECT fe.crm_event_id FROM nbki_file_events fe
            JOIN nbki_source_files f ON f.id=fe.source_file_id LEFT JOIN nbki_deals d ON d.id=fe.deal_id
            WHERE f.org_id=%s AND f.archived_at IS NULL AND fe.delivery_status='accepted'
            AND (COALESCE(fe.source_uid,d.uid)=%s OR COALESCE(fe.source_contract_no,d.contract_no)=%s)
            AND fe.event_time>=date_trunc('second',%s::timestamptz)''',(org,uid,facts['contract_no'],start))
        check(all(r[0] in targets for r in cur.fetchall()),'Accepted archive has uncovered events')
        cur.execute('''SELECT id FROM nbki_exchange_packages WHERE org_id=%s AND event_ids && %s::bigint[]
            AND status IN ('queued','processing','prepared','sending','sent','delivery_unknown')''',(org,targets))
        check(not cur.fetchall(),'Original NBKI events have active delivery')
        cur.execute('''SELECT p.id FROM okb_packages p JOIN okb_package_events pe ON pe.package_id=p.id
            WHERE p.org_id=%s AND pe.event_id=ANY(%s)
            AND p.status IN ('queued','processing','sending','sent','delivery_unknown')''',(org,targets))
        check(not cur.fetchall(),'Original OKB events have active delivery')
        info=dict(item,target_ids=targets,start_at=start)
        facts['event_occurred_at']=at
        payload=dict(correction_32=info,facts=facts,event_name='FL_Event_3_2',
                     basis='Исправление истории по ранее согласованному полному пересчёту; подтверждено владельцем для НБКИ и ОКБ')
        cur.execute("SELECT nextval(pg_get_serial_sequence('nbki_crm_events','id'))");eid=cur.fetchone()[0]
        cur.execute('''INSERT INTO nbki_crm_events(id,org_id,loan_id,source_type,source_id,event_kind,
            event_occurred_at,evidence_sha256,event_payload,event_name,subject_uid)
            VALUES(%s,%s,%s,'bki_correction',%s,'correction',%s,%s,%s,'FL_Event_3_2',%s)''',
            (eid,org,item['loan_id'],eid,at,checksum(payload),Json(payload),uid))
        ids.append(eid)
    nbki=build_event23_batch_xml(cur,org,ids)
    check(not nbki['excluded'] and len(nbki['events'])==2,'Incomplete NBKI correction batch')
    raw=base64.b64decode(nbki['content_base64']);facts=plan[0]['entries'][0]['payload']['facts']
    parsed=parse_source_xml(raw,source_id=facts['source']['source_id'],source_inn=facts['source']['inn'])
    check(parsed['events_count']==2 and len(parsed['deals'])==2,'NBKI receipt parser did not recognize corrections')
    okb=okb_build(cur,org,ids,settings(cur,org)['sin'])
    check(len(okb['events'])==2,'Incomplete OKB correction batch')
    check(accounting_fingerprint(cur,lids,targets_all)==before_sha,'Original accounting or event evidence changed')
    cur.execute('INSERT INTO audit_log(user_id,action,entity,entity_id,details) VALUES(%s,%s,%s,%s,%s)',
        (actor,'bki_history_correction','nbki_crm_events',org,canonical(dict(event_ids=ids,loans=lids,plan_sha256=checksum(plan),accounting_sha256=before_sha,bureau=['nbki','okb']))))
    return dict(event_ids=ids,loans=lids,history_groups=sum(len(p['entries']) for p in plan),
                nbki_xsd_valid=nbki['xsd_valid'],okb_xsd_valid=True,accounting_sha256=before_sha,plan_sha256=checksum(plan))

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--plan',required=True);ap.add_argument('--apply',action='store_true');ap.add_argument('--actor',type=int);args=ap.parse_args()
    plan=json.loads(Path(args.plan).read_text())
    with psycopg2.connect(os.environ['DATABASE_URL']) as conn:
        result=register(conn,plan,args.actor)
        if args.apply:conn.commit()
        else:conn.rollback()
        print(json.dumps(dict(result,applied=args.apply),ensure_ascii=False))
