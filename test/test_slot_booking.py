"""Unit tests for session scheduling helpers (utils.claim_slot_seat and friends).

These run against a temporary SQLite file, NOT instance/minipass.db, and create no
User/Passport/Signup that would ever trigger an email — nothing here touches SMTP.

Run:  python -m unittest test.test_slot_booking -v
"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask                                    # noqa: E402
from models import (db, Activity, PassportType, Passport, Signup, User,      # noqa: E402
                    ActivitySlot, SlotBooking)
import utils                                               # noqa: E402


def _naive_utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SlotBookingTestCase(unittest.TestCase):

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        self.app = Flask(__name__)
        self.app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{self.db_path}"
        self.app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
        self.app.config["TESTING"] = True
        db.init_app(self.app)

        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.activity = Activity(name="Wingfoil Lessons", uses_scheduling=True, status="active")
        db.session.add(self.activity)
        db.session.flush()

        self.ptype = PassportType(activity_id=self.activity.id, name="5 lessons",
                                  type="permanent", price_per_user=250.0, sessions_included=5)
        self.user = User(name="Test Player", email="player@example.invalid")
        db.session.add_all([self.ptype, self.user])
        db.session.flush()

        self.slot = ActivitySlot(activity_id=self.activity.id,
                                 starts_at=utils.local_now() + timedelta(days=7),
                                 capacity=2, seats_taken=0, status="active")
        db.session.add(self.slot)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()
        os.close(self.db_fd)
        os.unlink(self.db_path)

    # -- helpers ---------------------------------------------------------

    def _make_signup(self):
        signup = Signup(user_id=self.user.id, activity_id=self.activity.id,
                        passport_type_id=self.ptype.id, status="pending")
        db.session.add(signup)
        db.session.flush()
        return signup

    def _make_passport(self, uses=5):
        passport = Passport(pass_code=f"MP{os.urandom(4).hex()}", user_id=self.user.id,
                            activity_id=self.activity.id, passport_type_id=self.ptype.id,
                            uses_remaining=uses, paid=True)
        db.session.add(passport)
        db.session.flush()
        return passport

    def _make_booking(self, signup, status="held", held_until=None):
        booking = SlotBooking(slot_id=self.slot.id, activity_id=self.activity.id,
                              user_id=self.user.id, signup_id=signup.id,
                              status=status, held_until=held_until)
        db.session.add(booking)
        db.session.flush()
        return booking

    def _seats(self):
        db.session.expire(self.slot)
        return ActivitySlot.query.get(self.slot.id).seats_taken

    # -- claim -----------------------------------------------------------

    def test_claim_respects_capacity(self):
        self.assertTrue(utils.claim_slot_seat(self.slot.id))
        self.assertTrue(utils.claim_slot_seat(self.slot.id))
        self.assertFalse(utils.claim_slot_seat(self.slot.id), "third claim must fail")
        db.session.commit()
        self.assertEqual(self._seats(), 2)

    def test_claim_rejects_cancelled_slot(self):
        self.slot.status = "cancelled"
        db.session.commit()
        self.assertFalse(utils.claim_slot_seat(self.slot.id))
        self.assertEqual(self._seats(), 0)

    def test_concurrent_claims_never_oversell(self):
        """8 threads race for 2 seats -> exactly 2 win. Mirrors gunicorn 2x4 workers."""
        self.slot.capacity = 2
        db.session.commit()

        results, lock = [], threading.Lock()

        def worker():
            with self.app.app_context():
                try:
                    db.session.execute(db.text("PRAGMA busy_timeout = 10000"))
                    ok = utils.claim_slot_seat(self.slot.id)
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    ok = False
                finally:
                    db.session.remove()
                with lock:
                    results.append(ok)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(sum(results), 2, f"expected exactly 2 winners, got {results}")
        self.assertEqual(self._seats(), 2)

    # -- handoff ---------------------------------------------------------

    def test_handoff_confirms_and_consumes_one_credit(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        booking = self._make_booking(signup)
        db.session.commit()

        passport = self._make_passport(uses=5)
        result = utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertEqual(result, "confirmed")
        booking = SlotBooking.query.get(booking.id)
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual(booking.passport_id, passport.id)
        self.assertTrue(booking.credit_consumed)
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 4)
        self.assertEqual(self._seats(), 1, "confirming must NOT change the seat count")

    def test_handoff_is_idempotent(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        self._make_booking(signup)
        db.session.commit()
        passport = self._make_passport(uses=5)

        self.assertEqual(utils.attach_slot_booking_to_passport(signup, passport), "confirmed")
        db.session.commit()
        # Simulates a Stripe webhook replay / admin double-click.
        self.assertEqual(utils.attach_slot_booking_to_passport(signup, passport), "already")
        db.session.commit()

        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 4,
                         "replay must not consume a second credit")

    def test_handoff_without_booking_is_noop(self):
        signup = self._make_signup()
        db.session.commit()
        passport = self._make_passport(uses=5)
        self.assertEqual(utils.attach_slot_booking_to_passport(signup, passport), "no_booking")
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 5)

    def test_handoff_reclaims_expired_hold_when_seat_free(self):
        signup = self._make_signup()
        booking = self._make_booking(signup, status="expired")   # seat already released
        db.session.commit()
        passport = self._make_passport(uses=5)

        result = utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertEqual(result, "reclaimed")
        self.assertEqual(SlotBooking.query.get(booking.id).status, "confirmed")
        self.assertEqual(self._seats(), 1)

    def test_handoff_flags_slot_full_but_passport_survives(self):
        signup = self._make_signup()
        booking = self._make_booking(signup, status="expired")
        # Someone else took both seats while the hold was expired.
        utils.claim_slot_seat(self.slot.id)
        utils.claim_slot_seat(self.slot.id)
        db.session.commit()

        passport = self._make_passport(uses=5)
        result = utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertEqual(result, "slot_full")
        self.assertEqual(SlotBooking.query.get(booking.id).status, "cancelled")
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 5)
        self.assertIsNotNone(Passport.query.get(passport.id), "paid passport must survive")

    def test_handoff_never_raises_on_zero_credit_passport(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        self._make_booking(signup)
        db.session.commit()

        passport = self._make_passport(uses=0)
        result = utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertEqual(result, "confirmed")
        booking = SlotBooking.query.filter_by(signup_id=signup.id).first()
        self.assertFalse(booking.credit_consumed)
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 0)

    # -- release ---------------------------------------------------------

    def test_release_frees_seat_and_refunds_credit(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        booking = self._make_booking(signup)
        db.session.commit()
        passport = self._make_passport(uses=5)
        utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertTrue(utils.release_slot_booking(booking.id, "cancelled_by_user"))
        db.session.commit()

        self.assertEqual(self._seats(), 0)
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 5)
        self.assertEqual(SlotBooking.query.get(booking.id).status, "cancelled")

    def test_double_release_refunds_only_once(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        booking = self._make_booking(signup)
        db.session.commit()
        passport = self._make_passport(uses=5)
        utils.attach_slot_booking_to_passport(signup, passport)
        db.session.commit()

        self.assertTrue(utils.release_slot_booking(booking.id, "cancelled_by_user"))
        db.session.commit()
        self.assertFalse(utils.release_slot_booking(booking.id, "cancelled_by_user"))
        db.session.commit()

        self.assertEqual(self._seats(), 0, "seat must not be freed twice")
        self.assertEqual(Passport.query.get(passport.id).uses_remaining, 5,
                         "credit must not be refunded twice")

    def test_release_of_expired_booking_does_not_double_free_seat(self):
        signup = self._make_signup()
        booking = self._make_booking(signup, status="expired")   # sweeper already freed it
        db.session.commit()
        self.assertEqual(self._seats(), 0)

        self.assertTrue(utils.release_slot_booking(booking.id, "signup_rejected"))
        db.session.commit()

        self.assertEqual(self._seats(), 0, "expired seat was already freed")
        self.assertEqual(SlotBooking.query.get(booking.id).status, "cancelled")

    # -- sweeper ---------------------------------------------------------

    def test_sweeper_expires_lapsed_holds_and_cancels_signup(self):
        self.activity.workflow_type = "payment_first"
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        self.slot.activity.unpaid_hold_hours = 72
        booking = self._make_booking(signup, held_until=_naive_utc_now() - timedelta(hours=1))
        db.session.commit()

        with mock.patch.object(utils, "_send_session_emails") as send:
            count = utils.expire_stale_slot_holds()
        send.assert_called_once_with("sessionCancelled", [booking.id], unpaid=True)

        self.assertEqual(count, 1)
        self.assertEqual(SlotBooking.query.get(booking.id).status, "expired")
        self.assertEqual(self._seats(), 0)
        self.assertEqual(Signup.query.get(signup.id).status, "cancelled")

    def test_sweeper_leaves_live_holds_alone(self):
        signup = self._make_signup()
        utils.claim_slot_seat(self.slot.id)
        booking = self._make_booking(signup, held_until=_naive_utc_now() + timedelta(hours=24))
        db.session.commit()

        self.assertEqual(utils.expire_stale_slot_holds(), 0)
        self.assertEqual(SlotBooking.query.get(booking.id).status, "held")
        self.assertEqual(self._seats(), 1)

    # -- misc ------------------------------------------------------------

    # -- check-in: which booking (if any) does a scan fulfil? ------------

    def _slot_at(self, when, capacity=4):
        slot = ActivitySlot(activity_id=self.activity.id, starts_at=when,
                            capacity=capacity, seats_taken=0, status="active")
        db.session.add(slot)
        db.session.flush()
        return slot

    def _booking_on(self, slot, passport, status="confirmed", attended=None):
        booking = SlotBooking(slot_id=slot.id, activity_id=self.activity.id,
                              user_id=self.user.id, passport_id=passport.id,
                              status=status, credit_consumed=True, attended_dt=attended)
        db.session.add(booking)
        db.session.flush()
        return booking

    def test_walkin_has_no_booking_to_fulfil(self):
        """No reservation -> check-in must charge a credit."""
        passport = self._make_passport(uses=5)
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(passport))

    def test_booking_today_is_fulfilled(self):
        passport = self._make_passport(uses=5)
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        booking = self._booking_on(slot, passport)
        db.session.commit()
        self.assertEqual(utils.find_booking_to_fulfil(passport).id, booking.id)

    def test_booking_tomorrow_is_not_fulfilled(self):
        """Turning up a day early must not consume tomorrow's reservation for free."""
        passport = self._make_passport(uses=5)
        self._booking_on(self._slot_at(utils.local_now() + timedelta(days=1)), passport)
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(passport))

    def test_already_attended_booking_is_not_reused(self):
        """Second scan the same day is a walk-in, not a free second entry."""
        passport = self._make_passport(uses=5)
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        self._booking_on(slot, passport, attended=_naive_utc_now())
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(passport))

    def test_picks_the_session_nearest_to_now(self):
        """An 11:00 and a 14:00 on the same day: the scan fulfils the closer one."""
        passport = self._make_passport(uses=5)
        base = utils.local_now().replace(minute=0, second=0, microsecond=0)
        near = self._booking_on(self._slot_at(base + timedelta(hours=1)), passport)
        self._booking_on(self._slot_at(base + timedelta(hours=6)), passport)
        db.session.commit()
        self.assertEqual(utils.find_booking_to_fulfil(passport).id, near.id)

    def test_cancelled_booking_is_not_fulfilled(self):
        passport = self._make_passport(uses=5)
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        self._booking_on(slot, passport, status="cancelled")
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(passport))

    def test_another_passports_booking_is_not_fulfilled(self):
        mine = self._make_passport(uses=5)
        theirs = self._make_passport(uses=5)
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        self._booking_on(slot, theirs)
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(mine))

    def test_no_booking_lookup_on_non_scheduled_activity(self):
        """Sessions off -> always a plain redemption, never a 'fulfilment'."""
        self.activity.uses_scheduling = False
        passport = self._make_passport(uses=5)
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        self._booking_on(slot, passport)
        db.session.commit()
        self.assertIsNone(utils.find_booking_to_fulfil(passport))

    def test_has_booking_today_matches_lookup(self):
        passport = self._make_passport(uses=0)   # no credits, but is booked
        slot = self._slot_at(utils.local_now().replace(hour=11, minute=0,
                                                    second=0, microsecond=0))
        self._booking_on(slot, passport)
        db.session.commit()
        self.assertTrue(utils.has_booking_today(passport))

    def test_format_slot_label_is_french(self):
        slot = ActivitySlot(activity_id=self.activity.id,
                            starts_at=datetime(2026, 7, 14, 11, 0), capacity=6)
        self.assertEqual(utils.format_slot_label(slot), "mardi 14 juillet à 11 h 00")

    def test_get_available_slots_excludes_past_and_cancelled(self):
        past = ActivitySlot(activity_id=self.activity.id,
                            starts_at=utils.local_now() - timedelta(days=1), capacity=6)
        cancelled = ActivitySlot(activity_id=self.activity.id,
                                 starts_at=utils.local_now() + timedelta(days=3),
                                 capacity=6, status="cancelled")
        db.session.add_all([past, cancelled])
        db.session.commit()

        ids = [s.id for s in utils.get_available_slots(self.activity.id)]
        self.assertEqual(ids, [self.slot.id])

    def test_full_slots_are_returned_but_flagged(self):
        utils.claim_slot_seat(self.slot.id)
        utils.claim_slot_seat(self.slot.id)
        db.session.commit()

        slots = utils.get_available_slots(self.activity.id)
        self.assertEqual(len(slots), 1, "full slots stay visible (greyed out), not hidden")
        self.assertTrue(slots[0].is_full)
        self.assertEqual(slots[0].seats_left, 0)
        self.assertEqual(utils.get_available_slots(self.activity.id, include_full=False), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
