"""The "All emails" page: each email's text as it goes out today, custom or default.

Pure logic: no database, no mail. Run from app/:  python -m unittest test.test_email_overview -v
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from email_overview import email_overview, html_to_text   # noqa: E402
from utils_email_defaults import get_default_email_templates  # noqa: E402
import utils                                               # noqa: E402


def overview(**activity):
    act = SimpleNamespace(**{"workflow_type": "approval_first", "uses_scheduling": False,
                             "email_templates": {}, **activity})
    sections = email_overview(act, get_default_email_templates(),
                              consolidate=utils.consolidate_admin_message, session_note=utils.session_note,
                              cancel_hours=24, reminder_days=15)
    return {e["kind"]: e for s in sections for e in s["emails"]}, [s["title"] for s in sections]


class EmailOverviewTests(unittest.TestCase):

    def setUp(self):
        # The late-cancel sentence reads the cancel limit from the settings table.
        patch = mock.patch.object(utils, "get_slot_cancel_hours", return_value=24)
        patch.start()
        self.addCleanup(patch.stop)

    def test_defaults_read_as_text_with_brackets(self):
        emails, titles = overview()
        self.assertEqual(titles, ["Signup and passport", "Survey"])
        new = emails["newPass"]
        self.assertFalse(new["changed"])
        self.assertEqual(new["subject"], "Votre passeport [activité] est prêt")
        self.assertIn("Bonjour [nom],", new["text"])
        self.assertIn("[courriel Interac]", new["text"])        # the unpaid sentence shows
        self.assertIn("L'équipe [organisation]", new["text"])
        for e in emails.values():
            for field in ("subject", "title", "text"):
                self.assertNotIn("{{", e[field])
                self.assertNotIn("{%", e[field])
                self.assertNotIn("<p>", e[field])

    def test_the_activity_own_wording_is_shown_and_marked(self):
        emails, _ = overview(email_templates={"redeemPass": {
            "subject": "Bravo — {{ activity_name }}",
            "admin_message": "<p>Il vous reste {{ credits_remaining }} présences.</p>"}})
        redeem = emails["redeemPass"]
        self.assertTrue(redeem["changed"])
        self.assertEqual(redeem["subject"], "Bravo — [activité]")
        self.assertEqual(redeem["text"], "Il vous reste [nombre] présences.")
        self.assertEqual(redeem["title"], get_default_email_templates()["redeemPass"]["title"])
        self.assertFalse(emails["newPass"]["changed"])

    def test_a_saved_copy_equal_to_the_default_is_not_marked(self):
        default = get_default_email_templates()["newPass"]
        emails, _ = overview(email_templates={"newPass": dict(default)})
        self.assertFalse(emails["newPass"]["changed"])

    def test_only_the_signup_email_this_activity_uses(self):
        emails, _ = overview()
        self.assertIn("signup", emails)
        self.assertNotIn("signup_payment_first", emails)
        emails, _ = overview(workflow_type="payment_first")
        self.assertIn("signup_payment_first", emails)
        self.assertNotIn("signup", emails)

    def test_session_emails_with_their_sentences(self):
        emails, titles = overview(uses_scheduling=True)
        self.assertIn("Sessions", titles)
        self.assertIn("Annulez avant [limite]", emails["sessionReminder"]["text"])
        cases = [sentence for _, sentence in emails["sessionCancelled"]["cases"]]
        self.assertEqual(cases, [utils.session_note("sessionCancelled", refunded=True),
                                 utils.session_note("sessionCancelled", late=True),
                                 utils.session_note("sessionCancelled", unpaid=True)])
        self.assertIn("[une phrase selon le cas]", emails["sessionCancelled"]["text"])

    def test_html_to_text(self):
        self.assertEqual(html_to_text("<p>Un <strong>deux</strong></p><p>À&nbsp;bientôt,<br>L'équipe</p>"),
                         "Un deux\n\nÀ\xa0bientôt,\nL'équipe")


if __name__ == "__main__":
    unittest.main()
