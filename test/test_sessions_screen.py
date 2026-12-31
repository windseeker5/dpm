"""The admin's Sessions list and the public "send me my link" form (api/sessions.py).
Temporary database and a fake mail server: nothing here can reach a real inbox.

Run from app/:  python -m unittest test.test_sessions_screen -v
"""
import unittest
from datetime import datetime, timedelta
from unittest import mock

from test import test_session_emails as base
from test.test_session_emails import FakeSMTP
from models import db, ActivitySlot, Passport, Redemption, Setting, SlotBooking
from api import sessions
import utils


class InlineThread:
    """Runs the background mail work right away, so a test can look at the result."""
    def __init__(self, target, args=(), kwargs=None, **_): self.run_it = lambda: target(*args, **(kwargs or {}))
    def start(self): self.run_it()


class SessionsScreenTests(unittest.TestCase):
    _book = base.SessionEmailTests._book
    _make_passport = base.SessionEmailTests._make_passport
    _subject = staticmethod(base.SessionEmailTests._subject)

    def setUp(self):
        base.SessionEmailTests.setUp(self)
        self.app.register_blueprint(sessions.sessions_bp)
        for rule, name in (("/login", "login"), ("/dash/<int:activity_id>", "activity_dashboard"),
                           ("/pass/<pass_code>", "show_pass"), ("/shop", "shop"),
                           ("/shop/activity/<int:activity_id>", "shop_activity"),
                           ("/paid/<int:passport_id>", "mark_passport_paid"),
                           ("/approve/<int:signup_id>", "approve_and_create_pass")):
            self.app.add_url_rule(rule, name, lambda **k: "", methods=["GET", "POST"])
        for target in (mock.patch("threading.Thread", InlineThread), mock.patch("time.sleep", lambda *_: None)):
            target.start()
            self.addCleanup(target.stop)
        self.activity.show_in_shop = True
        db.session.add_all([Setting(key="SHOP_ENABLED", value="True"),
                            Setting(key="MAIL_USERNAME", value="club@example.invalid")])
        # The booking made by the base class goes through the real path instead.
        db.session.delete(self.booking)
        self.slot.seats_taken = 0
        db.session.commit()
        self.booking, problem = utils.book_session_for_passport(self.slot, self.passport)
        self.assertIsNone(problem)
        self.ids = (self.slot.id, self.booking.id, self.passport.id, self.activity.id)
        FakeSMTP.sent = []
        self.client = self.app.test_client()
        with self.client.session_transaction() as s:
            s["admin"] = "admin@example.invalid"

    def tearDown(self):
        base.SessionEmailTests.tearDown(self)

    def _post(self, url, **form):
        r = self.client.post(url, data=form)
        with self.client.session_transaction() as s:
            self.flashes = [m for _, m in s.pop("_flashes", [])]
        db.session.expire_all()
        self.slot = db.session.get(ActivitySlot, self.ids[0])
        self.booking = db.session.get(SlotBooking, self.ids[1])
        self.passport = db.session.get(Passport, self.ids[2])
        return r

    def _subjects(self):
        return [self._subject(m) for m in FakeSMTP.sent]

    def _form(self, slot=None, **kw):
        slot = slot or self.slot
        return {"date": f"{slot.starts_at:%Y-%m-%d}", "time": f"{slot.starts_at:%H:%M}",
                "location": slot.location, "court": slot.court, "capacity": slot.capacity, **kw}

    # -- access ----------------------------------------------------------

    def test_every_admin_action_needs_a_login(self):
        anon = self.app.test_client()
        rules = [r for r in self.app.url_map.iter_rules()
                 if r.endpoint.startswith("sessions.") and r.endpoint != "sessions.send_my_link"]
        self.assertEqual(len(rules), 7)
        for rule in rules:
            r = anon.post(rule.rule.replace("<int:activity_id>", str(self.ids[3]))
                          .replace("<int:slot_id>", str(self.ids[0])).replace("<int:booking_id>", str(self.ids[1])))
            self.assertTrue(r.location.endswith("/login"), rule.endpoint)
        self.assertEqual(SlotBooking.query.filter_by(status="confirmed").count(), 1)

    # -- sessions --------------------------------------------------------

    def test_add_two_courts_but_not_the_same_one_twice(self):
        url = f"/activity/{self.ids[3]}/sessions/add"
        self._post(url, **self._form(court="4"))
        self.assertEqual(ActivitySlot.query.count(), 2)
        self._post(url, **self._form(court=" 4 "))
        self.assertEqual(ActivitySlot.query.count(), 2)
        self.assertIn("already exists", self.flashes[0])

    def test_add_refuses_a_past_date_and_a_bad_form(self):
        url = f"/activity/{self.ids[3]}/sessions/add"
        for bad in ({"date": "2020-01-01"}, {"capacity": "0"}, {"capacity": "x"}, {"time": ""}):
            self._post(url, **self._form(court="9", **bad) if "court" not in bad else bad)
        self.assertEqual(ActivitySlot.query.count(), 1)

    def test_cancel_emails_players_gives_back_the_session_and_can_be_added_again(self):
        self.assertEqual(self.passport.uses_remaining, 4)
        self._post(f"/activity-session/{self.ids[0]}/cancel")
        self.assertEqual((self.slot.status, self.slot.seats_taken, self.passport.uses_remaining), ("cancelled", 0, 5))
        self.assertEqual(len(FakeSMTP.sent), 1)
        self.assertIn("Séance annulée", self._subjects()[0])
        self._post(f"/activity/{self.ids[3]}/sessions/add", **self._form(capacity=6))
        self.assertEqual((ActivitySlot.query.count(), self.slot.status, self.slot.capacity), (1, "active", 6))

    def test_cancelling_gives_the_session_back_even_after_an_early_check_in(self):
        self._post(f"/activity-session/booking/{self.ids[1]}/check-in")
        self.assertEqual((self.passport.uses_remaining, Redemption.query.count()), (4, 1))
        self._post(f"/activity-session/{self.ids[0]}/cancel")
        self.assertEqual((self.passport.uses_remaining, Redemption.query.count()), (5, 0))

    def test_cancelling_a_past_session_refunds_and_emails_nobody(self):
        self.slot.starts_at = utils.local_now() - timedelta(days=3)
        db.session.commit()
        self._post(f"/activity-session/{self.ids[0]}/cancel")
        self.assertEqual((self.slot.status, self.passport.uses_remaining, FakeSMTP.sent), ("cancelled", 4, []))

    def test_new_place_emails_the_players_only_when_asked(self):
        url = f"/activity-session/{self.ids[0]}/edit"
        self._post(url, **self._form(court="7"))
        self.assertEqual((self.slot.court, FakeSMTP.sent), ("7", []))
        self._post(url, **self._form(court="8", notify="on"))
        self.assertIn("Changement de lieu", self._subjects()[0])
        FakeSMTP.sent = []
        self._post(url, **self._form(capacity=9, notify="on"))
        self.assertEqual((self.slot.capacity, FakeSMTP.sent), (9, []))

    def test_edit_keeps_the_date_of_a_booked_session_and_enough_spots(self):
        before, url = self.slot.starts_at, f"/activity-session/{self.ids[0]}/edit"
        self._post(url, **self._form(date="2031-01-01"))
        self.assertEqual(self.slot.starts_at, before)
        self._book(self.slot, self._make_passport())
        self.slot.seats_taken = 2
        db.session.commit()
        self._post(url, **self._form(capacity=1))
        self.assertEqual(self.slot.capacity, 2)

    def test_edit_onto_another_session_changes_nothing(self):
        self._post(f"/activity/{self.ids[3]}/sessions/add", **self._form(court="4"))
        r = self._post(f"/activity-session/{self.ids[0]}/edit", **self._form(court="4"))
        self.assertEqual((r.status_code, self.slot.court), (302, "3"))

    # -- players ---------------------------------------------------------

    def test_removed_player_gets_the_session_back_even_at_the_last_minute(self):
        self.slot.starts_at = utils.local_now() + timedelta(hours=2)
        db.session.commit()
        self._post(f"/activity-session/booking/{self.ids[1]}/remove")
        self.assertEqual((self.booking.status, self.slot.seats_taken, self.passport.uses_remaining), ("cancelled", 0, 5))
        self.assertEqual(len(FakeSMTP.sent), 1)
        self._post(f"/activity-session/booking/{self.ids[1]}/remove")
        self.assertEqual((self.passport.uses_remaining, len(FakeSMTP.sent)), (5, 1), "a double click gives back once")

    def test_unsubscribed_player_still_gets_the_cancellation_email(self):
        self.booking.user.email_opt_out = True
        db.session.commit()
        self._post(f"/activity-session/booking/{self.ids[1]}/remove")
        self.assertEqual((self.booking.status, len(FakeSMTP.sent)), ("cancelled", 1))

    def test_add_player_books_emails_and_refuses_the_impossible(self):
        other = self._make_passport(uses=1).id
        db.session.commit()
        url = f"/activity-session/{self.ids[0]}/players/add"
        self._post(url, passport_id=other)
        self.assertEqual((self.slot.seats_taken, db.session.get(Passport, other).uses_remaining), (2, 0))
        self.assertIn("Séance réservée", self._subjects()[0])
        self._post(url, passport_id=other)
        self.assertEqual(self.flashes, ["This attendee is already in this session."])
        third = self._make_passport().id
        db.session.commit()
        self._post(url, passport_id=third)
        self.assertEqual(self.flashes, ["This session is full."])
        self.assertEqual(db.session.get(Passport, third).uses_remaining, 5)
        self._post(url, passport_id="")
        self.assertEqual(self.flashes, ["Choose an attendee."])

    def test_check_in_then_undo_takes_no_second_session(self):
        url = f"/activity-session/booking/{self.ids[1]}/"
        self._post(url + "check-in")
        self.assertIsNotNone(self.booking.attended_dt)
        self.assertEqual((Redemption.query.count(), self.passport.uses_remaining, len(FakeSMTP.sent)), (1, 4, 1))
        self._post(url + "check-in")
        self.assertEqual((Redemption.query.count(), len(FakeSMTP.sent)), (1, 1), "a double click checks in once")
        self._post(url + "undo-check-in")
        self.assertIsNone(self.booking.attended_dt)
        self.assertEqual((Redemption.query.count(), self.passport.uses_remaining), (0, 4))

    # -- the list --------------------------------------------------------

    def test_list_shows_players_payment_and_escapes_names(self):
        self.booking.user.name = "<b>Bob</b>"
        self.passport.paid = False
        self.passport.passport_type_name = "<i>5</i>"
        db.session.commit()
        with self.app.test_request_context("/"):
            data = sessions.session_list(self.activity)
        row = data["rows"][0]
        self.assertEqual((row["count"], row["unpaid"], row["full"], row["can_add"]), ("1 of 2 booked", 1, False, True))
        self.assertIsNone(row["players"][0]["check_in"], "the button is for game day")
        self.assertEqual([a.get("label") for a in row["players"][0]["actions"]],
                         ["Check in", "Mark paid", None, "Remove attendee"])

    def test_todays_session_stays_in_upcoming_after_it_started(self):
        self.slot.starts_at = utils.local_now().replace(hour=0, minute=0, second=0, microsecond=0)
        db.session.commit()
        with self.app.test_request_context("/"):
            row = sessions.session_list(self.activity)["rows"][0]
        self.assertEqual((row["over"], row["can_add"], row["when"]), (True, False, "Today at 00:00"))
        player = row["players"][0]
        self.assertTrue(player["check_in"]["data-redeem-url"].endswith("/check-in"))
        self.assertNotIn("Check in", [a.get("label") for a in player["actions"]])
        with self.app.test_request_context("/?sessions=past"):
            self.assertEqual(sessions.session_list(self.activity)["rows"], [])

    # -- the organizer's notices ----------------------------------------

    def test_organizer_hears_about_a_full_session_only_when_full(self):
        utils.notify_session_admin(self.app, [self.ids[0]], "full")
        self.assertEqual(FakeSMTP.sent, [])
        self.slot.seats_taken = 2
        db.session.commit()
        utils.notify_session_admin(self.app, [self.ids[0], None], "full")
        utils.notify_session_admin(self.app, [self.ids[0]], "cancelled", player="<Ann>")
        self.assertEqual([s.split(":")[0] for s in self._subjects()], ["Session full", "Cancellation"])
        for m in FakeSMTP.sent:
            self.assertEqual(m["To"], "club@example.invalid")
            self.assertNotEqual(m["Precedence"], "bulk")
        self.assertIn("&lt;Ann&gt;", str(FakeSMTP.sent[1]) + "".join(
            p.get_payload(decode=True).decode() for p in FakeSMTP.sent[1].walk() if p.get_content_type() == "text/html"))

    # -- "send me my link" -----------------------------------------------

    def test_my_link_never_reveals_who_is_registered(self):
        anon, url, answers = self.app.test_client(), f"/shop/activity/{self.ids[3]}/my-link", []
        for address in ("Player@Example.invalid", "stranger@example.invalid"):
            r = anon.post(url, data={"email": address})
            with anon.session_transaction() as s:
                answers.append((r.status_code, r.location, s.pop("_flashes")))
        self.assertEqual(answers[0], answers[1])
        self.assertEqual([m["To"] for m in FakeSMTP.sent], ["player@example.invalid"])
        anon.post(url, data={"email": "player@example.invalid"})
        self.assertEqual(len(FakeSMTP.sent), 1, "asking again right away sends nothing more")

    # -- two requests at the same moment ----------------------------------

    def test_double_click_on_book_is_refused_politely(self):
        other = self._make_passport()
        db.session.commit()
        with mock.patch.object(utils, "has_booking_at_same_time", return_value=False):
            real = utils.claim_slot_seat

            def claim_after_the_other_request(slot_id):     # it booked between check and claim
                self._book(self.slot, other)
                return real(slot_id)
            with mock.patch.object(utils, "claim_slot_seat", claim_after_the_other_request):
                self.assertEqual(utils.book_session_for_passport(self.slot, other), (None, "already_booked"))
        self.assertEqual(db.session.get(Passport, other.id).uses_remaining, 5)

    def test_second_court_booked_meanwhile_is_refused(self):
        court4 = ActivitySlot(activity_id=self.ids[3], starts_at=self.slot.starts_at, capacity=4, seats_taken=0,
                              status="active", location="Centre Exemple", court="4")
        db.session.add(court4)
        db.session.commit()
        with mock.patch.object(utils, "has_booking_at_same_time", side_effect=[False, True]):
            self.assertEqual(utils.book_session_for_passport(court4, self.passport), (None, "same_time"))
        self.assertEqual((db.session.get(ActivitySlot, court4.id).seats_taken, self.passport.uses_remaining), (0, 4))

    def test_checked_in_player_never_gets_the_session_back(self):
        self.booking.attended_dt = datetime.now()
        db.session.commit()
        self.assertFalse(utils.release_slot_booking(self.ids[1], "x", unless_attended=True))
        self.assertEqual((self.passport.uses_remaining, self.booking.status), (4, "confirmed"))

    # -- the servers run in UTC -------------------------------------------

    def test_session_time_is_quebec_time_on_a_utc_server(self):
        import os
        import time
        old = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        try:
            self.assertGreater(abs((datetime.now() - utils.local_now()).total_seconds()), 3 * 3600)
            self.slot.starts_at = utils.local_now() + timedelta(hours=1)
            db.session.commit()
            self.assertIn(self.slot.id, [s.id for s in utils.get_available_slots(self.ids[3])])
        finally:
            os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
            time.tzset()


if __name__ == "__main__":
    unittest.main()
