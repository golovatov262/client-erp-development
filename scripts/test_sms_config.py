"""SMS configuration regression tests; no live messages or database writes."""
import ast
import base64
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
import urllib.request
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
import sms_config


class SmsConfigTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            'DATABASE_URL': 'test-db', 'APP_ENCRYPTION_KEY': 'test-key',
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db = patch.object(sms_config.psycopg2, 'connect')
        self.connect = self.db.start()
        self.addCleanup(self.db.stop)
        self.conn = self.connect.return_value
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.cur.fetchall.return_value = [('SMSAERO_EMAIL', 'saved-email'), ('SMSAERO_API_KEY', 'saved-key')]

    def test_database_credentials_and_closed_connection(self):
        self.assertEqual(sms_config.get_smsaero_credentials(), ('saved-email', 'saved-key'))
        self.assertEqual(self.cur.execute.call_args.args[1], ('test-key', ['SMSAERO_EMAIL', 'SMSAERO_API_KEY']))
        self.conn.close.assert_called_once()
        self.conn.commit.assert_not_called()
        self.assertNotIn('SMSAERO_API_KEY', os.environ)

    def test_environment_override_skips_database(self):
        os.environ.update(SMSAERO_EMAIL='env-email', SMSAERO_API_KEY='env-key')
        self.assertEqual(sms_config.get_smsaero_credentials(), ('env-email', 'env-key'))
        self.connect.assert_not_called()

    def test_partial_environment_reads_only_missing_value(self):
        os.environ['SMSAERO_EMAIL'] = 'env-email'
        self.cur.fetchall.return_value = [('SMSAERO_API_KEY', 'saved-key')]
        self.assertEqual(sms_config.get_smsaero_credentials(), ('env-email', 'saved-key'))
        self.assertEqual(self.cur.execute.call_args.args[1][1], ['SMSAERO_API_KEY'])

    def test_missing_encryption_key(self):
        del os.environ['APP_ENCRYPTION_KEY']
        self.assertEqual(sms_config.get_smsaero_credentials(), ('', ''))
        self.connect.assert_not_called()

    def test_missing_database_settings(self):
        self.cur.fetchall.return_value = []
        self.assertEqual(sms_config.get_smsaero_credentials(), ('', ''))

    def test_decryption_error_closes_connection_without_leaking_secret(self):
        self.cur.execute.side_effect = RuntimeError('sensitive-value')
        with self.assertLogs('sms_config', level='WARNING') as logs:
            self.assertEqual(sms_config.get_smsaero_credentials(), ('', ''))
        self.assertNotIn('sensitive-value', str(logs.output))
        self.conn.close.assert_called_once()

    def test_changes_are_visible_without_restart(self):
        self.assertEqual(sms_config.get_smsaero_credentials()[1], 'saved-key')
        self.cur.fetchall.return_value = [('SMSAERO_EMAIL', 'saved-email'), ('SMSAERO_API_KEY', 'new-key')]
        self.assertEqual(sms_config.get_smsaero_credentials()[1], 'new-key')

    def test_api_and_cron_send_using_saved_credentials(self):
        for source in ['api', 'cron-notify']:
            with self.subTest(source=source):
                # Execute production sending functions with only external HTTP mocked.
                tree = ast.parse((ROOT / 'backend' / source / 'index.py').read_text())
                funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('send_smsaero', 'get_smsaero_balance')]
                namespace = dict(os=os, base64=base64, json=json, urllib=urllib,
                                 get_smsaero_credentials=sms_config.get_smsaero_credentials)
                exec(compile(ast.Module(body=funcs, type_ignores=[]), source, 'exec'), namespace)
                with patch('urllib.request.urlopen') as http:
                    http.return_value.__enter__.return_value.read.return_value = b'{"success":true,"data":{"balance":278.3}}'
                    self.assertEqual(namespace['send_smsaero']('79990000000', 'test'), (True, None))
                    request = http.call_args.args[0]
                    self.assertEqual(request.get_header('Authorization'), 'Basic ' + base64.b64encode(b'saved-email:saved-key').decode())
                    if 'get_smsaero_balance' in namespace:
                        self.assertEqual(namespace['get_smsaero_balance'](), 278.3)


if __name__ == '__main__':
    unittest.main()
