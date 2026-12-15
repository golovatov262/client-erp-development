import unittest
from unittest.mock import Mock, patch
from backend.nbki_exchange import exchange_history


class HistoryTests(unittest.TestCase):
    def test_merge_partial_package_and_keep_archive_without_invented_receipts(self):
        cur = Mock()
        cur.fetchall.side_effect = [
            [(79, 'REG', '2026-11-18', 49, 46, 3, 'partial', True, None, '2026-11-01', '2026-11-14', None),
             (1, 'ARCHIVE', '2026-10-01', 2, 2, 0, 'accepted', False, 'operator', '2026-09-15', '2026-09-30', '2026-09-30')],
            [(79, b'first'), (79, b'second')],
            [(79, 2, '2', 'should be 5', 'uid', 15, 'FL_55', 'C55.11', '2')],
        ]
        package = dict(id=9, reg_number='REG', status='completed', created_at='2026-11-18', event_ids=[1])
        with patch('backend.nbki_import.source_profile', return_value={'source_id': 'SOURCE'}), \
             patch('backend.nbki_import.parse_receipt_zip', side_effect=[
                 {'kind': 1, 'status': 'received'}, {'kind': 2, 'status': 'partial'}]):
            history = exchange_history(cur, 3, [package])
        self.assertEqual(len(history), 2)
        self.assertIs(history[0], package)
        self.assertEqual(package['accepted'], 46)
        self.assertEqual(package['rejected'], 3)
        self.assertEqual(package['period_from'], '2026-11-01')
        self.assertEqual(package['period_to'], '2026-11-14')
        self.assertEqual(history[1]['confirmed_period_end'], '2026-09-30')
        self.assertEqual([r['kind'] for r in package['receipts']], [1, 2])
        self.assertEqual(package['errors'][0]['order_num'], 15)
        self.assertIsNone(history[1]['id'])
        self.assertEqual(history[1]['receipts'], [])
        self.assertEqual(history[1]['acceptance_basis'], 'operator')
        for call in cur.execute.call_args_list:
            self.assertEqual(call.args[1], (3,))

    def test_pending_attempt_does_not_gain_acceptance_or_receipts(self):
        cur = Mock()
        cur.fetchall.side_effect = [[], [], []]
        package = dict(id=10, reg_number='NEW', status='sent', created_at='2026-11-25')
        with patch('backend.nbki_import.source_profile', return_value={'source_id': 'SOURCE'}):
            history = exchange_history(cur, 3, [package])
        self.assertEqual(history, [package])
        self.assertNotIn('accepted', package)
        self.assertNotIn('receipts', package)


if __name__ == '__main__':
    unittest.main()
