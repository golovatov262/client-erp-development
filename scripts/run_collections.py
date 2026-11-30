"""Run as the application service user with DATABASE_URL from EnvironmentFile."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg2
from backend.collection_monitor import run

with psycopg2.connect(os.environ["DATABASE_URL"]) as conn:
    with conn.cursor() as cur:
        print(json.dumps(run(cur)))
