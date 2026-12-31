"""
Email Template Defaults Manager
This module handles loading and providing default email templates for new activities.
"""

import json
import os

# The pay-first signup email when the person picked a session: that seat is already held, so the
# standard "almost reserved" would be wrong. Kept out of email_defaults.json because a new
# activity stores a copy of every entry in that file.
SIGNUP_PLACE_HELD = {
    "subject": "{{ activity_name }} : votre place est réservée, il reste le paiement",
    "title": "Votre place est réservée",
    "admin_message": "<p>Bonjour <strong>{{ user_name }}</strong>,</p><p>Merci pour votre inscription à <strong>{{ activity_name }}</strong>! Votre place est réservée. Il reste à activer votre passeport par virement Interac (détails ci-dessous). Vous recevrez votre passeport numérique par courriel dès sa réception.</p><p>À bientôt,<br><strong>L'équipe {{ organization_name }}</strong></p>",
}


def apply_place_held_text(context, standard):
    """Swap in SIGNUP_PLACE_HELD, field by field, only where the text is still the standard one:
    activities store a copy of the defaults, and an organizer's own words are never replaced."""
    for field, text in SIGNUP_PLACE_HELD.items():
        if (context.get(field) or "").split() == (standard.get(field) or "").split():
            context[field] = text


def get_default_email_templates():
    """
    Load default email templates from the config file.
    
    Returns:
        dict: Dictionary containing default email templates for all types
    """
    config_path = os.path.join(os.path.dirname(__file__), 'config', 'email_defaults.json')
    
    # If config file doesn't exist, return minimal defaults
    if not os.path.exists(config_path):
        return {
            'newPass': {
                'subject': 'Your Digital Pass is Ready!',
                'title': 'Welcome!',
                'admin_message': '<p>Your digital pass has been created.</p><p>Thank you!</p>',
                'cta_text': 'View Pass',
                'cta_url': 'https://minipass.me/my-passes'
            },
            'paymentReceived': {
                'subject': 'Payment Received',
                'title': 'Payment Confirmed',
                'admin_message': '<p>We have received your payment.</p><p>Thank you!</p>'
            },
            'latePayment': {
                'subject': 'Payment Reminder',
                'title': 'Payment Reminder',
                'admin_message': '<p>You have a pending payment.</p><p>Thank you!</p>'
            },
            'signup': {
                'subject': 'Registration Confirmed',
                'title': 'Welcome!',
                'admin_message': '<p>Your registration is confirmed.</p><p>Thank you!</p>'
            },
            'signup_payment_first': {
                'subject': 'Registration Confirmed - Payment Instructions',
                'title': 'Registration Confirmed',
                'admin_message': '<p>Your registration is confirmed. Please complete payment.</p><p>Thank you!</p>'
            },
            'redeemPass': {
                'subject': 'Pass Redeemed',
                'title': 'Enjoy!',
                'admin_message': '<p>Your pass has been redeemed.</p><p>Thank you!</p>'
            },
            'survey_invitation': {
                'subject': 'We Value Your Feedback',
                'title': 'Share Your Experience',
                'admin_message': '<p>Please share your feedback.</p><p>Thank you!</p>',
                'cta_text': 'Take Survey',
                'cta_url': '{survey_url}'
            }
        }
    
    # Load from config file
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Error loading email defaults: {e}")
        # Return the minimal defaults if there's an error
        return get_default_email_templates.__defaults__[0] if hasattr(get_default_email_templates, '__defaults__') else {}

