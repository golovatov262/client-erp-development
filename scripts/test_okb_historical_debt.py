import gzip,hashlib,unittest
from datetime import datetime,timezone
from unittest.mock import Mock,patch
from backend.nbki_debt_changes import require_debt_change,previously_reported_crm_state

class HistoricalDebtTests(unittest.TestCase):
    def setup_case(self):
        at=datetime(2026,11,11,12,tzinfo=timezone.utc)
        xml=b'<Document><Events><FL_Event_2_3 orderNum="1"><FL_17_DealUid><uid>UID</uid></FL_17_DealUid><FL_18_Deal><role>1</role></FL_18_Deal><FL_25_26_27_28_Group><exist_0/><FL_25_Debt><currency>RUB</currency></FL_25_Debt><FL_27_DebtOverdue><missFact_0/></FL_27_DebtOverdue></FL_25_26_27_28_Group></FL_Event_2_3></Events></Document>'
        preview=dict(status='candidate_from_crm_components',term_principal='0',term_interest_candidate='0',term_other_candidate='0',overdue_principal='0',overdue_interest='0',overdue_other='0')
        p=dict(event_name='FL_Event_2_3',facts=dict(uid='UID',event_occurred_at=at.isoformat()),snapshot=dict(occurred_at=at.isoformat()),debt_evidence=dict(as_of='2026-11-11',preview=preview,debt=dict(rows=[])))
        cur=Mock();cur.fetchall.return_value=[(gzip.compress(xml),hashlib.sha256(xml).hexdigest(),1,at)]
        return cur,p

    def test_okb_uses_exact_reported_crm_state_not_later_nbki_state(self):
        cur,p=self.setup_case()
        with patch('backend.nbki_debt_changes.review_debt_change',side_effect=AssertionError('Must not compare to later NBKI state')):
            self.assertEqual(require_debt_change(cur,2,p,437,bureau='okb')['decision'],'previously_reported')
        self.assertEqual(cur.execute.call_args.args[1],(2,437))

    def test_changed_financial_state_cannot_reuse_confirmation(self):
        cur,p=self.setup_case();p['debt_evidence']['preview']['term_principal']='1'
        self.assertIsNone(previously_reported_crm_state(cur,2,p,437))

    def test_missing_confirmation_cannot_reuse_confirmation(self):
        cur,p=self.setup_case();cur.fetchall.return_value=[]
        self.assertIsNone(previously_reported_crm_state(cur,2,p,437))

    def test_corrupt_xml_and_wrong_uid_rejected(self):
        cur,p=self.setup_case();row=cur.fetchall.return_value[0]
        cur.fetchall.return_value=[(row[0],'invalid',row[2],row[3])]
        with self.assertRaisesRegex(ValueError,'Контрольная сумма'):previously_reported_crm_state(cur,2,p,437)
        cur,p=self.setup_case();p['facts']['uid']='WRONG'
        with self.assertRaisesRegex(ValueError,'не соответствует'):previously_reported_crm_state(cur,2,p,437)

    def test_nbki_still_applies_its_own_gate(self):
        cur,p=self.setup_case()
        with patch('backend.nbki_debt_changes.previously_reported_crm_state',side_effect=AssertionError()),patch('backend.nbki_debt_changes.review_debt_change',return_value=dict(decision='stale',reason='Уже принят срез')):
            with self.assertRaisesRegex(ValueError,'Уже принят'):require_debt_change(cur,2,p,437)

if __name__=='__main__':unittest.main()
