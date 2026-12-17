import gzip
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock,patch
from backend.nbki_delivery import sync_file_delivery


class ReceiptLinkageTests(unittest.TestCase):
    def replay(self,package,ambiguous=True):
        cur=Mock()
        raw=b'<Document><Data><Subject_FL><Events><FL_Event_2_3 orderNum="1"/><FL_Event_2_3 orderNum="2"/></Events></Subject_FL></Data></Document>'
        stamp=datetime(2026,11,28,5,30,37,tzinfo=timezone.utc)
        cur.fetchone.side_effect=[(2,'accepted',2,2,0,None),(gzip.compress(raw),),package]
        cur.fetchall.side_effect=[[(1,'UID','FL_Event_2_3',stamp,'CONTRACT'),(2,'UID','FL_Event_2_3',stamp,'CONTRACT')],[],[(10,)],[(11,)],[(10,)],[(11,)]]
        with patch('backend.nbki_delivery.match_same_time_events',return_value=[10,11] if ambiguous else []), \
             patch('backend.nbki_delivery.delivery_state',return_value={'status':'accepted'}):
            sync_file_delivery(cur,50)
        links=[call.args[1][0] for call in cur.execute.call_args_list if 'UPDATE nbki_file_events SET' in call.args[0]]
        return cur,links

    def test_identical_nodes_use_original_package_sequence_once_each(self):
        cur,links=self.replay(([11,10],))
        self.assertEqual(links,[11,10])
        package_query=next(c for c in cur.execute.call_args_list if 'SELECT p.event_ids' in c.args[0])
        self.assertIn('p.xml_sha256=%s AND p.xml_payload=%s',package_query.args[0])
        self.assertEqual(len(package_query.args[1][1]),64)

    def test_no_original_package_leaves_ambiguity_unlinked(self):
        _,links=self.replay(None)
        self.assertEqual(links,[None,None])

    def test_different_package_membership_does_not_guess(self):
        _,links=self.replay(([20,21],))
        self.assertEqual(links,[None,None])

    def test_package_order_does_not_override_payload_mismatch(self):
        _,links=self.replay(([11,10],),ambiguous=False)
        self.assertEqual(links,[None,None])

    def test_candidates_preserve_identity_and_xml_precision(self):
        cur,_=self.replay(([11,10],))
        queries=[c for c in cur.execute.call_args_list if 'date_trunc' in c.args[0]]
        self.assertEqual(len(queries),4)
        for call in queries:
            sql,params=call.args
            self.assertEqual(params[0],2)
            self.assertIn('UID',params)
            self.assertIn('event_occurred_at=%s OR date_trunc',sql)
        self.assertIn("COALESCE(subject_uid,event_payload->'facts'->>'uid')",queries[1].args[0])


if __name__=='__main__':unittest.main()
