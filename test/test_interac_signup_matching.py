"""Interac robot: which pending pay-first signup an e-transfer pays for.

From a real case (names made up): someone signed up a friend with their own email ($60),
then paid $60 from that same email a few minutes later. Names don't match, so the robot gave
up and an admin had to link it by hand. Payer email now settles it, the same rule cart orders
already had.

Runs on a throwaway database and never sends anything: config.Config is pointed at a temp file
BEFORE app.py is imported, and setUpModule refuses to run if that did not take. The mailbox is
faked; no IMAP connection, no email, no push notification.

Run:  python -m unittest test.test_interac_signup_matching -v
"""
import atexit
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                                     # noqa: E402

_tmp_dir = tempfile.mkdtemp(prefix="minipass_test_")
atexit.register(shutil.rmtree, _tmp_dir, ignore_errors=True)
_tmp_db = os.path.join(_tmp_dir, "test.db")
config.Config.SQLALCHEMY_DATABASE_URI = f"sqlite:///{_tmp_db}"

from app import app, db                                           # noqa: E402
from models import Activity, EbankPayment, Passport, PassportType, Signup, User  # noqa: E402
from utils import find_signup_for_payment, _match_gmail_payments_to_passes_impl  # noqa: E402

PAYER = "paul.tremblay@example.com"


def setUpModule():
    app.config["TESTING"] = True
    with app.app_context():
        if os.path.realpath(db.engine.url.database) != os.path.realpath(_tmp_db):
            raise RuntimeError(f"Refusing to run against {db.engine.url.database}")


class FakeMailbox:
    """Stands in for imaplib: every command says OK, nothing leaves the machine."""
    def login(self, *a): return ("OK", [b""])
    def select(self, *a): return ("OK", [b""])
    def uid(self, *a): return ("OK", [b""])
    def list(self, *a): return ("OK", [])
    def create(self, *a): return ("OK", [b""])
    def expunge(self): return ("OK", [b""])
    def logout(self): return ("BYE", [b""])


class SignupMatchingTest(unittest.TestCase):

    def setUp(self):
        self.ctx = app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()
        self.party = Activity(name="Party de Noël", workflow_type="payment_first", status="active")
        db.session.add(self.party)
        db.session.flush()
        self.ticket = PassportType(activity_id=self.party.id, name="Billet", type="permanent",
                                   price_per_user=60.0, sessions_included=1, status="active")
        db.session.add(self.ticket)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def _signup(self, name, email, amount=60.0, code=None):
        user = User(name=name, email=email)
        db.session.add(user)
        db.session.flush()
        signup = Signup(user_id=user.id, activity_id=self.party.id, passport_type_id=self.ticket.id,
                        requested_sessions=1, requested_amount=amount, status="pending",
                        payment_method="interac", signup_code=code)
        db.session.add(signup)
        db.session.commit()
        return signup

    def _candidates(self):
        return Signup.query.filter_by(status="pending").all()

    # --- the picking rules --------------------------------------------------------------

    def test_friend_signed_up_with_payers_email(self):
        """The real case: different name, same email, one $60 signup → match by email."""
        leo = self._signup("Léo Gagnon", PAYER)
        self._signup("Marie Roy", "marie@example.com")
        signup, _, rule = find_signup_for_payment("PAUL TREMBLAY", self._candidates(),
                                                  reply_to_email=" Paul.Tremblay@Example.com", threshold=74)
        self.assertEqual((signup, rule), (leo, "email"))

    def test_different_email_no_match(self):
        """Someone pays for a stranger from their own address: not enough proof, leave it to an admin."""
        self._signup("Léo Gagnon", "seb@example.com")
        signup, _, _ = find_signup_for_payment("PAUL TREMBLAY", self._candidates(),
                                               reply_to_email=PAYER, threshold=74)
        self.assertIsNone(signup)

    def test_two_signups_same_email_is_ambiguous(self):
        """The payer signed up two friends at $60 and paid $60 once: which one? Let an admin pick."""
        self._signup("Léo Gagnon", PAYER)
        self._signup("Marc Gagnon", PAYER)
        signup, _, _ = find_signup_for_payment("PAUL TREMBLAY", self._candidates(),
                                               reply_to_email=PAYER, threshold=74)
        self.assertIsNone(signup)

    def test_no_payer_email_no_match(self):
        self._signup("Léo Gagnon", PAYER)
        signup, _, _ = find_signup_for_payment("PAUL TREMBLAY", self._candidates(), threshold=74)
        self.assertIsNone(signup)

    def test_name_still_wins_over_email(self):
        """Name rule runs first, unchanged: the payer's own signup beats the friend's."""
        own = self._signup("Paul Tremblay", "other@example.com")
        self._signup("Léo Gagnon", PAYER)
        signup, score, rule = find_signup_for_payment("PAUL TREMBLAY", self._candidates(),
                                                      reply_to_email=PAYER, threshold=74)
        self.assertEqual((signup, rule, score), (own, "name", 100))

    def test_tied_names_broken_by_signup_code(self):
        """Existing rule kept: two Paul Tremblays, the MP-INS code in the message picks one."""
        self._signup("Paul Tremblay", "a@example.com", code="MP-INS-0000001")
        second = self._signup("Paul Tremblay", "b@example.com", code="MP-INS-0000002")
        signup, score, rule = find_signup_for_payment("PAUL TREMBLAY", self._candidates(),
                                                      transfer_message="Party MP-INS-0000002", threshold=74)
        self.assertEqual((signup, rule, score), (second, "code", 100))

    def test_tied_names_no_code_no_match(self):
        self._signup("Paul Tremblay", "a@example.com")
        self._signup("Paul Tremblay", "b@example.com")
        signup, _, _ = find_signup_for_payment("PAUL TREMBLAY", self._candidates(), threshold=74)
        self.assertIsNone(signup)

    # --- the whole robot loop, end to end --------------------------------------------------

    def _run_robot(self, payer_name, amount, payer_email):
        payment = {
            "bank_info_name": payer_name, "bank_info_amt": amount,
            "from_email": "notify@payments.interac.ca", "reply_to_email": payer_email,
            "uid": "4242", "subject": "Virement Interac : PAUL TREMBLAY vous a envoyé 60,00 $",
            "email_received_date": datetime(2026, 11, 27, 16, 46, 12, tzinfo=timezone.utc),
            "transfer_message": "", "email_body": "",
        }
        env = {"MAIL_USERNAME": "robot@example.com", "MAIL_PASSWORD": "x", "IMAP_SERVER": "fake.invalid",
               "BANK_EMAIL_NAME_CONFIDANCE": "74"}
        with patch.dict(os.environ, env), \
             patch("imaplib.IMAP4_SSL", return_value=FakeMailbox()), \
             patch("utils.extract_interac_transfers", return_value=[payment]), \
             patch("utils.notify_pass_event") as notify, \
             patch("utils.send_push_notification_to_admins"), \
             patch("utils.send_email_async") as send, \
             patch("utils.send_email") as send_sync:
            _match_gmail_payments_to_passes_impl()
        self.assertFalse(send.called or send_sync.called, "an email tried to leave")
        return notify

    def test_robot_matches_payer_for_friend(self):
        leo = self._signup("Léo Gagnon", PAYER)
        notify = self._run_robot("PAUL TREMBLAY", 60.0, PAYER)

        leo = db.session.get(Signup, leo.id)
        self.assertTrue(leo.paid)
        passport = db.session.get(Passport, leo.passport_id)
        self.assertEqual((passport.user.name, passport.sold_amt, passport.paid), ("Léo Gagnon", 60.0, True))

        payment = EbankPayment.query.one()
        self.assertEqual((payment.result, payment.matched_name, payment.matched_pass_id),
                         ("MATCHED", "Léo Gagnon", passport.id))
        self.assertIn("by payer email", payment.note)
        self.assertEqual(notify.call_args.kwargs["event_type"], "payment_received")

    def test_robot_leaves_stranger_payment_for_admin(self):
        leo = self._signup("Léo Gagnon", "seb@example.com")
        self._run_robot("PAUL TREMBLAY", 60.0, PAYER)

        self.assertFalse(db.session.get(Signup, leo.id).paid)
        self.assertEqual(Passport.query.count(), 0)
        self.assertEqual(EbankPayment.query.one().result, "NO_MATCH")


if __name__ == "__main__":
    unittest.main(verbosity=2)
