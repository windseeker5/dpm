"""The four session emails: customizable like every other email, and sent as clean transactional
mail. Temporary database and a fake mail server: nothing here can reach a real inbox.

Run from app/:  python -m unittest test.test_session_emails -v
"""
import email
import os
import smtplib
import sys
import unittest
from datetime import datetime, timedelta
from unittest import mock

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)

from sqlalchemy.exc import IntegrityError                  # noqa: E402
from models import db, ActivitySlot, EmailLog, Setting, SlotBooking  # noqa: E402
from test import test_slot_booking as base                 # noqa: E402
from utils_email_defaults import get_default_email_templates  # noqa: E402
import utils                                               # noqa: E402

ALL = sorted(utils.SESSION_EMAIL_TYPES)


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def ehlo(self): pass
    def starttls(self): pass
    def login(self, *a): pass
    def quit(self): pass
    def sendmail(self, _from, to, raw): FakeSMTP.sent.append(email.message_from_string(raw))


class SessionEmailTests(unittest.TestCase):
    _make_passport = base.SlotBookingTestCase._make_passport
    _make_signup = base.SlotBookingTestCase._make_signup

    def setUp(self):
        base.SlotBookingTestCase.setUp(self)
        # Another test may have imported the app, which loads .env; those values would win.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("MAIL_") or k == "SITE_URL"]:
            del os.environ[key]
        os.chdir(APP_DIR)
        self.app.template_folder = os.path.join(APP_DIR, "templates")
        self.app.config["SECRET_KEY"] = "test"
        FakeSMTP.sent = []
        for target in ("SMTP", "SMTP_SSL"):
            p = mock.patch.object(smtplib, target, FakeSMTP)
            p.start()
            self.addCleanup(p.stop)
        db.session.add_all([Setting(key="SITE_URL", value="https://example.invalid"),
                            Setting(key="MAIL_DEFAULT_SENDER", value="club@example.invalid"),
                            Setting(key="MAIL_SERVER", value="fake"), Setting(key="ORG_NAME", value="Club Test")])
        self.slot.starts_at = (utils.local_now() + timedelta(days=7)).replace(hour=18, minute=15, second=0, microsecond=0)
        self.slot.location, self.slot.court = "Centre Exemple", "3"
        self.passport = self._make_passport()
        self.booking = self._book(self.slot, self.passport)

    def tearDown(self):
        base.SlotBookingTestCase.tearDown(self)

    def _book(self, slot, passport, **kw):
        b = SlotBooking(slot_id=slot.id, activity_id=self.activity.id, user_id=self.user.id,
                        passport_id=passport.id if passport else None, status="confirmed",
                        confirmed_dt=kw.pop("confirmed_dt", datetime.utcnow() - timedelta(days=3)), **kw)
        db.session.add(b)
        db.session.commit()
        return b

    def _send(self, kind, booking=None, **options):
        FakeSMTP.sent = []
        utils._send_session_emails(kind, [(booking or self.booking).id], delay=0, **options)
        return FakeSMTP.sent[0] if FakeSMTP.sent else None

    @staticmethod
    def _subject(msg):
        return str(email.header.make_header(email.header.decode_header(msg["Subject"])))

    @staticmethod
    def _part(msg, kind):
        return next(p.get_payload(decode=True).decode() for p in msg.walk() if p.get_content_type() == kind)

    # -- part of the existing system -------------------------------------

    def test_registered_everywhere(self):
        defaults = get_default_email_templates()
        for kind in ALL:
            with self.subTest(kind):
                self.assertIn(kind, utils.EMAIL_TEMPLATE_TYPES)
                self.assertEqual(utils.template_key(f"{kind}_compiled/index.html"), kind)
                self.assertTrue(os.path.exists(f"templates/email/{kind}.html"))
                for field in ("subject", "title", "admin_message", "cta_text"):
                    self.assertTrue(defaults[kind][field])

    def test_admin_texts_replace_the_defaults(self):
        for kind in ALL:
            with self.subTest(kind):
                self.activity.email_templates = {kind: {
                    "subject": "Mon sujet {{ session_time }}", "cta_text": "Mon bouton",
                    "admin_message": "<p>Mon texte, {{ session_place }}, {{ user_name }}</p>"}}
                db.session.commit()
                msg = self._send(kind)
                html = self._part(msg, "text/html")
                self.assertEqual(self._subject(msg), "Mon sujet 18 h 15")
                self.assertIn(f"Mon texte, Centre Exemple, terrain 3, {self.user.name}", html)
                self.assertIn("Mon bouton", html)

    def test_admin_can_hide_the_qr(self):
        self.activity.email_templates = {"sessionBooked": {"show_qr_code": False}}
        db.session.commit()
        msg = self._send("sessionBooked")
        self.assertNotIn("cid:qr_code", self._part(msg, "text/html"))
        self.assertNotIn("image/png", [p.get_content_type() for p in msg.walk()])

    # -- deliverability --------------------------------------------------

    def test_headers_are_transactional_and_rfc_compliant(self):
        for kind in ALL:
            with self.subTest(kind):
                msg = self._send(kind)
                self.assertEqual(msg["Precedence"], "normal")
                self.assertEqual(msg["Auto-Submitted"], "auto-generated")           # RFC 3834
                self.assertTrue(msg["List-Unsubscribe"].startswith("<https://"))     # RFC 2369
                self.assertEqual(msg["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")  # RFC 8058
                for header in ("From", "To", "Subject", "Date", "Message-ID", "MIME-Version"):
                    self.assertEqual(len(msg.get_all(header)), 1, header)            # RFC 5322

    def test_text_version_and_only_the_qr_attached(self):
        for kind in ALL:
            with self.subTest(kind):
                msg = self._send(kind)
                types = [p.get_content_type() for p in msg.walk()]
                qr = [] if kind == "sessionCancelled" else ["image/png"]
                self.assertEqual(types, ["multipart/related", "multipart/alternative",
                                         "text/plain", "text/html"] + qr)
                self.assertIn("Centre Exemple, terrain 3", self._part(msg, "text/plain"))
                html = self._part(msg, "text/html")
                self.assertEqual("cid:qr_code" in html, bool(qr))
                self.assertIn("Se désabonner", html)
                self.assertNotIn("position:", html.replace("object-position:", ""))
                self.assertNotIn("{{", html)
                self.assertNotIn("&lt;", html)

    def test_subjects_avoid_spam_triggers(self):
        for kind in ALL:
            subject = self._subject(self._send(kind))
            for word in ("urgent", "paiement requis", "action", "!"):
                self.assertNotIn(word, subject.lower())
            self.assertFalse([w for w in subject.split() if len(w) > 4 and w.isupper()], subject)

    def test_unsubscribed_player_still_gets_passport_payment_and_session_emails(self):
        self.user.email_opt_out = True
        db.session.commit()
        for kind in ALL:
            self.assertIsNotNone(self._send(kind), kind)
        for kind in sorted(utils.EMAIL_TEMPLATE_TYPES) + ["email/order_paid.html", "email/cart_order_placed.html"]:
            self.assertEqual(utils.opt_out_applies(kind), kind == "survey_invitation", kind)

    def test_unsubscribed_player_gets_no_announcement(self):
        jobs = [{"to_email": self.user.email.upper(), "html_body": "<p>Nouvelles</p>"}]

        def announce():
            FakeSMTP.sent = []
            with mock.patch("threading.Thread", lambda target: mock.Mock(start=target)), mock.patch("time.sleep"):
                utils.send_bulk_sequential(self.app, jobs, "Nouvelles", activity=self.activity)
            return len(FakeSMTP.sent)

        self.assertEqual(announce(), 1)
        logged = EmailLog.query.count()
        self.user.email_opt_out = True
        db.session.commit()
        self.assertEqual(announce(), 0)
        self.assertFalse(utils.send_email("Nouvelles", self.user.email, html_body="<p>x</p>"))
        self.assertEqual(EmailLog.query.count(), logged, "skipped, not logged as a failure")

    def test_place_cannot_inject_html_or_headers(self):
        self.slot.location = utils.clean_session_text("Gym\r\nBcc: x <script>a</script>", 150)
        db.session.commit()
        for kind in ALL:
            msg = self._send(kind, **({"old_place": "<b>vieux</b>"} if kind == "sessionMoved" else {}))
            self.assertIsNone(msg["Bcc"])
            html = self._part(msg, "text/html")
            self.assertNotIn("<script>", html)
            self.assertNotIn("<b>vieux", html)

    # -- content ---------------------------------------------------------

    def test_cancel_says_whether_the_presence_came_back(self):
        back = self._part(self._send("sessionCancelled", refunded=True), "text/plain")
        lost = self._part(self._send("sessionCancelled", late=True), "text/plain")
        self.assertIn("est remise sur votre passeport", back)
        self.assertIn("moins de 24 heures avant", lost)
        self.assertIn("n'est pas remise", lost)
        self.assertNotIn("Ajouter à mon agenda", back)
        self.assertNotIn("Google Agenda", back)
        self.assertNotIn("Apple ou Outlook", back)

    def test_moved_shows_both_places(self):
        html = self._part(self._send("sessionMoved", old_place="Centre Exemple, terrain 1"), "text/html")
        self.assertIn("Nouveau lieu", html)
        self.assertIn("Ancien lieu", html)
        self.assertIn(f"/pass/{self.passport.pass_code}/session/{self.booking.id}.ics", html)

    def test_player_without_a_passport_yet(self):
        booking = self._book(self.slot, None)
        for kind in ALL:
            html = self._part(self._send(kind, booking), "text/html")
            self.assertNotIn("cid:qr_code", html)
            self.assertNotIn("/pass/", html)

    def test_payment_email_leads_with_the_session(self):
        e = utils._build_pass_event_email("payment_received", self.passport, self.activity)
        utils.send_email(e["subject"], e["to_email"], e["template_name"], e["context"],
                         e["inline_images"], use_hosted_images=True, activity=self.activity)
        html = self._part(FakeSMTP.sent[-1], "text/html")
        self.assertIn("Centre Exemple, terrain 3", html)
        self.assertLess(html.index("18 h 15"), html.index("Votre passeport"))

    # -- unpaid spots ----------------------------------------------------

    def _unpaid(self, hours, method="interac", workflow="payment_first"):
        self.activity.unpaid_hold_hours = hours
        self.activity.workflow_type = workflow
        self.ptype.price_per_user = 10
        db.session.commit()
        signup, error = utils.create_signup_and_user(
            buyer_name="Joueur Essai", buyer_email="essai@example.invalid", buyer_phone="", activity=self.activity,
            passport_type_id=self.ptype.id, requested_sessions=1, slot_id=self.slot.id, payment_method=method)
        self.assertIsNone(error)
        db.session.commit()
        return signup

    def _sweep_after(self, hours, signup):
        """Free unpaid spots as if the signup was that many hours ago. Returns the booking status."""
        booking = signup.slot_booking
        if booking.held_until:
            booking.held_until -= timedelta(hours=hours)
            db.session.commit()
        FakeSMTP.sent = []
        with mock.patch("time.sleep"):
            utils.expire_stale_slot_holds()
        db.session.expire_all()
        return signup.slot_booking.status

    def test_switch_off_keeps_the_unpaid_spot(self):
        signup = self._unpaid(None)
        self.assertIsNone(signup.slot_booking.held_until)
        self.assertEqual(self._sweep_after(1000, signup), "held")
        self.assertEqual((signup.status, FakeSMTP.sent), ("pending", []))

    def test_switch_on_frees_the_spot_and_tells_the_player_once(self):
        signup = self._unpaid(48)
        self.assertEqual(self._sweep_after(47, signup), "held")
        seats = self.slot.seats_taken
        self.assertEqual(self._sweep_after(2, signup), "expired")
        self.assertEqual((self.slot.seats_taken, signup.status, len(FakeSMTP.sent)), (seats - 1, "cancelled", 1))
        self.assertIn("pas reçu votre paiement à temps", self._part(FakeSMTP.sent[0], "text/plain"))
        self.assertEqual(FakeSMTP.sent[0]["Precedence"], "normal")
        self._sweep_after(2, signup)
        self.assertEqual(FakeSMTP.sent, [])

    def test_switched_off_later_or_paid_keeps_the_spot(self):
        signup = self._unpaid(48)
        self.activity.unpaid_hold_hours = None
        self.assertEqual(self._sweep_after(60, signup), "held")
        self.activity.unpaid_hold_hours = 48
        signup.paid = True
        self.assertEqual(self._sweep_after(60, signup), "held")

    def test_abandoned_card_payment_is_freed_silently_even_when_off(self):
        signup = self._unpaid(None, "stripe")
        self.assertEqual(self._sweep_after(3, signup), "expired")
        self.assertEqual(FakeSMTP.sent, [])

    def test_waiting_for_approval_never_lapses(self):
        signup = self._unpaid(24, workflow="approval_first")
        self.assertEqual(self._sweep_after(1000, signup), "held")

    def test_a_time_limit_from_before_never_frees_someone_waiting_for_approval(self):
        signup = self._unpaid(24, workflow="approval_first")
        signup.slot_booking.held_until = datetime.utcnow() - timedelta(days=9)
        db.session.commit()
        self.assertEqual(self._sweep_after(1, signup), "held")

    def _signup_email(self, signup):
        FakeSMTP.sent = []
        with mock.patch.object(utils, "send_email_async", side_effect=lambda app, **kw: utils.send_email(
                subject=kw["subject"], to_email=kw["to_email"], template_name=kw["template_name"],
                context=kw["context"], inline_images={}, use_hosted_images=True)), \
                mock.patch.object(utils, "send_push_notification_to_admins"):
            utils.notify_signup_event(self.app, signup=signup, activity=self.activity)
        return FakeSMTP.sent[0]

    def test_signup_email_says_when_to_pay_only_when_on(self):
        on = self._signup_email(self._unpaid(24))
        for kind in ("text/html", "text/plain"):
            self.assertIn("Payez avant le", self._part(on, kind))
            self.assertIn("pour garder votre place", self._part(on, kind))
        off = self._signup_email(self._unpaid(None))
        self.assertNotIn("Payez avant", self._part(off, "text/html"))

    def test_signup_emails_show_the_session_picked(self):
        for workflow in ("payment_first", "approval_first"):
            with self.subTest(workflow):
                signup = self._unpaid(None, workflow=workflow)
                text = self._part(self._signup_email(signup), "text/plain")
                self.assertIn(utils.format_slot_label(self.slot, include_place=False), text)
                self.assertIn("Centre Exemple, terrain 3", text)
                self.assertNotIn("Annulation possible", text)
                db.session.delete(signup.slot_booking)
                db.session.commit()
                self.assertNotIn("Votre séance", self._part(self._signup_email(signup), "text/html"))

    def _stored_signup_text(self, **changes):
        """What every activity has: its own stored copy of the standard text."""
        copy = {**get_default_email_templates()["signup_payment_first"], **changes}
        self.activity.email_templates = {"signup_payment_first": copy}
        db.session.commit()

    def test_pay_first_email_says_reserved_only_when_a_session_was_picked(self):
        self._stored_signup_text()
        signup = self._unpaid(None)
        text = self._part(self._signup_email(signup), "text/plain")
        self.assertIn("Votre place est réservée", text)
        self.assertNotIn("presque réservée", text)
        self.assertNotIn("Pour réserver votre place", text)
        db.session.delete(signup.slot_booking)
        db.session.commit()
        text = self._part(self._signup_email(signup), "text/plain")
        self.assertIn("Votre place est presque réservée", text)
        self.assertNotIn("Votre place est réservée", text)

    def test_the_organizers_own_words_are_never_replaced(self):
        self._stored_signup_text(title="Bienvenue au club")
        text = self._part(self._signup_email(self._unpaid(None)), "text/plain")
        self.assertIn("Bienvenue au club", text)
        self.assertIn("Il reste à activer votre passeport", text)

    def test_text_version_without_the_html_library_is_still_the_message(self):
        with mock.patch.dict(sys.modules, {"bs4": None}):
            message = self._signup_email(self._unpaid(None))
        text = self._part(message, "text/plain")
        self.assertIn("Votre place est réservée", text)
        self.assertIn("virement Interac", text)
        self.assertNotIn("digital pass", text)
        self.assertNotIn("<p>", text)

    def test_the_html_library_is_installed_on_servers(self):
        with open(os.path.join(APP_DIR, "requirements.txt"), encoding="utf-8") as f:
            self.assertIn("beautifulsoup4==", f.read())

    def test_limit_is_local_time_and_never_after_the_session(self):
        signup = self._unpaid(24)
        limit = utils.local_now() + timedelta(hours=24)
        self.assertEqual(utils.pay_before_label([signup]), utils.format_local_datetime_label(limit, include_weekday=False))
        self.slot.starts_at = utils.local_now() + timedelta(hours=3)
        db.session.commit()
        self.assertEqual(utils.pay_before_label([signup]),
                         utils.format_local_datetime_label(self.slot.starts_at, include_weekday=False))

    def test_the_setting_from_the_form(self):
        from api.sessions import unpaid_hold_hours
        self.assertIsNone(unpaid_hold_hours({"unpaid_hold_hours": "72"}))
        for typed, saved in (("24", 24), ("", 24), ("abc", 24), ("-5", 1), ("99999", 720)):
            self.assertEqual(unpaid_hold_hours({"free_unpaid_spots": "on", "unpaid_hold_hours": typed}), saved)

    # -- reminder --------------------------------------------------------

    def _remind(self, days_before=1, hour=8, minute=5):
        FakeSMTP.sent = []
        now = (self.slot.starts_at - timedelta(days=days_before)).replace(hour=hour, minute=minute)
        real = datetime

        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else real.now(tz)
        with mock.patch.object(utils, "datetime", Clock), mock.patch("time.sleep"), \
                mock.patch.object(utils, "local_now", return_value=now):
            utils.send_session_reminders(now=now)
        return len(FakeSMTP.sent)

    def test_reminder_goes_out_once_the_morning_before(self):
        self.assertEqual(self._remind(days_before=2), 0)
        self.assertEqual(self._remind(hour=7), 0)
        self.assertEqual(self._remind(), 1)
        self.assertIn("avant 18 h 15 ce soir", self._part(FakeSMTP.sent[0], "text/plain"))
        self.assertEqual(self._remind(), 0)
        self.assertEqual(self._remind(hour=15), 0)

    def test_no_reminder_for_a_fresh_booking_or_a_cancelled_one(self):
        local_ten = (self.slot.starts_at - timedelta(days=1)).replace(hour=10, minute=0)
        utc = utils.pytz_timezone("America/Toronto").localize(local_ten).astimezone(utils.utc).replace(tzinfo=None)
        self.booking.confirmed_dt = utc
        db.session.commit()
        self.assertEqual(self._remind(hour=11), 0)
        self.booking.confirmed_dt = datetime.utcnow() - timedelta(days=3)
        self.booking.status = "cancelled"
        db.session.commit()
        self.assertEqual(self._remind(), 0)

    def test_nothing_but_the_cancellation_goes_out_once_cancelled(self):
        self.booking.status = "cancelled"
        db.session.commit()
        FakeSMTP.sent = []
        for kind in ALL:
            utils._send_session_emails(kind, [self.booking.id], delay=0)
        self.assertEqual([log.template_name for log in EmailLog.query], ["sessionCancelled"])

    # -- calendar link and cancel limit -----------------------------------

    def test_calendar_event(self):
        self.slot.location = "Centre Exemple; très, très long nom de lieu pour dépasser la limite de ligne"
        db.session.commit()
        ics = utils.build_session_ics(self.booking)
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode()), 75)
        flat = ics.replace("\r\n ", "")
        self.assertIn("LOCATION:Centre Exemple\\; très\\, très long", flat)
        self.assertIn("terrain 3", flat)
        local = utils.pytz_timezone("America/Toronto").localize(self.slot.starts_at)
        self.assertIn(local.astimezone(utils.utc).strftime("DTSTART:%Y%m%dT%H%M00Z"), flat)

    def test_google_calendar_link_is_the_same_event(self):
        """One tap in Gmail on a phone: Google's add-event page with the session filled in,
        beside the .ics file for every other calendar."""
        from urllib.parse import urlparse, parse_qs

        html = self._part(self._send("sessionBooked"), "text/html")
        self.assertIn("Google Agenda", html)
        self.assertIn("Apple ou Outlook", html)
        self.assertIn(f"/pass/{self.passport.pass_code}/session/{self.booking.id}.ics", html)

        url = utils.session_email_data(self.booking)["google_calendar_url"]
        self.assertTrue(url.startswith("https://calendar.google.com/calendar/render?"))
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        start = utils.pytz_timezone("America/Toronto").localize(self.slot.starts_at).astimezone(utils.utc)
        end = start + timedelta(hours=1)
        self.assertEqual(q["action"], "TEMPLATE")
        self.assertEqual(q["text"], self.slot.activity.name)
        self.assertEqual(q["dates"], f"{start:%Y%m%dT%H%M%SZ}/{end:%Y%m%dT%H%M%SZ}")
        self.assertIn("terrain 3", q["location"])
        self.assertIn(self.passport.pass_code, q["details"])

    def test_cancel_limit_is_24_hours_and_adjustable(self):
        self.assertEqual(self.slot.starts_at - utils.slot_cancel_deadline(self.slot), timedelta(hours=24))
        db.session.add(Setting(key="SLOT_CANCEL_HOURS", value="12"))
        db.session.commit()
        self.assertEqual(utils.get_slot_cancel_hours(), 12)

    # -- two courts at the same time -------------------------------------

    def test_two_courts_same_time_but_no_duplicate(self):
        def slot(court):
            return ActivitySlot(activity_id=self.activity.id, starts_at=self.slot.starts_at, capacity=4,
                                location="Centre Exemple", court=court)
        other = slot("4")
        db.session.add(other)
        db.session.commit()
        self.assertTrue(utils.has_booking_at_same_time(other, passport_id=self.passport.id))
        self.assertTrue(utils.has_booking_at_same_time(other, self.passport.id))
        self.assertFalse(utils.has_booking_at_same_time(self.slot, passport_id=self.passport.id))
        self.assertNotEqual(utils.format_slot_label(other), utils.format_slot_label(self.slot))
        db.session.add(slot("3"))
        with self.assertRaises(IntegrityError):
            db.session.commit()
        db.session.rollback()

    def test_place_wording(self):
        for court, expected in (("3", "Gym, terrain 3"), ("Terrain 3", "Gym, terrain 3"),
                                ("Court central", "Gym, Court central"), ("", "Gym")):
            self.assertEqual(utils.format_slot_place(ActivitySlot(location="Gym", court=court)), expected)

    def test_order_line_names_the_booked_session(self):
        signup = self._make_signup()
        self.assertNotIn("18 h 15", utils.cart_line_detail(signup))
        booking = self._book(self.slot, None, signup_id=signup.id)
        db.session.expire(signup)
        self.assertIn("18 h 15, Centre Exemple, terrain 3", utils.cart_line_detail(signup))
        booking.status = "cancelled"
        db.session.commit()
        self.assertNotIn("18 h 15", utils.cart_line_detail(signup))

    def test_new_texts_hold_no_code_an_admin_could_break(self):
        defaults = get_default_email_templates()
        for kind in ALL:
            self.assertNotIn("{%", str(defaults[kind]), kind)


if __name__ == "__main__":
    unittest.main()


class SessionLengthReasonAlertTests(unittest.TestCase):
    """Length of a session (calendar end), the organizer's reason when cancelling, and the
    "Session not full" alert. Same temporary database and fake mail server as above."""
    _make_passport = SessionEmailTests._make_passport
    _make_signup = SessionEmailTests._make_signup
    setUp, tearDown = SessionEmailTests.setUp, SessionEmailTests.tearDown
    _book, _send, _part = SessionEmailTests._book, SessionEmailTests._send, staticmethod(SessionEmailTests._part)

    def test_length_choices_and_labels(self):
        from api.sessions import length_label, read_minutes, DEFAULT_SESSION_MINUTES
        self.assertEqual(length_label(45), "45 min")
        self.assertEqual(length_label(60), "1 hour")
        self.assertEqual(length_label(90), "1 h 30 min")
        self.assertEqual(length_label(120), "2 hours")
        self.assertEqual(read_minutes("90"), 90)
        for bad in ("", None, "abc", "7", "100000"):
            self.assertEqual(read_minutes(bad), DEFAULT_SESSION_MINUTES)

    def test_calendar_event_lasts_the_session_length(self):
        from api.sessions import save_new_session, session_minutes
        starts = self.slot.starts_at + timedelta(days=1)
        self.assertTrue(save_new_session(self.activity, starts, 4, "Centre Exemple", "1", minutes=90))
        db.session.commit()
        slot = ActivitySlot.query.filter_by(starts_at=starts).one()
        self.assertEqual(slot.ends_at, starts + timedelta(minutes=90))
        self.assertEqual(session_minutes(slot), 90)

        booking = self._book(slot, self.passport)
        start = utils.pytz_timezone("America/Toronto").localize(starts).astimezone(utils.utc)
        end = start + timedelta(minutes=90)
        self.assertIn(end.strftime("DTEND:%Y%m%dT%H%M00Z"), utils.build_session_ics(booking).replace("\r\n ", ""))
        self.assertIn(f"{start:%Y%m%dT%H%M%SZ}%2F{end:%Y%m%dT%H%M%SZ}",
                      utils.session_email_data(booking)["google_calendar_url"])

    def test_old_sessions_without_a_length_count_as_an_hour(self):
        from api.sessions import session_minutes
        self.assertIsNone(self.slot.ends_at)
        self.assertEqual(session_minutes(self.slot), 60)

    def test_cancel_reason_is_in_the_email(self):
        html = self._part(self._send("sessionCancelled", refunded=True, reason="Terrain fermé <pluie>"), "text/html")
        self.assertIn("Raison", html)
        self.assertIn("Terrain fermé &lt;pluie&gt;", html)
        plain = self._send("sessionCancelled", refunded=True)
        self.assertNotIn("Raison", self._part(plain, "text/html"))

    # -- "Session not full" -------------------------------------------------

    def _alert(self, days_before=0, hour=10):
        """Run the alert job at `hour` o'clock, `days_before` the session day (it starts at 18:15)."""
        FakeSMTP.sent = []
        now = (self.slot.starts_at - timedelta(days=days_before)).replace(hour=hour, minute=0)
        with mock.patch.object(utils, "local_now", return_value=now):
            utils.send_session_not_full_alerts(now=now)
        return FakeSMTP.sent

    def test_not_full_alert_goes_to_the_organizer_once(self):
        db.session.add(Setting(key="ADMIN_EMAIL", value="organizer@example.invalid"))
        self.slot.capacity, self.slot.seats_taken = 4, 1
        db.session.commit()
        self.assertEqual(self._alert(days_before=1, hour=12), [])   # 30 h before: too early
        self.assertEqual(self._alert(hour=6), [])                   # never at night
        sent = self._alert(hour=10)
        self.assertEqual(len(sent), 1)
        self.assertIn("organizer@example.invalid", sent[0]["To"])
        self.assertIn("Session not full", sent[0]["Subject"])
        self.assertIn("3 spots are", self._part(sent[0], "text/html"))
        self.assertEqual(self._alert(hour=14), [])                  # once only

    def test_no_not_full_alert_for_a_full_or_cancelled_session(self):
        db.session.add(Setting(key="ADMIN_EMAIL", value="organizer@example.invalid"))
        self.slot.capacity, self.slot.seats_taken = 2, 2
        db.session.commit()
        self.assertEqual(self._alert(), [])
        self.slot.seats_taken, self.slot.status = 0, "cancelled"
        db.session.commit()
        self.assertEqual(self._alert(), [])
