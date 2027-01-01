"""The survey results page with more than 10 people invited.

The list shows 10 people at a time. From the 11th the page needs links to the other pages, and
building them crashed the whole page. The filters and the "Total responses" card also looked only
at the 10 people on screen.

Throwaway database, made-up people with no email address, and pages are only opened: no mail.

Run from app/:  python -m unittest test.test_survey_results_page -v
"""
import atexit
import html
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)

import config                                                     # noqa: E402

_tmp_dir = tempfile.mkdtemp(prefix="minipass_test_")
atexit.register(shutil.rmtree, _tmp_dir, ignore_errors=True)
_tmp_db = os.path.join(_tmp_dir, "test.db")
config.Config.SQLALCHEMY_DATABASE_URI = f"sqlite:///{_tmp_db}"

from app import app, db                                           # noqa: E402
from models import Activity, Admin, Survey, SurveyResponse, SurveyTemplate, User  # noqa: E402

QUESTIONS = {"questions": [{"id": 1, "question": "Aimé?", "type": "multiple_choice",
                            "options": ["Oui", "Non"], "required": True}]}


class SurveyResultsPageTests(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        self.ctx = app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        if os.path.realpath(db.engine.url.database) != os.path.realpath(_tmp_db):
            raise RuntimeError("Refusing to run against a real database")
        db.drop_all()
        db.create_all()
        self.addCleanup(db.session.remove)
        activity = Activity(name="Yoga", status="active")
        template = SurveyTemplate(name="Simple", questions=json.dumps(QUESTIONS))
        db.session.add_all([activity, template, Admin(email="admin", password_hash="x")])
        db.session.flush()
        self.survey = Survey(activity_id=activity.id, template_id=template.id, name="Yoga",
                             survey_token="survey-token")
        db.session.add(self.survey)
        db.session.commit()
        self.url = f"/survey/{self.survey.id}/results"
        self.client = app.test_client()
        with self.client.session_transaction() as s:
            s["admin"] = "admin"

    def _invite(self, people, answered=()):
        """Person 1..people are invited; the ones in `answered` have completed the survey."""
        for n in range(1, people + 1):
            user = User(name=f"Personne {n:02d}")
            db.session.add(user)
            db.session.flush()
            done = n in answered
            db.session.add(SurveyResponse(survey_id=self.survey.id, user_id=user.id, response_token=f"r{n}",
                                          completed=done, responses=json.dumps({"1": "Oui"}) if done else None))
        db.session.commit()

    def _open(self, url=None):
        r = self.client.get(url or self.url)
        self.assertEqual(r.status_code, 200)
        self.page = r.get_data(as_text=True)
        return [int(n) for n in re.findall(r"<strong>Personne (\d+)</strong>", self.page)]

    def _links(self):
        return {html.unescape(u) for u in re.findall(r'href="([^"]+)"', self.page) if "page=" in u}

    def _totals(self):
        return re.findall(r"TOTAL RESPONSES</div>\s*<div[^>]*>(\d+)</div>", self.page)

    def test_nobody_invited_yet(self):
        self.assertEqual(self._open(), [])
        self.assertIn("No responses yet", self.page)

    def test_ten_people_fit_on_one_page(self):
        self._invite(10)
        self.assertEqual(self._open(), list(range(1, 11)))
        self.assertEqual(self._links(), set())

    def test_eleven_people_open_and_every_page_link_works(self):
        self._invite(11)
        self.assertEqual(self._open(), list(range(1, 11)))
        self.assertEqual(self._links(), {f"{self.url}?page=2"})
        self.assertEqual(self._open(self._links().pop()), [11])
        self.assertEqual(self._links(), {f"{self.url}?page=1"})

    def test_total_counts_everyone_on_every_page(self):
        self._invite(14)
        for page in (1, 2):
            self._open(f"{self.url}?page={page}")
            self.assertEqual(self._totals(), ["14", "14"])        # phone and desktop cards

    def test_completion_rate_has_no_useless_decimal(self):
        self._invite(3, {1, 2})
        self._open()
        self.assertEqual(self.page.count(">66.7%</div>"), 2)      # phone and desktop cards
        SurveyResponse.query.update({"completed": True})
        db.session.commit()
        self._open()
        self.assertEqual(self.page.count(">100%</div>"), 2)

    def test_filters_look_at_the_whole_list(self):
        answered = {2, 12, 13}                                    # two of them are on page 2
        self._invite(25, answered)
        self.assertEqual(self._open(f"{self.url}?status=completed"), sorted(answered))
        waiting = [n for n in range(1, 26) if n not in answered]
        self.assertEqual(self._open(f"{self.url}?status=in_progress"), waiting[:10])
        links = self._links()
        self.assertEqual(links, {f"{self.url}?page={p}&status=in_progress" for p in (2, 3)})
        self.assertEqual(self._open(f"{self.url}?page=3&status=in_progress"), waiting[20:])

    def test_a_filter_with_nobody_keeps_the_results_on_screen(self):
        self._invite(12)
        self.assertEqual(self._open(f"{self.url}?status=completed"), [])
        self.assertNotIn("No responses yet", self.page)
        self.assertIn("Aimé?", self.page)
        self.assertIn("Export Results", self.page)
        self.assertIn("Nobody has completed this survey yet.", self.page)

    def test_an_unknown_filter_shows_everyone(self):
        self._invite(3)
        self.assertEqual(self._open(f"{self.url}?status=nonsense"), [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
