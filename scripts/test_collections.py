"""Run against disposable schema clone: COLLECTION_TEST_DSN must name crm_collections_test."""

import os
import unittest
import base64
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from backend.collection_rules import (
    overdue,
    bankruptcy_deadline,
    execution_deadline,
    months,
)
from backend.collection_bki import court_event
from backend.collection_documents import render


class Rules(unittest.TestCase):
    def test_partial_payment_does_not_reset_age(self):
        r = overdue(
            [
                {
                    "status": "partial",
                    "payment_date": "2026-11-02",
                    "payment_amount": "1000",
                    "paid_amount": "900",
                }
            ],
            date(2026, 11, 30),
        )
        self.assertEqual(r["overdue_days"], 28)
        self.assertEqual(r["overdue_amount"], "100")

    def test_holiday_shift_and_overrides(self):
        s = [
            {
                "status": "overdue",
                "payment_date": "2026-11-07",
                "payment_amount": 100,
                "paid_amount": 0,
            }
        ]
        self.assertEqual(overdue(s, date(2026, 11, 9))["overdue_days"], 0)
        self.assertEqual(
            overdue(s, date(2026, 11, 9), {"2026-11-07": True})["overdue_days"], 2
        )

    def test_bankruptcy_requires_both_publications(self):
        self.assertIsNone(
            bankruptcy_deadline(
                {"decision_date": "2026-01-01", "efrsb_date": "2026-01-02"}
            )["date"]
        )
        self.assertEqual(
            bankruptcy_deadline(
                {"efrsb_date": "2026-02-01", "publication_date": "2026-02-05"}
            )["start"],
            "2026-02-05",
        )

    def test_withdrawal_does_not_reset_three_years(self):
        self.assertIsNone(
            execution_deadline({"return_ground": "withdrawn", "sent_on": "2026-01-01"})[
                "latest"
            ]
        )

    def test_return_dates_are_distinct(self):
        r = execution_deadline(
            {
                "return_ground": "46.1.4",
                "document_type": "writ",
                "ended_on": "2026-01-15",
                "sent_on": "2026-01-20",
            }
        )
        self.assertEqual(r["earliest"], "2026-07-15")
        self.assertTrue(r["latest"].startswith("2029-01"))

    def test_month_end(self):
        self.assertEqual(months("2026-12-31", 2), date(2027, 2, 28))

    def test_pdf_and_docx(self):
        for fmt, magic in [("pdf", b"%PDF"), ("docx", b"PK")]:
            self.assertTrue(
                render(["Тестовый документ < & >"], fmt)[0].startswith(magic)
            )

    def test_court_xsd(self):
        from backend.nbki_xml_builder import document_xml
        from backend.nbki_event23_xml import _validate_xsd

        src = {
            "inn": "4307012081",
            "ogrn": "1084307001041",
            "name": "ТЕСТ",
            "source_id": "QY01GG000001",
            "source_code": "3",
            "registration_date": "2008-11-20",
            "registration_number": "1084307001041",
        }
        subject = {
            "last_name": "ИВАНОВ",
            "first_name": "ИВАН",
            "birth_date": "1990-01-01",
            "passport_series": "1234",
            "passport_number": "123456",
            "passport_issue_date": "2020-01-01",
            "passport_issued_by": "МВД РОССИИ",
        }
        p = {
            "uid": "12345678-1234-1234-a234-123456789012-1",
            "contract_no": "TEST-1",
            "open_date": "2026-01-01",
            "occurred_at": "2026-11-01T12:00:00+03:00",
            "court": {
                "dispute_exists": True,
                "has_act": True,
                "act_date": "2026-10-20",
                "act_number": "1-2",
                "resolution_code": "4",
                "act_effective": True,
                "awarded_amount": "1000",
                "lawsuit_code": "1",
                "right_limited": False,
            },
        }
        raw, _ = document_xml(
            src,
            [(subject, [court_event(p)])],
            "TEST",
            datetime.fromisoformat("2026-11-01T13:00:00+03:00"),
        )
        self.assertTrue(_validate_xsd(raw)["xsd_valid"])
        p["court"]["has_act"] = False
        raw, _ = document_xml(
            src,
            [(subject, [court_event(p)])],
            "TEST2",
            datetime.fromisoformat("2026-11-01T13:00:00+03:00"),
        )
        self.assertTrue(_validate_xsd(raw)["xsd_valid"])

    def test_court_requires_explicit_flags(self):
        with self.assertRaises(ValueError):
            court_event(
                {
                    "court": {},
                    "occurred_at": "2026-11-01T12:00:00+03:00",
                    "uid": "x",
                    "contract_no": "x",
                    "open_date": "2026-01-01",
                }
            )


@unittest.skipUnless(
    os.environ.get("COLLECTION_TEST_DSN"), "Disposable PostgreSQL integration tests"
)
class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2

        dsn = os.environ["COLLECTION_TEST_DSN"]
        assert "crm_collections_test" in dsn
        cls.conn = psycopg2.connect(dsn)
        cls.cur = cls.conn.cursor()
        cls.cur.execute("SET search_path=t_p25513958_client_erp_developme,public")
        cls.conn.commit()
        cls.cur.execute(
            "TRUNCATE collection_access,collection_cases,collection_bankruptcies,nbki_crm_events CASCADE"
        )
        cls.conn.commit()

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        from backend.collections_api import handle

        self.handle = handle
        self.admin = {"role": "admin", "user_id": 1}
        self.lawyer = {"role": "lawyer", "user_id": 2}
        self.manager = {"role": "manager", "user_id": 3}

    def call(self, action, staff=None, method="POST", **body):
        return self.handle(
            method,
            {"action": action, **body},
            {"action": action, **body},
            staff or self.admin,
            self.cur,
            self.conn,
        )

    def test_full_workflow_and_authorization(self):
        for staff in (self.admin, self.manager, self.lawyer):
            workspace = self.call("list", staff, method="GET", loan_id=2)
            self.assertEqual(len(workspace["cases"]), 2)
            self.assertTrue(workspace["can_edit"])
            self.assertIn(3, [u["id"] for u in workspace["users"]])
        for method in ("GET", "POST"):
            with self.assertRaises(PermissionError):
                self.call("list", {"role": "client", "user_id": 3}, method=method)
        c = self.call("create", self.manager, loan_id=1)
        cid = c["id"]
        self.assertEqual(self.call("create", self.lawyer, loan_id=1)["id"], cid)
        self.call("create", self.lawyer, loan_id=2)
        self.call(
            "record",
            self.manager,
            case_id=cid,
            kind="promise",
            title="Обещание",
            status="open",
            occurred_on="2026-11-01",
            data={"promised_on": "2026-11-30", "promised_amount": "6000"},
        )
        d = self.call("detail", self.lawyer, method="GET", case_id=cid)
        r = d["records"][0]
        with self.assertRaises(ValueError):
            self.call(
                "record",
                self.lawyer,
                case_id=cid,
                id=r["id"],
                version=r["version"],
                kind="promise",
                title="Обещание",
                status="fulfilled",
                occurred_on="2026-11-01",
                data={
                    "promised_on": "2026-11-30",
                    "promised_amount": "6000",
                    "payment_ids": [1],
                },
            )
        self.conn.rollback()
        self.call(
            "bankruptcy",
            self.lawyer,
            case_id=cid,
            data={
                "procedure": "realization",
                "case_number": "A1/2026",
                "court_name": "Тестовый суд",
                "decision_date": "2026-10-01",
                "efrsb_date": "2026-10-02",
                "publication_date": "2026-10-05",
                "basis": "Решение суда",
            },
        )
        self.call(
            "generate",
            self.lawyer,
            case_id=cid,
            template="bankruptcy_claim",
            format="docx",
            representative="Тест",
            authority="Доверенность 1",
            calculation_date="2026-11-01",
            calculation_basis="Проверенный расчет",
            calculation_confirmed=True,
            principal="95000",
            interest="1000",
            penalty="0",
            costs="0",
        )
        d = self.call("detail", self.lawyer, method="GET", case_id=cid)
        self.assertEqual(d["loan"]["balance"], 95000)
        self.assertEqual(d["loan"]["status"], "overdue")
        self.assertTrue(d["documents"])
        doc = d["documents"][0]
        file = self.call(
            "download", self.lawyer, method="GET", case_id=cid, document_id=doc["id"]
        )
        self.assertTrue(base64.b64decode(file["content_base64"]).startswith(b"PK"))
        self.call(
            "record",
            self.manager,
            case_id=cid,
            kind="execution",
            title="Возврат",
            status="returned",
            occurred_on="2026-11-01",
            data={
                "document_type": "writ",
                "document_number": "1",
                "issued_on": "2026-01-01",
                "basis": "Постановление",
                "ended_on": "2026-11-01",
                "sent_on": "2026-11-03",
                "return_ground": "46.1.4",
                "document_id": doc["id"],
            },
        )
        d = self.call("detail", method="GET", case_id=cid)
        self.assertTrue(any(t["rule_key"] == "repeat" for t in d["tasks"]))
        before = d["version"]
        self.call(
            "update",
            self.manager,
            case_id=cid,
            version=before,
            stage="execution",
            priority="high",
            owner_id=3,
            next_action="Запрос приставу",
            next_date="2026-12-01",
        )
        with self.assertRaises(ValueError):
            self.call(
                "update",
                case_id=cid,
                version=before,
                stage="closed",
                close_basis="Тест",
            )
        self.conn.rollback()
        self.assertEqual(len(self.call("list", method="GET", loan_id=2)["cases"]), 2)
        self.assertEqual(
            len(self.call("list", self.lawyer, method="GET", loan_id=2)["cases"]), 2
        )
        self.cur.execute(
            "INSERT INTO loan_bki_fields(loan_id,org_id,loan_uid) VALUES(1,2,'12345678-1234-1234-a234-123456789012-1') ON CONFLICT(loan_id) DO UPDATE SET loan_uid=EXCLUDED.loan_uid"
        )
        self.conn.commit()
        court = {
            "court_name": "Тестовый суд",
            "case_number": "1/2026",
            "basis": "Определение",
            "document_id": doc["id"],
            "dispute_exists": True,
            "has_act": False,
            "lawsuit_code": "1",
            "right_limited": False,
        }
        self.call(
            "record",
            self.manager,
            case_id=cid,
            kind="court",
            title="Суд",
            status="accepted",
            occurred_on="2026-11-01",
            data=court,
        )
        d = self.call("detail", method="GET", case_id=cid)
        r = next(r for r in d["records"] if r["kind"] == "court")
        self.call(
            "court_bki",
            self.lawyer,
            case_id=cid,
            record_id=r["id"],
            occurred_at="2026-11-01T12:00:00+03:00",
            known_on="2026-11-01",
            confirmed=True,
        )
        self.call(
            "court_bki",
            self.lawyer,
            case_id=cid,
            record_id=r["id"],
            occurred_at="2026-11-01T12:00:00+03:00",
            known_on="2026-11-01",
            confirmed=True,
        )
        d = self.call("detail", method="GET", case_id=cid)
        self.assertEqual(len(d["bki"]), 1)
        from backend.nbki_event23_xml import build_event23_xml, build_event23_batch_xml

        eid = d["bki"][0]["event_id"]
        for bureau in ("nbki", "okb"):
            exported = build_event23_xml(self.cur, 2, eid, bureau=bureau)
            self.assertTrue(exported["xsd_valid"])
        changed = dict(court, additional_info="Дополнение")
        self.call(
            "record",
            case_id=cid,
            id=r["id"],
            version=r["version"],
            kind="court",
            title="Суд",
            status="accepted",
            occurred_on="2026-11-01",
            data=changed,
        )
        with self.assertRaises(ValueError):
            self.call(
                "court_bki",
                case_id=cid,
                record_id=r["id"],
                occurred_at="2026-11-01T12:00:00+03:00",
                known_on="2026-11-01",
                confirmed=True,
            )
        self.conn.rollback()
        self.call(
            "court_bki",
            case_id=cid,
            record_id=r["id"],
            occurred_at="2026-11-01T12:00:00+03:00",
            known_on="2026-11-01",
            confirmed=True,
            correct_unsent=True,
        )
        self.assertEqual(len(self.call("detail", method="GET", case_id=cid)["bki"]), 1)
        from backend.collection_monitor import run

        run(self.cur)
        self.conn.commit()
        self.cur.execute("SELECT count(*) FROM collection_tasks")
        count = self.cur.fetchone()[0]
        run(self.cur)
        self.conn.commit()
        self.cur.execute("SELECT count(*) FROM collection_tasks")
        self.assertEqual(self.cur.fetchone()[0], count)


if __name__ == "__main__":
    unittest.main()
