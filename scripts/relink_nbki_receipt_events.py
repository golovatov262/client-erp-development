"""Replay receipt linkage after timestamp precision fix. Dry run unless --apply."""
import argparse
import json
import os
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg2
from backend.nbki_delivery import sync_file_delivery
from backend.bki_period_coverage import coverage


def repair(conn, org):
    cur=conn.cursor()
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",('nbki-exchange:'+str(org),))
    cur.execute('''SELECT id FROM nbki_source_files f WHERE org_id=%s AND archived_at IS NULL
        AND EXISTS(SELECT 1 FROM nbki_file_events e WHERE e.source_file_id=f.id AND e.crm_event_id IS NULL)
        ORDER BY id FOR UPDATE''',(org,))
    files=[r[0] for r in cur.fetchall()]
    cur.execute('''SELECT e.source_file_id,e.order_num,e.crm_event_id,e.delivery_status,e.reported_accepted
        FROM nbki_file_events e WHERE source_file_id=ANY(%s) ORDER BY 1,2 FOR UPDATE''',(files,))
    before=cur.fetchall()
    initial=coverage(cur,org,'nbki')
    for fid in files:sync_file_delivery(cur,fid)
    cur.execute('''SELECT e.source_file_id,e.order_num,e.crm_event_id,e.delivery_status,e.reported_accepted
        FROM nbki_file_events e WHERE source_file_id=ANY(%s) ORDER BY 1,2''',(files,))
    after=cur.fetchall()
    changes=[]
    from collections import Counter
    duplicates=Counter((row[0],row[2]) for row in before if row[2] is not None)
    if len(before)!=len(after):raise ValueError('Receipt event count changed')
    for old,new in zip(before,after):
        if old[:2]!=new[:2] or old[3:]!=new[3:]:raise ValueError('Receipt outcome changed')
        if old[2] is not None and old[2]!=new[2] and (new[2] is None or duplicates[(old[0],old[2])]<2):
            raise ValueError('Existing unique linkage changed')
        if old!=new:changes.append(dict(file_id=new[0],order_num=new[1],event_id=new[2],previous_event_id=old[2],status=new[3]))
    return dict(org=org,changes=changes,before=initial,after=coverage(cur,org,'nbki'))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--org',type=int,required=True)
    p.add_argument('--apply',action='store_true');p.add_argument('--audit-file',required=True)
    args=p.parse_args()
    with psycopg2.connect(os.environ['DATABASE_URL']) as conn:
        result=repair(conn,args.org)
        Path(args.audit_file).write_text(json.dumps(result,ensure_ascii=False,indent=2))
        if args.apply:conn.commit()
        else:conn.rollback()
        print(json.dumps(dict(applied=args.apply,links_restored=len(result['changes']),before=result['before'],after=result['after']),ensure_ascii=False))
