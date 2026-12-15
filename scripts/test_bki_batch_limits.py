"""Package boundaries must never split pending accrual/payment pairs."""
import base64
import unittest
from unittest.mock import Mock, patch
from backend.nbki_reporting_policy import limit_paired_ids
from backend.nbki_event23_xml import build_event23_batch_xml


class BatchLimitTests(unittest.TestCase):
    def test_boundary_pair_moves_together(self):
        with patch('backend.nbki_reporting_policy.reporting_pairs', return_value=[(100,101)]):
            selected, deferred = limit_paired_ids(Mock(), 3, list(range(1,102)))
        self.assertEqual(selected, list(range(1,100)))
        self.assertEqual(deferred, [100,101])

    def test_pair_first_and_single_last(self):
        with patch('backend.nbki_reporting_policy.reporting_pairs', return_value=[(1,101)]):
            selected, deferred = limit_paired_ids(Mock(), 3, list(range(1,102)))
        self.assertEqual(len(selected),100)
        self.assertTrue({1,101}.issubset(selected))
        self.assertEqual(deferred,[100])

    def test_transitive_groups_stay_together(self):
        with patch('backend.nbki_reporting_policy.reporting_pairs', return_value=[(3,4),(4,5)]):
            selected, deferred = limit_paired_ids(Mock(),3,[1,2,3,4,5],4)
        self.assertEqual(selected,[1,2])
        self.assertEqual(deferred,[3,4,5])

    def test_exact_limit_and_duplicates(self):
        selected, deferred = limit_paired_ids(None,3,list(range(1,101))+[1])
        self.assertEqual(len(selected),100)
        self.assertEqual(deferred,[])

    def test_expanded_batch_for_each_bureau(self):
        def event(cur,org,eid,**kwargs):
            xml=f'''<Document regNumberDoc="REG"><Source/><Data><Subject_FL><Title/>
            <Events><FL_Event_2_3 eventDateTime="2026-12-01T12:00:00+03:00"/></Events>
            </Subject_FL></Data></Document>'''
            return dict(content_base64=base64.b64encode(xml.encode()).decode(),uid='A',contract_no='A')
        for bureau in ('nbki','okb'):
            with self.subTest(bureau=bureau), \
                 patch('backend.nbki_reporting_policy.paired_ids',return_value=list(range(1,102))) as pairs, \
                 patch('backend.nbki_reporting_policy.reporting_pairs',return_value=[(100,101)]), \
                 patch('backend.nbki_event23_xml.build_event23_xml',side_effect=event), \
                 patch('backend.nbki_event23_xml._validate_xsd',return_value={}):
                result=build_event23_batch_xml(Mock(),3,list(range(1,101)),bureau=bureau)
                self.assertEqual(len(result['events']),99)
                self.assertEqual(result['deferred_event_ids'],[100,101])
                pairs.assert_called_once_with(unittest.mock.ANY,3,list(range(1,101)),bureau=bureau)

    def test_prepare_uses_bounded_result_and_checks_reservations(self):
        from backend.nbki_exchange import admin
        cur, conn = Mock(), Mock()
        cur.fetchone.return_value = (42,)
        ids = list(range(1,101))
        built = dict(file_name='TEST.xml', content_base64=base64.b64encode(b'<Document/>').decode(),
                     events=[dict(event_id=eid) for eid in ids], excluded=[], deferred_event_ids=[101])
        with patch('backend.nbki_exchange.settings',return_value={}), \
             patch('backend.nbki_exchange.ensure_ready'), \
             patch('backend.nbki_event23_xml.build_event23_batch_xml',return_value=built) as build, \
             patch('backend.nbki_exchange.reserved') as reserved:
            result = admin(cur,conn,3,'POST',dict(action='exchange_prepare',event_ids=ids),1)
        build.assert_called_once_with(cur,3,ids)
        reserved.assert_called_once_with(cur,3,ids)
        self.assertEqual(result['events_count'],100)
        self.assertEqual(result['deferred_count'],1)
        conn.commit.assert_called_once()

    def test_invalid_input_still_rejected(self):
        for ids in ([],[0],[-1],list(range(1,102))):
            with self.subTest(ids=len(ids)), self.assertRaises(ValueError):
                build_event23_batch_xml(None,3,ids)


if __name__ == '__main__':
    unittest.main()
