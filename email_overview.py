"""The "All emails" page of an activity: every email it sends, when it goes out, and the text
it carries today (the activity's own wording where it was changed, else the default).

Pure logic, no request or database access, so it is tested without the app:
see test/test_email_overview.py.
"""
import html
import re

from utils_email_text import render_email_text

# What minipass fills in, shown in [brackets]. In French: the text around it is French.
PLACEHOLDERS = {
    "user_name": "[nom]", "user_email": "[courriel]", "user_phone": "[téléphone]",
    "activity_name": "[activité]", "activity_location": "[adresse]",
    "organization_name": "[organisation]", "amount": "[montant]", "amount_display": "[montant]",
    "requested_amount": "[montant]", "credits_remaining": "[nombre]",
    "event_date": "[date]", "event_time": "[heure]",
    # Unpaid, with a payment address: every optional sentence shows.
    "is_paid": False, "payment_email": "[courriel Interac]",
    "pass_code": "[code du passeport]", "pass_url": "[lien du passeport]",
    "signup_code": "[code d'inscription]", "session_count": "[nombre]", "sessions": [],
    "session_date": "[date de la séance]", "session_time": "[heure]",
    "session_place": "[lieu]", "session_old_place": "[ancien lieu]",
    "cancel_before": "[limite]", "cancel_hours": "[heures]",
    "session_refunded": True, "session_late": False,
}

# Admin names, the same as on the Email Templates page.
NAMES = {
    "signup": "Signup Confirmation",
    "signup_payment_first": "Signup Confirmation (Pay First)",
    "newPass": "New Pass Created",
    "paymentReceived": "Payment Received",
    "latePayment": "Late Payment Reminder",
    "redeemPass": "Pass Redeemed",
    "sessionBooked": "Session Booked",
    "sessionReminder": "Session Reminder",
    "sessionMoved": "Session Place Changed",
    "sessionCancelled": "Session Cancelled",
    "survey_invitation": "Survey Invitation",
}

WHEN = {
    "signup": "Someone signs up online. You approve signups first on this activity.",
    "signup_payment_first": "Someone signs up online. People pay first on this activity: "
                            "the email gives the Interac details.",
    "newPass": "A passport is created: by you, when you approve a signup, or when the payment "
               "arrives on a pay-first activity.",
    "paymentReceived": "An unpaid passport becomes paid: you mark it paid, or the Interac robot "
                       "finds the transfer.",
    "latePayment": "Once a day, for passports still unpaid {days} days after they were created, "
                   "at most once every {days} days. Also when you click Send reminder.",
    "redeemPass": "The attendee is checked in: QR scan, Redeem on the passport, or Check in "
                  "on a session.",
    "sessionBooked": "The attendee books a session from their passport, or you add them to a session.",
    "sessionReminder": "The day before the session, from 8:00. Only for bookings made before 8:00 "
                       "that day and not checked in yet.",
    "sessionMoved": "You change the place or terrain of a booked session and leave "
                    "\"Email the attendees\" on. Not sent to people already checked in.",
    "sessionCancelled": "A booking is cancelled. The sentence in the text depends on the case, "
                        "below.",
    "survey_invitation": "You send a survey: to everyone with a passport for this activity, or "
                         "to one passport type.",
}

ORGANIZER_EMAILS = [
    ("Session full", "The last spot of a session was just taken."),
    ("Cancellation", "An attendee cancelled their booking. Says how many spots are open."),
    ("Session not full", "Once per session, under 24 hours before, if spots are still open. "
                         "Between 8:00 and 20:00 only."),
]

FIELDS = ("subject", "title", "admin_message", "cta_text")


def html_to_text(value):
    """The email's text as a person reads it: paragraphs and line breaks kept, tags dropped."""
    text = re.sub(r"(?i)<br\s*/?>", "\n", value or "")
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _same(a, b):
    return " ".join((a or "").split()) == " ".join((b or "").split())


def _effective(custom, default, consolidate):
    """The stored fields this email sends: the activity's where set, else the default's."""
    return {
        "subject": custom.get("subject") or default.get("subject", ""),
        "title": custom.get("title") or default.get("title", ""),
        "admin_message": consolidate(custom) or consolidate(default),
        "cta_text": custom.get("cta_text") or default.get("cta_text", ""),
    }


def email_overview(activity, defaults, *, consolidate, session_note, cancel_hours, reminder_days):
    """Sections of emails for one activity, ready for templates/email_overview.html.

    defaults: get_default_email_templates(). consolidate: utils.consolidate_admin_message.
    session_note: utils.session_note, so the sentences shown are the ones the emails use.
    """
    signup = "signup_payment_first" if getattr(activity, "workflow_type", "") == "payment_first" else "signup"
    groups = [("Signup and passport", "Sent to attendees, in French.",
               [signup, "newPass", "paymentReceived", "latePayment", "redeemPass"])]
    if getattr(activity, "uses_scheduling", False):
        groups.append(("Sessions", "Sent to attendees, in French.",
                       ["sessionBooked", "sessionReminder", "sessionMoved", "sessionCancelled"]))
    groups.append(("Survey", "Sent to attendees, in French.", ["survey_invitation"]))

    stored = activity.email_templates or {}
    sections = []
    for title, lead, kinds in groups:
        emails = []
        for kind in kinds:
            default = defaults.get(kind, {})
            custom = stored.get(kind) or {}
            mine = _effective(custom, default, consolidate)
            base = _effective({}, default, consolidate)
            context = dict(PLACEHOLDERS)
            context["session_note"] = (
                "[une phrase selon le cas]" if kind == "sessionCancelled"
                else session_note(kind, cancel_before="[limite]"))
            cases = []
            if kind == "sessionCancelled":
                cases = [
                    ("The attendee cancels in time, or you cancel the session or remove them",
                     session_note(kind, refunded=True)),
                    (f"The attendee cancels less than {cancel_hours} hours before",
                     session_note(kind, late=True)),
                    ("An unpaid spot is freed (only with \"Free unpaid spots\" on)",
                     session_note(kind, unpaid=True)),
                ]
            when = WHEN[kind].format(days=reminder_days)
            if (kind == "signup_payment_first" and getattr(activity, "uses_scheduling", False)
                    and _same(mine["title"], base["title"])):
                # utils_email_defaults.apply_place_held_text()
                when += (" When they picked a session, the standard text says "
                         "« Votre place est réservée » instead.")
            emails.append({
                "kind": kind,
                "name": NAMES[kind],
                "when": when,
                "changed": any(not _same(mine[f], base[f]) for f in FIELDS),
                "subject": render_email_text(mine["subject"], context),
                "title": render_email_text(mine["title"], context),
                "text": html_to_text(render_email_text(mine["admin_message"], context)),
                "button": mine["cta_text"],
                "cases": cases,
                "reason_note": kind == "sessionCancelled",
            })
        sections.append({"title": title, "lead": lead, "emails": emails})
    return sections
