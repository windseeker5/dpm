"""The online passport hides its QR code only when the activity turned it off in every email
that can show one (utils.activity_shows_qr). Pure logic, no database."""
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils import activity_shows_qr  # noqa: E402

OFF = {"show_qr_code": False}
ON = {"show_qr_code": True}


def activity(templates=None, scheduling=False):
    return SimpleNamespace(email_templates=templates, uses_scheduling=scheduling)


class ActivityShowsQrTests(unittest.TestCase):

    def test_nothing_set_shows_it(self):
        self.assertTrue(activity_shows_qr(activity()))
        self.assertTrue(activity_shows_qr(activity({}, scheduling=True)))
        self.assertTrue(activity_shows_qr(None))

    def test_off_in_every_email_hides_it(self):
        self.assertFalse(activity_shows_qr(activity(
            {"newPass": OFF, "paymentReceived": OFF, "redeemPass": OFF})))

    def test_one_email_still_showing_it_keeps_it(self):
        self.assertTrue(activity_shows_qr(activity(
            {"newPass": OFF, "paymentReceived": ON, "redeemPass": OFF})))
        # A box never touched counts as on, like in the emails.
        self.assertTrue(activity_shows_qr(activity({"newPass": OFF, "paymentReceived": OFF})))

    def test_session_emails_count_only_with_sessions(self):
        three_off = {"newPass": OFF, "paymentReceived": OFF, "redeemPass": OFF}
        self.assertFalse(activity_shows_qr(activity(dict(three_off), scheduling=False)))
        self.assertTrue(activity_shows_qr(activity(dict(three_off), scheduling=True)))
        self.assertFalse(activity_shows_qr(activity(
            {**three_off, "sessionBooked": OFF, "sessionReminder": OFF, "sessionMoved": OFF},
            scheduling=True)))

    def test_emails_without_a_qr_do_not_count(self):
        self.assertFalse(activity_shows_qr(activity(
            {"newPass": OFF, "paymentReceived": OFF, "redeemPass": OFF,
             "latePayment": ON, "signup": ON})))


if __name__ == "__main__":
    unittest.main()
