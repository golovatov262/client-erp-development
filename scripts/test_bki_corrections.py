import copy,gzip,hashlib,unittest
from datetime import datetime,timezone
from decimal import Decimal
from unittest.mock import patch,Mock
import xml.etree.ElementTree as ET
from backend.bki_corrections import correction_node,build
from backend.nbki_debt_changes import review_debt_change
from backend.nbki_import import parse_source_xml
from backend.bki_period_coverage import summarize
from scripts.test_nbki_lifecycle import LifecycleTests


class CorrectionTests(unittest.TestCase):
    def payload(self):
        inner=LifecycleTests().payload('FL_Event_2_3')
        info=dict(loan_id=inner['facts']['loan_id'],target_ids=[10],start_at=inner['facts']['event_occurred_at'],entries=[dict(event_id=10,payload=inner)])
        facts=dict(inner['facts'],event_occurred_at='2026-12-17T12:00:00+00:00')
        return dict(facts=facts,correction_32=info)

    def node(self,p):
        f=p['correction_32']['entries'][0]['payload']['facts']
        with patch('backend.nbki_lifecycle.facts_from_snapshot',return_value=(f,Decimal('0'))),patch('backend.nbki_debt_changes.evidence_state',return_value={'term_principal':'0','overdue_principal':'0'}):
            return correction_node(p,'nbki')

    def test_wrapper_xsd_preserves_historical_time_and_separate_numbering(self):
        p=self.payload();node=self.node(p);LifecycleTests().assert_schema(node)
        self.assertEqual(node.get('operationCode'),'C.1')
        self.assertEqual(node.get('startDateTime'),p['correction_32']['start_at'])
        self.assertEqual(node.find('FL_Event_2_3').get('eventDateTime'),p['correction_32']['start_at'])
        self.assertEqual(node.find('FL_Event_2_3').get('orderNum'),'1')

    def test_reject_missing_duplicate_wrong_uid_and_invalid_timeline(self):
        for change in ('missing','duplicate','uid','start','future'):
            p=self.payload();info=p['correction_32']
            if change=='missing':info['target_ids'].append(11)
            if change=='duplicate':info['entries']*=2
            if change=='uid':p['facts']['uid']='different'
            if change=='start':info['start_at']='2026-12-18T00:00:00+00:00'
            if change=='future':p['facts']['event_occurred_at']='2025-01-01T00:00:00+00:00'
            with self.subTest(change=change),self.assertRaises(ValueError):self.node(p)

    def test_frozen_checksum_required_before_build(self):
        with self.assertRaisesRegex(ValueError,'Контрольная сумма'):
            build(Mock(),2,1,(self.payload(),'invalid'))

    def test_receipt_parser_counts_wrapper_once_and_retains_uid(self):
        node=self.node(self.payload())
        root=ET.Element('Document',sourceID='QY01GG000001',inn='4307012081',schemaVersion='5.1',regNumberDoc='QY01GG000001_20261217_120000',subjectsCount='1',groupBlocksCount='1')
        subject=ET.SubElement(ET.SubElement(root,'Data'),'Subject_FL')
        ET.SubElement(subject,'Events').append(node)
        r=parse_source_xml(ET.tostring(root))
        self.assertEqual(r['events_count'],1)
        self.assertEqual(r['events'][0]['event_name'],'FL_Event_3_2')
        self.assertEqual(r['events'][0]['event_time'],datetime(2026,12,17,12,tzinfo=timezone.utc))
        self.assertEqual(len(r['deals']),1)
        node.find('FL_Event_2_3/FL_17_DealUid/uid').text='wrong'
        with self.assertRaisesRegex(ValueError,'другой УИД'):parse_source_xml(ET.tostring(root))

    def test_accepted_correction_baseline_uses_historical_state_time(self):
        p=self.payload();node=self.node(p)
        root=ET.Element('Document');ET.SubElement(root,'Events').append(node)
        raw=ET.tostring(root);cur=Mock();cur.fetchone.return_value=(1,'test',1,datetime(2026,12,17,12,tzinfo=timezone.utc),gzip.compress(raw),hashlib.sha256(raw).hexdigest(),'FL_Event_3_2')
        with patch('backend.nbki_debt_changes.evidence_state',return_value={}):
            r=review_debt_change(cur,2,p['facts']['uid'],datetime(2026,12,18,tzinfo=timezone.utc),{})
        self.assertTrue(r['baseline']['correction'])
        self.assertEqual(r['baseline']['event_at'],p['correction_32']['start_at'])

    def test_replaced_versions_are_not_accepted_or_new(self):
        day=datetime(2026,11,1).date()
        r=summarize([(day,'superseded',3)],day)['months'][0]
        self.assertEqual((r['new'],r['accepted'],r['superseded']),(0,0,3))
        self.assertEqual(r['status'],'superseded')

if __name__=='__main__':unittest.main()
