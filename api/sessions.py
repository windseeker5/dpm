"""Sessions of an activity: the admin's list (sessions and their players) and the public
"send me my link" form on the shop page.

Called "sessions" in the UI and "slots" in the database; see the naming note in models.py.
Seats are only ever claimed and released through the helpers in utils.py, which hold the
no-overbooking rules.
"""
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Blueprint, current_app, flash, redirect, request, session, url_for
from sqlalchemy.exc import IntegrityError

from models import (db, Activity, ActivitySlot, AdminActionLog, Passport, Redemption,
                    SlotBooking, User)
from utils import (book_session_for_passport, clean_session_text, format_slot_label, format_slot_place,
                   get_available_slots, get_setting, get_slot_hold_hours, local_now, notify_pass_event,
                   notify_pass_event_bulk, notify_session_event, release_slot_booking)

sessions_bp = Blueprint("sessions", __name__)

LIVE = ("held", "confirmed")
PAST_SESSIONS_SHOWN = 30
LINK_EMAIL_PAUSE_MINUTES = 5

BOOKING_PROBLEMS = {
    "past": "This session is already over.",
    "already_booked": "This attendee is already in this session.",
    "same_time": "This attendee already has a session at the same time.",
    "full": "This session is full.",
    "no_credit": "This passport has no sessions left.",
}


# ---------------------------------------------------------------------------
# Rules, shared with the Edit Activity form in app.py
# ---------------------------------------------------------------------------

# How long a session lasts, in minutes: the choices of the Length field. The calendar event
# in the players' emails ends at starts_at + this. Sessions saved before the field existed
# have no end time and count as an hour.
DEFAULT_SESSION_MINUTES = 60
SESSION_LENGTHS = list(range(30, 241, 15))


def length_label(minutes):
    """"45 min", "1 hour", "1 h 30 min", "2 hours"."""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    if not rest:
        return f"{hours} hour{'s' if hours > 1 else ''}"
    return f"{hours} h {rest} min"


def session_minutes(slot):
    """The length of a saved session, in minutes."""
    if slot is None or not slot.ends_at:
        return DEFAULT_SESSION_MINUTES
    return max(1, int((slot.ends_at - slot.starts_at).total_seconds() // 60))


def read_minutes(value):
    """The Length field, or an hour when it is missing or not one of the choices."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SESSION_MINUTES
    return minutes if minutes in SESSION_LENGTHS else DEFAULT_SESSION_MINUTES


def save_new_session(activity, starts_at, capacity, location="", court="", minutes=DEFAULT_SESSION_MINUTES):
    """Add a session. Returns False when the same one already exists. Does not commit.

    A cancelled session keeps its row (its bookings point to it), and the database allows only
    one row per start time and place, so adding it again brings that row back.
    """
    location = clean_session_text(location, 150)
    court = clean_session_text(court, 40)
    with db.session.no_autoflush:
        slot = ActivitySlot.query.filter_by(
            activity_id=activity.id, starts_at=starts_at, location=location, court=court).first()
    if slot is not None:
        if slot.status == "active":
            return False
        slot.status = "active"
        slot.capacity = max(1, capacity, slot.seats_taken or 0)
        slot.ends_at = starts_at + timedelta(minutes=minutes)
        slot.not_full_alert_dt = None
        return True
    db.session.add(ActivitySlot(activity_id=activity.id, starts_at=starts_at, capacity=max(1, capacity),
                                ends_at=starts_at + timedelta(minutes=minutes),
                                seats_taken=0, status="active", location=location, court=court))
    db.session.flush()
    return True


def unpaid_hold_hours(form):
    """The "Free unpaid spots" setting from the activity form: a number of hours, or None when off."""
    if "free_unpaid_spots" not in form:
        return None
    try:
        return min(max(1, int(form.get("unpaid_hold_hours", ""))), 720)
    except ValueError:
        return get_slot_hold_hours()


def _erase_check_in(booking):
    """Take back a check-in, with its line in the passport's history. Does not commit."""
    attended = booking.attended_dt
    if not attended:
        return
    # A QR scan stamps the booking and the history a moment apart.
    nearby = Redemption.query.filter(
        Redemption.passport_id == booking.passport_id,
        Redemption.date_used >= attended - timedelta(seconds=30),
        Redemption.date_used <= attended + timedelta(seconds=30)).all()
    if nearby:
        db.session.delete(min(nearby, key=lambda r: abs(r.date_used - attended)))
    booking.attended_dt = None


def cancel_session(slot, reason="slot_cancelled"):
    """Cancel a session: free every seat and give every présence back, however late it is.
    Does not commit. Returns what notify_cancelled() needs once the caller has committed.

    A session that is over is only hidden: those présences were used, so nothing is given back
    and nobody is emailed.
    """
    released = []
    # First, and flushed: from here on nobody can book this session while its players are released.
    slot.status = "cancelled"
    db.session.flush()
    if slot.starts_at >= local_now():
        for booking in SlotBooking.query.filter(
                SlotBooking.slot_id == slot.id, SlotBooking.status.in_(LIVE)).all():
            refund = bool(booking.credit_consumed)
            _erase_check_in(booking)        # checked in early for a session that will not happen
            db.session.flush()
            if release_slot_booking(booking.id, reason, refund_credit=True):
                released.append((booking.id, refund))
    return released


def notify_cancelled(released, reason=""):
    """Email the players of cancelled bookings. Call it AFTER committing.
    reason: what the organizer typed when cancelling the session, shown in the email."""
    app = current_app._get_current_object()
    for refunded in (True, False):
        notify_session_event(app, "sessionCancelled",
                             [booking_id for booking_id, was in released if was == refunded],
                             refunded=refunded, late=False, reason=reason)


# ---------------------------------------------------------------------------
# The list on the activity page
# ---------------------------------------------------------------------------

def _when(slot):
    """"Today at 18:15", or "Tue, Dec 22 at 18:15"."""
    day = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get((slot.starts_at.date() - _today().date()).days)
    return f"{day or slot.starts_at.strftime('%a, %b %-d')} at {slot.starts_at:%H:%M}"


def _today():
    return local_now().replace(hour=0, minute=0, second=0, microsecond=0)


def _passport_label(passport, signup):
    """"5 Sessions, 4 left"."""
    if passport is None:
        return signup.passport_type.name if signup and signup.passport_type else "Signup"
    name = passport.passport_type_name or (passport.passport_type.name if passport.passport_type else "Passport")
    left = passport.uses_remaining or 0
    total = passport.passport_type.sessions_included if passport.passport_type else None
    return name if total == 1 and not left else f"{name}, {left}\u00a0left"


def _player_row(booking, slot, over):
    passport, signup, user = booking.passport, booking.signup, booking.user
    name = (user.name if user else None) or "Anonymous"
    paid = bool(passport.paid if passport else signup and signup.paid)
    no_email = bool(user and user.email_opt_out)

    # On game day Check in is a button on the row. Any other day it waits in the menu.
    can_check_in = bool(passport) and not booking.attended_dt
    game_day = slot.starts_at.date() == _today().date()
    check_in = {"data-bs-toggle": "modal", "data-bs-target": "#redeem-modal", "data-user-name": name,
                "data-redeem-url": url_for("sessions.check_in", booking_id=booking.id),
                "data-done": f"{name} is checked in"}
    actions = []
    if booking.attended_dt:
        actions.append({"label": "Undo check-in", "icon": '<i class="ti ti-arrow-back-up"></i>', "attrs": {
            "data-session-post": url_for("sessions.undo_check_in", booking_id=booking.id),
            "data-done": f"Check-in undone for {name}"}})
    elif can_check_in and not game_day:
        actions.append({"label": "Check in", "icon": '<i class="ti ti-login"></i>', "attrs": check_in})
    if passport and not paid:
        actions.append({"label": "Mark paid", "icon": '<i class="ti ti-currency-dollar"></i>', "attrs": {
            "data-bs-toggle": "modal", "data-bs-target": "#mark-paid-modal", "data-user-name": name,
            "data-mark-paid-url": url_for("mark_passport_paid", passport_id=passport.id)}})
    elif not passport and signup:
        pay_first = slot.activity.workflow_type == "payment_first"
        actions.append({"label": "Mark paid" if pay_first else "Approve signup",
                        "icon": f'<i class="ti {"ti-currency-dollar" if pay_first else "ti-check"}"></i>', "attrs": {
            "data-bs-toggle": "modal", "data-bs-target": "#approveSignupModal", "data-user-name": name,
            "data-workflow-type": slot.activity.workflow_type or "",
            "data-approve-url": url_for("approve_and_create_pass", signup_id=signup.id)}})
    if not over and not booking.attended_dt:
        gives_back = "The spot opens up and the session goes back on their passport. " if booking.credit_consumed \
            else "The spot opens up. "
        emailed = ("They are unsubscribed, so they will not get an email." if no_email
                   else "They will get a cancellation email.")
        if actions:
            actions.append({"type": "separator"})
        actions.append({"label": "Remove attendee", "icon": '<i class="ti ti-trash"></i>', "attrs": {
            "data-variant": "destructive",
            "data-session-confirm": url_for("sessions.remove_player", booking_id=booking.id),
            "data-title": f"Remove {name}?", "data-description": gives_back + emailed,
            "data-confirm": "Remove attendee"}})

    return {
        "id": f"booking-{booking.id}", "name": name, "label": _passport_label(passport, signup),
        "url": url_for("show_pass", pass_code=passport.pass_code) if passport else None,
        "paid": paid, "no_email": no_email, "checked_in": bool(booking.attended_dt),
        "check_in": check_in if can_check_in and game_day else None, "actions": actions,
    }


def _count_label(booked, slot):
    """One number that says it all: "Nobody yet", "3 of 4 booked" or "Full, 4 booked"."""
    if not booked:
        return "Nobody yet" if slot.starts_at >= local_now() else "Nobody"
    if slot.seats_left:
        return f"{booked} of {slot.capacity} booked"
    return f"Full, {booked} booked"


def session_list(activity):
    """Everything partials/activity_sessions.html shows. Today's sessions stay under Upcoming
    until midnight, so players can be checked in during and after the game."""
    show_past = request.args.get("sessions") == "past"
    active = ActivitySlot.query.filter_by(activity_id=activity.id, status="active")
    upcoming, past = active.filter(ActivitySlot.starts_at >= _today()), active.filter(ActivitySlot.starts_at < _today())
    if show_past:
        slots = past.order_by(ActivitySlot.starts_at.desc()).limit(PAST_SESSIONS_SHOWN).all()
    else:
        slots = upcoming.order_by(ActivitySlot.starts_at, ActivitySlot.location, ActivitySlot.court).all()

    by_slot = {}
    if slots:
        for booking in SlotBooking.query.options(
            db.joinedload(SlotBooking.user), db.joinedload(SlotBooking.signup),
            db.joinedload(SlotBooking.passport).joinedload(Passport.passport_type),
        ).filter(SlotBooking.slot_id.in_([s.id for s in slots]), SlotBooking.status.in_(LIVE)
                 ).order_by(SlotBooking.created_dt, SlotBooking.id):
            by_slot.setdefault(booking.slot_id, []).append(booking)

    now, rows = local_now(), []
    for slot in slots:
        over = slot.starts_at < now
        players = [_player_row(b, slot, over) for b in by_slot.get(slot.id, [])]
        booked = len(players)
        rows.append({
            "id": slot.id, "when": _when(slot), "place": format_slot_place(slot), "over": over,
            "players": players, "count": _count_label(booked, slot), "full": not slot.seats_left,
            "unpaid": sum(not p["paid"] for p in players),
            "can_add": slot.seats_left > 0 and not over,
            "edit": {
                "data-session-edit": url_for("sessions.edit", slot_id=slot.id),
                "data-date": slot.starts_at.strftime("%Y-%m-%d"), "data-time": slot.starts_at.strftime("%H:%M"),
                "data-location": slot.location or "", "data-court": slot.court or "",
                "data-capacity": slot.capacity, "data-booked": booked, "data-minutes": session_minutes(slot),
            },
            "cancel": {
                "data-variant": "destructive", "data-session-confirm": url_for("sessions.cancel", slot_id=slot.id),
                **({"data-reason": ""} if booked else {}),
                "data-title": "Cancel this session?", "data-confirm": "Cancel session",
                "data-description": f"{_when(slot)}. " + (
                    "Nobody is booked." if not booked else
                    f"{booked} {'attendee gets' if booked == 1 else 'attendees get'} an email, and the session "
                    f"goes back on their passport."),
            },
            "add_player_url": url_for("sessions.add_player", slot_id=slot.id),
        })

    last = ActivitySlot.query.filter_by(activity_id=activity.id).order_by(ActivitySlot.id.desc()).first()
    passports = Passport.query.options(
        db.joinedload(Passport.user), db.joinedload(Passport.passport_type)
    ).filter(Passport.activity_id == activity.id, Passport.uses_remaining > 0).all()
    return {
        "rows": rows, "show_past": show_past, "shown_limit": PAST_SESSIONS_SHOWN,
        "tabs": [
            {"label": "Upcoming", "url": url_for("activity_dashboard", activity_id=activity.id),
             "count": upcoming.count(), "active": not show_past},
            {"label": "Past", "url": url_for("activity_dashboard", activity_id=activity.id, sessions="past"),
             "count": past.count(), "active": show_past},
        ],
        "defaults": {"location": last.location if last else "", "capacity": last.capacity if last else 4,
                     "minutes": session_minutes(last),
                     "min_date": now.strftime("%Y-%m-%d")},
        "passports": sorted(
            ({"id": p.id, "label": f"{(p.user.name if p.user else None) or 'Anonymous'}: {_passport_label(p, None)}"
                                   + ("" if p.paid else ", not paid")} for p in passports),
            key=lambda p: p["label"].lower()),
    }


@sessions_bp.app_context_processor
def _session_list_for_templates():
    return {"session_list": session_list, "session_lengths": [(m, length_label(m)) for m in SESSION_LENGTHS],
            "default_session_minutes": DEFAULT_SESSION_MINUTES}


# ---------------------------------------------------------------------------
# Admin actions
# ---------------------------------------------------------------------------

def admin_page(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "admin" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def _log(action):
    db.session.add(AdminActionLog(admin_email=session.get("admin", "unknown"), action=action))


def _back(activity_id, slot=None):
    past = slot is not None and slot.starts_at < _today()
    return redirect(url_for("activity_dashboard", activity_id=activity_id, sessions="past" if past else None,
                            _anchor="sessions"))


def _read_form():
    """(starts_at or None, capacity or None) from the Add and Edit dialogs."""
    try:
        starts_at = datetime.strptime(f"{request.form.get('date', '')}T{request.form.get('time', '')[:5]}",
                                      "%Y-%m-%dT%H:%M")
    except ValueError:
        starts_at = None
    capacity = request.form.get("capacity", type=int)
    return starts_at, capacity if capacity and 1 <= capacity <= 1000 else None


@sessions_bp.route("/activity/<int:activity_id>/sessions/add", methods=["POST"])
@admin_page
def add(activity_id):
    activity = db.get_or_404(Activity, activity_id)
    starts_at, capacity = _read_form()
    if not activity.uses_scheduling:
        flash("Turn on session booking in Edit Activity first.", "error")
    elif not starts_at or not capacity:
        flash("Choose a date, a time and the number of spots.", "error")
    elif starts_at < local_now():
        flash("This date is already past.", "error")
    else:
        try:
            added = save_new_session(activity, starts_at, capacity,
                                     request.form.get("location"), request.form.get("court"),
                                     read_minutes(request.form.get("minutes")))
            if added:
                _log(f"Session added to {activity.name}: {starts_at:%Y-%m-%d %H:%M}")
            db.session.commit()
        except IntegrityError:          # a double click: the other request won
            db.session.rollback()
            added = False
        if added:
            flash("Session added.", "success")
        else:
            flash("This session already exists. For a second court, enter its terrain.", "warning")
    return _back(activity_id)


@sessions_bp.route("/activity-session/<int:slot_id>/edit", methods=["POST"])
@admin_page
def edit(slot_id):
    slot = db.get_or_404(ActivitySlot, slot_id)
    if slot.status != "active":
        flash("This session is cancelled.", "error")
        return _back(slot.activity_id)

    starts_at, capacity = _read_form()
    booked = slot.seats_taken or 0
    if booked:
        starts_at = slot.starts_at      # the date of a booked session never moves under people
    problem = None
    if not starts_at or not capacity:
        problem = "Choose a date, a time and the number of spots."
    elif starts_at != slot.starts_at and starts_at < local_now():
        problem = "This date is already past."
    elif capacity < booked:
        problem = f"{booked} {'attendee is' if booked == 1 else 'attendees are'} booked, so there must be at least {booked} spots."
    if problem:
        flash(problem, "error")
        return _back(slot.activity_id, slot)

    old_place = format_slot_place(slot)
    if starts_at != slot.starts_at:
        slot.not_full_alert_dt = None   # a new date gets its own "not full" alert
    slot.starts_at, slot.capacity = starts_at, capacity
    slot.ends_at = starts_at + timedelta(minutes=read_minutes(request.form.get("minutes")))
    slot.location = clean_session_text(request.form.get("location"), 150)
    slot.court = clean_session_text(request.form.get("court"), 40)
    new_place = format_slot_place(slot)
    try:
        _log(f"Session edited in {slot.activity.name}: {starts_at:%Y-%m-%d %H:%M}"
             + (f", place: {old_place or 'none'} → {new_place or 'none'}" if new_place != old_place else ""))
        db.session.commit()
    except IntegrityError:
        # The row for this time and place is taken, or the seats changed meanwhile.
        db.session.rollback()
        flash("Another session already has this time and place. Nothing was changed.", "error")
        return _back(slot.activity_id, slot)

    emailed = 0
    if new_place and new_place != old_place and "notify" in request.form and starts_at >= local_now():
        ids = [b.id for b in SlotBooking.query.filter(
            SlotBooking.slot_id == slot.id, SlotBooking.status.in_(LIVE), SlotBooking.attended_dt.is_(None))]
        emailed = len(ids)
        notify_session_event(current_app._get_current_object(), "sessionMoved", ids, old_place=old_place)
    flash("Session saved." + (f" {emailed} {'attendee' if emailed == 1 else 'attendees'} will get an email about the "
                              "new place." if emailed else ""), "success")
    return _back(slot.activity_id, slot)


@sessions_bp.route("/activity-session/<int:slot_id>/cancel", methods=["POST"])
@admin_page
def cancel(slot_id):
    slot = db.get_or_404(ActivitySlot, slot_id)
    if slot.status != "active":
        flash("This session is already cancelled.", "warning")
        return _back(slot.activity_id)
    reason = clean_session_text(request.form.get("reason"), 200)
    released = cancel_session(slot)
    _log(f"Session cancelled in {slot.activity.name}: {slot.starts_at:%Y-%m-%d %H:%M}, {len(released)} booked"
         + (f", reason: {reason}" if reason else ""))
    db.session.commit()
    notify_cancelled(released, reason)
    flash("Session cancelled.", "success")
    return _back(slot.activity_id)


@sessions_bp.route("/activity-session/<int:slot_id>/players/add", methods=["POST"])
@admin_page
def add_player(slot_id):
    slot = db.get_or_404(ActivitySlot, slot_id)
    passport = db.session.get(Passport, request.form.get("passport_id", type=int) or 0)
    if slot.status != "active" or not passport or passport.activity_id != slot.activity_id:
        flash("Choose an attendee.", "error")
        return _back(slot.activity_id)

    booking, problem = book_session_for_passport(slot, passport)
    if problem:
        flash(BOOKING_PROBLEMS[problem], "error")
        return _back(slot.activity_id)
    name = passport.user.name if passport.user else "Attendee"
    _log(f"{name} added to a session of {slot.activity.name}: {slot.starts_at:%Y-%m-%d %H:%M}")
    db.session.commit()
    notify_session_event(current_app._get_current_object(), "sessionBooked", [booking.id])
    flash(f"{name} is booked.", "success")
    return _back(slot.activity_id)


@sessions_bp.route("/activity-session/booking/<int:booking_id>/remove", methods=["POST"])
@admin_page
def remove_player(booking_id):
    """The organizer removes a player: the présence always goes back, even at the last minute."""
    booking = db.get_or_404(SlotBooking, booking_id)
    slot, name = booking.slot, booking.user.name if booking.user else "Attendee"
    if slot.starts_at < local_now() or booking.attended_dt:
        flash("This session is already over, so the attendee can't be removed.", "error")
        return _back(slot.activity_id, slot)

    refunded = bool(booking.credit_consumed)
    if not release_slot_booking(booking.id, "removed_by_admin", refund_credit=True, unless_attended=True):
        flash("This attendee was already removed or is checked in.", "warning")
        return _back(slot.activity_id)
    _log(f"{name} removed from a session of {slot.activity.name}: {slot.starts_at:%Y-%m-%d %H:%M}")
    db.session.commit()
    notify_cancelled([(booking_id, refunded)])
    flash(f"{name} was removed." + (" The session is back on their passport." if refunded else ""), "success")
    return _back(slot.activity_id)


@sessions_bp.route("/activity-session/booking/<int:booking_id>/check-in", methods=["POST"])
@admin_page
def check_in(booking_id):
    """Check in this exact booking. Same result as scanning the QR code, and no présence is
    taken: it was taken when the session was booked."""
    booking = db.get_or_404(SlotBooking, booking_id)
    slot, passport = booking.slot, booking.passport
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    won = passport and SlotBooking.query.filter(
        SlotBooking.id == booking.id, SlotBooking.status.in_(LIVE), SlotBooking.attended_dt.is_(None)
    ).update({"attended_dt": now}, synchronize_session=False)
    if not won:
        db.session.rollback()
        flash("This attendee is already checked in or no longer booked.", "warning")
        return _back(slot.activity_id, slot)

    db.session.add(Redemption(passport_id=passport.id, date_used=now, redeemed_by=session.get("admin", "unknown")))
    _log(f"Passport {passport.pass_code} checked in for the session of {slot.starts_at:%Y-%m-%d %H:%M}.")
    db.session.commit()
    notify_pass_event(
        app=current_app._get_current_object(), event_type="pass_redeemed", pass_data=passport,
        activity=passport.activity, admin_email=session.get("admin"),
        timestamp=datetime.now(timezone.utc) + timedelta(seconds=1))
    flash(f"{passport.user.name if passport.user else 'Attendee'} is checked in.", "success")
    return _back(slot.activity_id, slot)


@sessions_bp.route("/activity-session/booking/<int:booking_id>/undo-check-in", methods=["POST"])
@admin_page
def undo_check_in(booking_id):
    booking = db.get_or_404(SlotBooking, booking_id)
    slot = booking.slot
    if not booking.attended_dt:
        flash("This attendee is not checked in.", "warning")
        return _back(slot.activity_id, slot)
    _erase_check_in(booking)
    _log(f"Check-in undone for the session of {slot.starts_at:%Y-%m-%d %H:%M}"
         + (f", passport {booking.passport.pass_code}." if booking.passport else "."))
    db.session.commit()
    flash("Check-in undone.", "success")
    return _back(slot.activity_id, slot)


# ---------------------------------------------------------------------------
# Public shop page
# ---------------------------------------------------------------------------

def session_choices(activity_id):
    """The shop page's session cards. Full sessions are shown but can't be picked."""
    options = []
    for slot in get_available_slots(activity_id):
        label = format_slot_label(slot, include_place=False)
        left = slot.seats_left
        options.append({
            "value": str(slot.id), "title": label[:1].upper() + label[1:],
            "description": format_slot_place(slot), "disabled": slot.is_full,
            "meta": "Complet" if slot.is_full else f"{left} {'place restante' if left == 1 else 'places restantes'}",
        })
    options.append({"value": "", "title": "Décider plus tard", "description": "Je choisirai depuis mon passeport"})
    return options


@sessions_bp.route("/shop/activity/<int:activity_id>/my-link", methods=["POST"])
def send_my_link(activity_id):
    """"Vous avez déjà un passeport?": emails the passport again, to its own address only.

    The answer is the same whether or not the address is known, so this page can't be used to
    find out who is registered. One email per address every few minutes, so it can't be used
    to flood someone either.
    """
    activity = db.session.get(Activity, activity_id)
    if (get_setting("SHOP_ENABLED", "False") != "True" or not activity or activity.status != "active"
            or not activity.show_in_shop):
        return redirect(url_for("shop"))

    address = (request.form.get("email") or "").strip().lower()
    if "@" not in address:
        flash("Entrez votre adresse courriel.", "error")
        return redirect(url_for("shop_activity", activity_id=activity_id))

    # One conditional UPDATE is the whole limit: of many requests at once, a single one wins.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    same = db.aliased(User)
    won = User.query.filter(
        db.func.lower(User.email) == address,
        User.id.in_(db.select(Passport.user_id).where(Passport.activity_id == activity_id)),
        ~db.select(same.id).where(
            db.func.lower(same.email) == address,
            same.link_sent_dt >= now - timedelta(minutes=LINK_EMAIL_PAUSE_MINUTES)).exists(),
    ).update({"link_sent_dt": now}, synchronize_session=False)
    db.session.commit()
    if won:
        has_upcoming = db.session.query(SlotBooking.id).join(
            ActivitySlot, ActivitySlot.id == SlotBooking.slot_id).filter(
            SlotBooking.passport_id == Passport.id, SlotBooking.status.in_(LIVE),
            ActivitySlot.starts_at >= local_now()).exists()
        passports = Passport.query.join(User, User.id == Passport.user_id).filter(
            Passport.activity_id == activity_id, db.func.lower(User.email) == address,
            User.email_opt_out.is_(False), db.or_(Passport.uses_remaining > 0, has_upcoming),
        ).order_by(Passport.created_dt.desc()).limit(5).all()
        if passports:
            notify_pass_event_bulk(current_app._get_current_object(), event_type="pass_created", passports=passports)

    flash("Si un passeport existe à cette adresse, vous recevrez votre lien dans quelques minutes.", "success")
    return redirect(url_for("shop_activity", activity_id=activity_id))
