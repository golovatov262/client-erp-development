import unittest
from datetime import date
from unittest.mock import Mock
from backend.bki_period_coverage import coverage, summarize


class CoverageTests(unittest.TestCase):
    def test_gaps_are_visible_but_not_accepted(self):
        result=summarize([(date(2026,9,15),'accepted',2),(date(2026,11,14),'new',1)],date(2026,12,15))
        self.assertEqual([m['start'] for m in result['months']],['2026-12-01','2026-11-01','2026-10-01','2026-09-01'])
        self.assertEqual([m['status'] for m in result['months']],['empty','needs_action','empty','accepted'])
        self.assertEqual(result['months'][1]['end'],'2026-11-30')

    def test_partial_pending_rejected_and_excluded_never_close_month(self):
        for state,expected in [('new','needs_action'),('waiting','waiting'),('rejected','needs_action'),('excluded','excluded')]:
            with self.subTest(state=state):
                r=summarize([(date(2026,11,1),'accepted',99),(date(2026,11,2),state,1)],date(2026,11,15))['months'][0]
                self.assertEqual(r['total'],100)
                self.assertEqual(r['status'],expected)

    def test_undated_and_no_rows_are_not_complete(self):
        self.assertEqual(summarize([]),dict(months=[],undated=0))
        self.assertEqual(summarize([(None,'new',3)]),dict(months=[],undated=3))

    def test_late_event_reopens_previously_accepted_month(self):
        rows=[(date(2026,10,15),'accepted',10)]
        self.assertEqual(summarize(rows,date(2026,10,31))['months'][0]['status'],'accepted')
        rows.append((date(2026,10,16),'new',1))
        self.assertEqual(summarize(rows,date(2026,10,31))['months'][0]['status'],'needs_action')

    def test_separate_bureau_queries_and_organization_scope(self):
        for bureau,own,other in [('nbki','nbki_source_files','okb_packages'),('okb','okb_packages','nbki_source_files')]:
            cur=Mock();cur.fetchall.return_value=[]
            self.assertEqual(coverage(cur,3,bureau)['months'],[])
            sql,params=cur.execute.call_args.args
            self.assertEqual(params,(3,))
            self.assertIn(own,sql);self.assertNotIn(other,sql)
            self.assertIn('e.org_id=%s',sql)
            self.assertIn('LIMIT 1',sql)
            self.assertIn('delivery_unknown',sql)
        with self.assertRaises(ValueError):coverage(Mock(),3,'unknown')


if __name__=='__main__':unittest.main()
