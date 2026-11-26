"""Resolve SMS Aero credentials without changing the process environment."""
import logging
import os
from contextlib import closing

import psycopg2


def get_smsaero_credentials():
    """Keep explicit environment overrides; read missing values from CRM each time."""
    names = ('SMSAERO_EMAIL', 'SMSAERO_API_KEY')
    values = {name: os.environ.get(name, '') for name in names}
    missing = [name for name in names if not values[name]]
    encryption_key = os.environ.get('APP_ENCRYPTION_KEY', '')
    if missing and encryption_key:
        try:
            # Own connection: a settings failure must not abort an accounting transaction.
            with closing(psycopg2.connect(os.environ['DATABASE_URL'], connect_timeout=5)) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT key, pgp_sym_decrypt(encrypted_value, %s) "
                        "FROM integration_secrets WHERE key = ANY(%s)",
                        (encryption_key, missing),
                    )
                    values.update({key: value or '' for key, value in cur.fetchall()})
        except Exception:
            # Never include database errors: they can contain decrypted credentials.
            logging.getLogger(__name__).warning('Unable to load SMS Aero settings from CRM')
    return values[names[0]], values[names[1]]
