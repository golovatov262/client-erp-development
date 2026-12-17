"""Reconcile rejected event 796 with posted payment 2731 and audit 6660.

No live accounting changes. Dry-run by default; preserves the previous payload
and the original rejected XML, and verifies that only two FL28 amounts change.
"""
import argparse,base64,copy,json,os,sys,xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg2
from psycopg2.extras import Json
from backend.nbki_lifecycle import checksum,facts_from_snapshot
from backend.nbki_event23_xml import build_event23_xml
from backend.nbki_delivery import check_delivery as nbki_check,_shape
from backend.okb_delivery import check_delivery as okb_check


def require(ok,message):
    if not ok:raise ValueError(message)


def repair(conn):
    cur=conn.cursor()
    for b in ('nbki','okb'):cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(b+'-exchange:3',))
    cur.execute('SELECT id FROM loans WHERE id=145 AND org_id=3 FOR UPDATE');require(cur.fetchone(),'Wrong loan')
    cur.execute('SELECT event_payload,evidence_sha256 FROM nbki_crm_events WHERE id=796 AND loan_id=145 AND org_id=3 FOR UPDATE')
    old,sha=cur.fetchone();require(checksum(old)==sha.strip(),'Frozen checksum mismatch')
    nbki_check(cur,3,796);okb_check(cur,3,796)
    cur.execute('''SELECT fe.delivery_status FROM nbki_file_events fe JOIN nbki_source_files f ON f.id=fe.source_file_id
        WHERE f.org_id=3 AND f.reg_number='GU01LL000001_20261217_141130' AND fe.order_num=55 AND fe.crm_event_id=796''')
    require(cur.fetchone()==('rejected',),'Expected rejection receipt not found')
    cur.execute('SELECT details FROM audit_log WHERE id=6660 AND action=\'update_payment\' AND entity_id=145')
    audit=cur.fetchone();require(audit and '7137.23' in audit[0] and '#2731:' in audit[0],'Missing manager posting audit')
    cur.execute("SELECT amount,principal_part,interest_part,penalty_part,payment_date FROM loan_payments WHERE id=2731 AND loan_id=145")
    row=cur.fetchone();require(row and row[:4]==tuple(map(D,('10000','2862.77','7137.23','0'))) and str(row[4])=='2026-10-26','Approved payment changed')
    cur.execute("SELECT sum(amount) FROM loan_payment_allocations WHERE payment_id=2731 AND component='interest' AND schedule_id IS NULL")
    require(cur.fetchone()[0]==D('1162.05'),'Missing allocated interest evidence')
    frozen=copy.deepcopy(old);pays=frozen['snapshot']['payments']
    for p in pays:
        cur.execute('SELECT amount,principal_part,interest_part,penalty_part,payment_date FROM loan_payments WHERE id=%s AND loan_id=145',(p['id'],));actual=cur.fetchone()
        require(actual is not None and str(actual[4])==p['payment_date'],'Payment identity changed')
        expected=tuple(D(str(p[k])) for k in ('amount','principal_part','interest_part','penalty_part'))
        if p['id']==2731:
            require(expected==tuple(map(D,('10000','2862.77','5975.18','0'))),'Already repaired or unexpected old payment')
            p['interest_part']=str(actual[2])
        else:require(actual[:4]==expected,'Another historical payment changed')
    facts,principal=facts_from_snapshot(frozen['snapshot'])
    require({k:v for k,v in facts.items() if k!='payment'}=={k:v for k,v in old['facts'].items() if k!='payment'},'Other facts changed')
    require(old['debt_evidence']['interest']['period_start']=='2026-10-31' and old['debt_evidence']['interest']['interest_covered_in_period']=='0.00','Unexpected interest period')
    require(facts['payment']['last_payment_date']<'2026-10-31','Payment affects current accrual period')
    frozen['facts']=facts
    cur.execute('INSERT INTO nbki_event_payload_revisions(event_id,previous_payload,previous_sha256) VALUES(796,%s,%s)',(Json(old),sha))
    cur.execute('UPDATE nbki_crm_events SET event_payload=%s,evidence_sha256=%s WHERE id=796',(Json(frozen),checksum(frozen)))
    result=build_event23_xml(cur,3,796,_include_related=False)
    cur.execute('SELECT xml_payload FROM nbki_exchange_packages WHERE id=20 AND org_id=3');original=ET.fromstring(bytes(cur.fetchone()[0]))
    old_node=[n for n in original.findall('.//Events/*') if n.get('orderNum')=='55'][0]
    new_node=ET.fromstring(base64.b64decode(result['content_base64'])).find('.//Events/*')
    expected=copy.deepcopy(old_node)
    expected.find('./FL_25_26_27_28_Group/FL_28_Payment/paymentPercentSum').text='7137.23'
    expected.find('./FL_25_26_27_28_Group/FL_28_Payment/totalPercentSum').text='193268.77'
    expected.set('orderNum',new_node.get('orderNum'))
    require(_shape(expected)==_shape(new_node),'Unexpected XML change outside corrected FL28 amounts')
    cur.execute('INSERT INTO audit_log(action,entity,entity_id,details) VALUES(%s,%s,%s,%s)',
        ('repair_nbki_rejected_payment_totals','nbki_crm_events',796,json.dumps(dict(payment_id=2731,posting_audit_id=6660,previous_sha256=sha.strip(),corrected_sha256=checksum(frozen)),ensure_ascii=False)))
    return dict(event_id=796,loan_id=145,payment_interest='7137.23',total_interest='193268.77',xsd_valid=result['xsd_valid'],only_two_xml_amounts_changed=True)

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--apply',action='store_true');args=ap.parse_args()
    with psycopg2.connect(os.environ['DATABASE_URL']) as conn:
        result=repair(conn)
        if args.apply:conn.commit()
        else:conn.rollback()
        print(json.dumps(dict(result,applied=args.apply)))
