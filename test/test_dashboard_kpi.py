"""Dashboard cards: the big number, the little chart under it and "compared to before" must all
count the same days.

The big number started at midnight and the chart at the current time of day, so a payment made
early on the first day was in one and not in the other.

Clean made-up data on a throwaway database, with payments on the edges of every period. Expected
totals come from a plain sum over that list, not from the code under test. The financial views are
built by the upgrade script's own tasks, so this is what customers have.

Run:  python -m unittest test.test_dashboard_kpi -v
"""
import atexit
import contextlib
import io
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)
sys.path.insert(0, os.path.join(APP_DIR, "migrations"))

import config                                                     # noqa: E402

_tmp_dir = tempfile.mkdtemp(prefix="minipass_test_")
atexit.register(shutil.rmtree, _tmp_dir, ignore_errors=True)
_tmp_db = os.path.join(_tmp_dir, "test.db")
config.Config.SQLALCHEMY_DATABASE_URI = f"sqlite:///{_tmp_db}"

from app import app, db                                           # noqa: E402
from models import Activity, Admin, EmailLog, Income, Passport, Redemption, User  # noqa: E402
import upgrade_production_database as upgrade                     # noqa: E402
import utils                                                      # noqa: E402

DAYS = {"7d": 7, "30d": 30, "90d": 90}
# How many days ago, on both sides of every edge.
AGES = [0, 1, 6, 7, 13, 14, 29, 30, 59, 60, 89, 90, 91, 179, 180, 400]


class DashboardKpiTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        if os.path.realpath(db.engine.url.database) != os.path.realpath(_tmp_db):
            raise RuntimeError("Refusing to run against a real database")
        db.drop_all()
        db.create_all()
        cls.today = datetime.now(timezone.utc).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        one, two = Activity(name="Une", status="active"), Activity(name="Deux", status="active")
        user = User(name="Essai", email="essai@example.invalid")
        db.session.add_all([one, two, user, Admin(email="admin@example.invalid", password_hash="x")])
        db.session.flush()
        cls.one, cls.two = one.id, two.id

        cls.money = []          # (days ago, amount, activity)
        cls.created = []        # days ago, one per passport
        for i, age in enumerate(AGES):
            first_minute = cls.today - timedelta(days=age)
            last_second = first_minute + timedelta(hours=23, minutes=59, seconds=59)
            for n, (activity_id, amount) in enumerate(((one.id, 10 + i), (two.id, 100 + i))):
                p = Passport(pass_code=f"T-{i}-{n}", user_id=user.id, activity_id=activity_id, sold_amt=amount,
                             uses_remaining=1, paid=True, paid_date=first_minute, created_dt=first_minute,
                             marked_paid_by="admin", payment_method="interac")
                db.session.add(p)
                db.session.flush()
                db.session.add(Redemption(passport_id=p.id, date_used=first_minute, redeemed_by="admin"))
                cls.money.append((age, amount, activity_id))
                cls.created.append(age)
            db.session.add(Income(activity_id=one.id, date=last_second, category="Autre", amount=1000 + i,
                                  payment_status="received"))
            cls.money.append((age, 1000 + i, one.id))
            # Not money yet: must never be counted.
            db.session.add(Income(activity_id=one.id, date=first_minute, category="Autre", amount=50000,
                                  payment_status="pending"))
            db.session.add(EmailLog(to_email="essai@example.invalid", subject="x", template_name="newPass",
                                    result="SENT", timestamp=first_minute, context_json="{}"))
        db.session.commit()

        conn = sqlite3.connect(_tmp_db)
        with contextlib.redirect_stdout(io.StringIO()):
            for name in sorted(n for n in dir(upgrade) if n.startswith(("task55", "task56", "task63"))):
                getattr(upgrade, name)(conn.cursor())
        conn.commit()
        conn.close()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.ctx.pop()

    def total(self, first, last, activity_id=None):
        return sum(amount for age, amount, owner in self.money
                   if first <= age <= last and activity_id in (None, owner))

    def test_big_number_and_chart_are_the_known_total(self):
        for period, days in DAYS.items():
            for activity_id in (None, self.one, self.two):
                with self.subTest(period=period, activity=activity_id):
                    revenue = utils.get_kpi_data(activity_id, period)["revenue"]
                    known = self.total(0, days - 1, activity_id)
                    self.assertEqual((known, known), (revenue["current"], sum(revenue["trend_data"])))

    def test_before_is_the_same_number_of_days_and_none_counted_twice(self):
        for period, days in DAYS.items():
            with self.subTest(period=period):
                kpi = utils.get_kpi_data(None, period)
                self.assertEqual(self.total(days, 2 * days - 1), kpi["revenue"]["previous"])
                known = sum(days <= age < 2 * days for age in self.created)
                self.assertEqual(known, kpi["passports_created"]["previous"])

    def test_fiscal_year_and_all_time(self):
        start = utils.get_fiscal_year_range()[0].replace(tzinfo=None)
        for period, oldest in (("fy", (self.today - start).days), ("all", 100000)):
            with self.subTest(period=period):
                revenue = utils.get_kpi_data(None, period)["revenue"]
                known = self.total(0, oldest)
                self.assertEqual((known, known), (revenue["current"], sum(revenue["trend_data"])))

    def test_the_other_cards_match_their_chart_too(self):
        for period, days in DAYS.items():
            kpi = utils.get_kpi_data(None, period)
            known = sum(age < days for age in self.created)
            for card, expected in (("passports_created", known), ("passports_redeemed", known),
                                   ("emails_sent", sum(age < days for age in AGES))):
                with self.subTest(period=period, card=card):
                    self.assertEqual((expected, expected), (kpi[card]["current"], sum(kpi[card]["trend_data"])))

    def test_one_bar_per_day(self):
        self.assertEqual(7, len(utils.get_kpi_data(None, "7d")["revenue"]["trend_data"]))
        self.assertEqual(30, len(utils.get_kpi_data(None, "30d")["revenue"]["trend_data"]))


if __name__ == "__main__":
    unittest.main()
