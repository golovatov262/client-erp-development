import unittest
import hashlib
import json
from datetime import date
from decimal import Decimal

from backend.nbki_smp import (preview_smp, preview_smp_from_posting_snapshot,
                               remaining_months)


class Cursor:
    def __init__(self, rows, end_date=date(2027, 1, 31)):
        self.rows = rows
        self.end_date = end_date

    def execute(self, query, params):
        self.query = query

    def fetchone(self):
        return self.end_date, 'active'

    def fetchall(self):
        return self.rows


class SmpTest(unittest.TestCase):
    def payoff_snapshot(self):
        evidence = {'loan_id': 1, 'payment_id': 2, 'payment_date': '2026-11-27',
                    'after': {'loan': {'end_date': '2026-11-27', 'status': 'closed', 'balance': '0'},
                              'schedule': [{'id': 1, 'payment_date': '2026-11-30',
                                            'status': 'paid', 'payment_amount': '110',
                                            'principal_amount': '100', 'interest_amount': '10',
                                            'paid_amount': '110', 'covered_total_v2': '110',
                                            'covered_principal_v2': '100', 'covered_interest_v2': '10'}]}}
        debt = {'term_principal': '0', 'overdue_principal': '0', 'overdue_interest': '0',
                'penalty_candidate': {'remaining': '31.47'}}
        return evidence, debt

    def payoff_result(self, evidence, debt):
        sha = hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False,
                                       separators=(',', ':')).encode()).hexdigest()
        return preview_smp_from_posting_snapshot(evidence, sha, 1, 2, date(2026, 11, 27), debt)

    def test_early_payoff_keeps_original_paid_due_date_and_residual_penalty(self):
        evidence, debt = self.payoff_snapshot()
        result = self.payoff_result(evidence, debt)
        self.assertEqual(result['status'], 'candidate_from_posting_snapshot_schedule')
        self.assertEqual(result['value_without_penalty_uncapped'], 0)
        self.assertEqual(result['value_with_penalty_uncapped'], 32)
        self.assertEqual(result['remaining_schedule_payments'], '0.00')

    def test_closed_flag_does_not_hide_outstanding_schedule_or_debt(self):
        for change in ('balance', 'unpaid_row', 'overdue', 'missing_balance', 'active'):
            with self.subTest(change=change):
                evidence, debt = self.payoff_snapshot()
                if change == 'balance': evidence['after']['loan']['balance'] = '1'
                if change == 'missing_balance': del evidence['after']['loan']['balance']
                if change == 'active': evidence['after']['loan']['status'] = 'active'
                if change == 'overdue': debt['overdue_interest'] = '1'
                if change == 'unpaid_row':
                    r = evidence['after']['schedule'][0]
                    r.update(paid_amount='109', covered_total_v2='109', covered_principal_v2='99')
                self.assertEqual(self.payoff_result(evidence, debt)['status'], 'review')

    def test_months_follow_cbr_calendar_formula(self):
        self.assertEqual(remaining_months(date(2026, 10, 26), date(2030, 5, 31)), 44)
        self.assertEqual(remaining_months(date(2026, 10, 31), date(2026, 11, 30)), 1)
        self.assertEqual(remaining_months(date(2026, 10, 31), date(2026, 10, 31)), 1)

    def test_final_day_uses_one_period_without_classifying_as_overdue(self):
        rows=[(1,date(2026,10,13),Decimal('110'),Decimal('100'),Decimal('10'),
               Decimal('0'),Decimal('0'),Decimal('0'),Decimal('0'))]
        debt={'status':'calculated_from_current_crm','term_principal':'100',
              'overdue_principal':'0','overdue_interest':'0','penalty_candidate':{'remaining':'0'}}
        result=preview_smp(Cursor(rows,end_date=date(2026,10,13)),1,date(2026,10,13),debt)
        self.assertEqual(result['status'],'candidate_from_crm_schedule')
        self.assertEqual(result['months_uncapped'],1)
        self.assertEqual(result['value_with_penalty_uncapped'],110)
        self.assertEqual(remaining_months(date(2026,10,14),date(2026,10,13)),0)

    def test_schedule_candidate_separates_penalty_scenarios(self):
        rows = [(1, date(2026, 11, 30), Decimal('550'), Decimal('500'),
                 Decimal('50'), Decimal('0'), Decimal('0'), Decimal('0'), Decimal('0')),
                (2, date(2027, 1, 31), Decimal('440'), Decimal('400'),
                 Decimal('40'), Decimal('0'), Decimal('0'), Decimal('0'), Decimal('0'))]
        debt = {'status': 'calculated_from_current_crm', 'term_principal': '900',
                'overdue_principal': '0', 'overdue_interest': '0',
                'penalty_candidate': {'remaining': '10.00'}}
        result = preview_smp(Cursor(rows), 1, date(2026, 10, 26), debt)
        self.assertEqual(result['status'], 'candidate_from_crm_schedule')
        self.assertEqual(result['months_uncapped'], 4)
        self.assertEqual(result['value_without_penalty_uncapped'], 248)
        self.assertEqual(result['value_with_penalty_uncapped'], 250)
        self.assertTrue(result['principal_reconciled'])

    def test_principal_mismatch_is_diagnostic_not_xml_blocker(self):
        rows = [(2, date(2027, 1, 31), Decimal('440'), Decimal('400'),
                 Decimal('40'), Decimal('0'), Decimal('0'), Decimal('0'), Decimal('0'))]
        debt = {'status': 'calculated_from_current_crm', 'term_principal': '900',
                'overdue_principal': '0', 'overdue_interest': '0',
                'penalty_candidate': None}
        result = preview_smp(Cursor(rows), 1, date(2026, 10, 26), debt)
        self.assertEqual(result['status'], 'candidate_from_crm_schedule')
        self.assertFalse(result['principal_reconciled'])
        self.assertEqual(result['remaining_schedule_principal'], '400.00')
        self.assertEqual(result['expected_term_principal'], '900.00')
        self.assertEqual(result['principal_difference'], '-500.00')
        self.assertEqual(result['value_without_penalty_uncapped'], 110)
        self.assertTrue(result['warnings'])

    def test_snapshot_principal_mismatch_still_calculates_monthly_payment(self):
        evidence = {'loan_id': 1, 'payment_id': 2, 'payment_date': '2026-10-26',
                    'after': {'loan': {'end_date': '2027-01-31'},
                              'schedule': [{'id': 10, 'payment_date': '2027-01-31',
                                  'payment_amount': '440', 'principal_amount': '400',
                                  'interest_amount': '40', 'paid_amount': '0',
                                  'covered_interest_v2': '0', 'covered_principal_v2': '0',
                                  'covered_total_v2': '0', 'status': 'pending'}]}}
        digest = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode()).hexdigest()
        debt = {'status': 'calculated_from_posting_snapshot', 'term_principal': '900',
                'overdue_principal': '0', 'overdue_interest': '0', 'penalty_candidate': None}
        result = preview_smp_from_posting_snapshot(evidence, digest, 1, 2,
            date(2026, 10, 26), debt)
        self.assertEqual(result['status'], 'candidate_from_posting_snapshot_schedule')
        self.assertFalse(result['principal_reconciled'])
        self.assertEqual(result['value_without_penalty_uncapped'], 110)
        self.assertTrue(result['warnings'])

    def test_snapshot_candidate_uses_frozen_schedule(self):
        evidence = {'loan_id': 1, 'payment_id': 2, 'payment_date': '2026-10-26',
                    'after': {'loan': {'end_date': '2027-01-31'},
                              'schedule': [
                                  {'id': 10, 'payment_date': '2026-11-30',
                                   'payment_amount': '550', 'principal_amount': '500',
                                   'interest_amount': '50', 'paid_amount': '0',
                                   'covered_interest_v2': '0', 'covered_principal_v2': '0',
                                   'covered_total_v2': '0', 'status': 'pending'},
                                  {'id': 11, 'payment_date': '2027-01-31',
                                   'payment_amount': '440', 'principal_amount': '400',
                                   'interest_amount': '40', 'paid_amount': '0',
                                   'covered_interest_v2': '0', 'covered_principal_v2': '0',
                                   'covered_total_v2': '0', 'status': 'pending'}]}}
        digest = hashlib.sha256(json.dumps(
            evidence, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode()).hexdigest()
        debt = {'status': 'calculated_from_posting_snapshot',
                'term_principal': '900', 'overdue_principal': '0',
                'overdue_interest': '0',
                'penalty_candidate': {'remaining': '10.00'}}
        result = preview_smp_from_posting_snapshot(
            evidence, digest, 1, 2, date(2026, 10, 26), debt)
        self.assertEqual(result['status'], 'candidate_from_posting_snapshot_schedule')
        self.assertEqual(result['remaining_schedule_payments'], '990.00')
        self.assertEqual(result['value_without_penalty_uncapped'], 248)
        self.assertEqual(result['value_with_penalty_uncapped'], 250)
        self.assertTrue(result['principal_reconciled'])

    def test_snapshot_candidate_rejects_invalid_digest(self):
        result = preview_smp_from_posting_snapshot(
            {'loan_id': 1}, '0' * 64, 1, 2, date(2026, 10, 26), {})
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('Контрольная сумма', result['issues'][0])


if __name__ == '__main__':
    unittest.main()
