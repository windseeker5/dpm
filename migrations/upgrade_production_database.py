#!/usr/bin/env python3
"""
MASTER PRODUCTION DATABASE UPGRADE SCRIPT
Upgrades production database from survey_system_2025 version to latest version.

This script combines ALL necessary upgrades:
1. Schema changes (add location fields)
2. Data backfills (financial records)
3. Foreign key fixes (redemption CASCADE)
4. Survey template additions/updates (French survey - always latest version)
5. Email template fixes
6. Verification
7. Flask migration tracking (flask db stamp head)

SAFE to run multiple times - checks what's already done and skips it.
"""

import sqlite3
import sys
import os
import json
import hashlib
import re
from datetime import datetime, timezone

# Add parent directory to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Database path
DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'instance', 'minipass.db')

# Color codes for terminal output
class Colors:
    RESET = '\033[0m'
    BOLD = '\033[1m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    BLUE = '\033[94m'

def log(emoji, message, color=None):
    """Print timestamped log message with optional color"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if color:
        print(f"{color}{emoji} [{timestamp}] {message}{Colors.RESET}")
    else:
        print(f"{emoji} [{timestamp}] {message}")

def separator(char="="):
    """Print separator line"""
    print(char * 70)

def check_column_exists(cursor, table, column):
    """Check if a column exists in a table"""
    cursor.execute(f"PRAGMA table_info({table})")
    columns = [row[1] for row in cursor.fetchall()]
    return column in columns

def check_table_exists(cursor, table):
    """Check if a table exists"""
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cursor.fetchone() is not None

# ============================================================================
# TASK 1: Add Location Fields to Activity Table
# ============================================================================
def task1_add_location_fields(cursor):
    """Add location fields to Activity table"""
    log("📍", "TASK 1: Adding location fields to Activity table", Colors.BLUE)

    fields = [
        ('location_address_raw', 'TEXT'),
        ('location_address_formatted', 'TEXT'),
        ('location_coordinates', 'VARCHAR(100)')
    ]

    added = 0
    skipped = 0

    for field_name, field_type in fields:
        if check_column_exists(cursor, 'activity', field_name):
            log("⏭️ ", f"  Column '{field_name}' already exists", Colors.YELLOW)
            skipped += 1
        else:
            try:
                cursor.execute(f"ALTER TABLE activity ADD COLUMN {field_name} {field_type}")
                log("✅", f"  Added column '{field_name}'", Colors.GREEN)
                added += 1
            except sqlite3.OperationalError as e:
                log("❌", f"  Failed to add '{field_name}': {e}", Colors.RED)
                raise

    log("📊", f"  Summary: {added} added, {skipped} already existed")
    return True

# ============================================================================
# TASK 2: Backfill Financial Records
# ============================================================================
def task2_backfill_financial_records(cursor):
    """Backfill created_by for existing income and expense records"""
    log("💰", "TASK 2: Backfilling financial records", Colors.BLUE)

    total_updated = 0

    for table in ['income', 'expense']:
        if not check_table_exists(cursor, table):
            log("⏭️ ", f"  Table '{table}' doesn't exist, skipping", Colors.YELLOW)
            continue

        if not check_column_exists(cursor, table, 'created_by'):
            log("⏭️ ", f"  Column 'created_by' doesn't exist in {table}, skipping", Colors.YELLOW)
            continue

        try:
            cursor.execute(f"UPDATE {table} SET created_by = 'legacy' WHERE created_by IS NULL OR created_by = ''")
            updated = cursor.rowcount
            log("✅", f"  Updated {updated} {table} record(s)", Colors.GREEN)
            total_updated += updated
        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to update {table}: {e}", Colors.RED)
            raise

    log("📊", f"  Summary: {total_updated} total records backfilled")
    return True

# ============================================================================
# TASK 3: Fix Redemption CASCADE DELETE
# ============================================================================
def task3_fix_redemption_cascade(cursor):
    """Add CASCADE DELETE to redemption.passport_id foreign key"""
    log("🔗", "TASK 3: Fixing redemption CASCADE DELETE", Colors.BLUE)

    # Check if redemption table exists
    if not check_table_exists(cursor, 'redemption'):
        log("⏭️ ", "  Redemption table doesn't exist, skipping", Colors.YELLOW)
        return True

    # Check current foreign key constraint
    cursor.execute("PRAGMA foreign_key_list(redemption)")
    fk_info = cursor.fetchall()

    if fk_info:
        # Check if already has CASCADE
        for fk in fk_info:
            if 'CASCADE' in str(fk):
                log("⏭️ ", "  CASCADE DELETE already configured", Colors.YELLOW)
                return True

    log("🔄", "  Recreating redemption table with CASCADE DELETE")

    try:
        # Disable foreign keys temporarily
        cursor.execute("PRAGMA foreign_keys = OFF")

        # Create new table with CASCADE
        cursor.execute("""
            CREATE TABLE redemption_new (
                id INTEGER NOT NULL,
                passport_id INTEGER NOT NULL,
                date_used DATETIME,
                redeemed_by VARCHAR(100),
                PRIMARY KEY (id),
                FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE CASCADE
            )
        """)

        # Copy data
        cursor.execute("""
            INSERT INTO redemption_new (id, passport_id, date_used, redeemed_by)
            SELECT id, passport_id, date_used, redeemed_by
            FROM redemption
        """)

        rows_copied = cursor.rowcount

        # Drop old table
        cursor.execute("DROP TABLE redemption")

        # Rename new table
        cursor.execute("ALTER TABLE redemption_new RENAME TO redemption")

        # Re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")

        log("✅", f"  Redemption table recreated with CASCADE DELETE ({rows_copied} rows preserved)", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to fix redemption CASCADE: {e}", Colors.RED)
        # Try to re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")
        raise

# ============================================================================
# TASK 4: Add French Survey Template
# ============================================================================
def task4_add_french_survey(cursor):
    """Add French survey template if it doesn't exist"""
    log("📋", "TASK 4: Adding French survey template", Colors.BLUE)

    # Check if survey_template table exists
    if not check_table_exists(cursor, 'survey_template'):
        log("⏭️ ", "  survey_template table doesn't exist, skipping", Colors.YELLOW)
        return True

    # Check if French survey already exists
    cursor.execute("SELECT id FROM survey_template WHERE name = ?",
                   ("Sondage d'Activité - Simple (questions)",))
    existing = cursor.fetchone()

    # Define the French survey template
    questions = {
        "questions": [
            {
                "id": 1,
                "question": "Comment évaluez-vous votre satisfaction globale concernant cette activité?",
                "type": "rating",
                "required": True,
                "min_rating": 1,
                "max_rating": 5,
                "labels": {
                    "1": "Très insatisfait",
                    "2": "Insatisfait",
                    "3": "Neutre",
                    "4": "Satisfait",
                    "5": "Très satisfait"
                }
            },
            {
                "id": 2,
                "question": "Le prix demandé pour cette activité est-il justifié?",
                "type": "multiple_choice",
                "required": True,
                "options": ["Trop cher", "Un peu cher", "Juste", "Bon rapport qualité-prix", "Excellent rapport qualité-prix"]
            },
            {
                "id": 3,
                "question": "Recommanderiez-vous cette activité à un ami?",
                "type": "multiple_choice",
                "required": True,
                "options": ["Certainement", "Probablement", "Peut-être", "Probablement pas", "Certainement pas"]
            },
            {
                "id": 4,
                "question": "Comment évaluez-vous l'emplacement/les installations?",
                "type": "multiple_choice",
                "required": False,
                "options": ["Excellent", "Très bien", "Bien", "Moyen", "Insuffisant"]
            },
            {
                "id": 5,
                "question": "L'horaire de l'activité vous convenait-il?",
                "type": "multiple_choice",
                "required": False,
                "options": ["Parfaitement", "Bien", "Acceptable", "Peu pratique", "Très peu pratique"]
            },
            {
                "id": 6,
                "question": "Qu'avez-vous le plus apprécié de cette activité?",
                "type": "open_ended",
                "required": False,
                "max_length": 300
            },
            {
                "id": 7,
                "question": "Qu'est-ce qui pourrait être amélioré?",
                "type": "open_ended",
                "required": False,
                "max_length": 300
            },
            {
                "id": 8,
                "question": "Souhaiteriez-vous participer à nouveau à une activité similaire?",
                "type": "multiple_choice",
                "required": True,
                "options": ["Oui, certainement", "Oui, probablement", "Peut-être", "Probablement pas", "Non"]
            }
        ]
    }

    try:
        if existing:
            # Update existing template with NEW version
            template_id = existing[0]
            cursor.execute("""
                UPDATE survey_template
                SET description = ?,
                    questions = ?,
                    status = 'active'
                WHERE id = ?
            """, (
                "Sondage simple en français pour recueillir les retours après une activité ponctuelle (tournoi de golf, événement sportif, etc.). Temps de réponse: ~2 minutes.",
                json.dumps(questions),
                template_id
            ))

            log("✅", f"  French survey template UPDATED to new version (ID: {template_id}, 8 questions)", Colors.GREEN)
        else:
            # Insert new template
            cursor.execute("""
                INSERT INTO survey_template (name, description, questions, created_by, created_dt, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                "Sondage d'Activité - Simple (questions)",
                "Sondage simple en français pour recueillir les retours après une activité ponctuelle (tournoi de golf, événement sportif, etc.). Temps de réponse: ~2 minutes.",
                json.dumps(questions),
                1,  # System admin
                datetime.now(timezone.utc).isoformat(),
                "active"
            ))

            log("✅", "  French survey template CREATED (8 questions)", Colors.GREEN)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to update/add French survey: {e}", Colors.RED)
        raise

# ============================================================================
# TASK 5: Fix Email Template Jinja2 Variables
# ============================================================================
def task5_fix_email_templates(cursor):
    """Fix hardcoded values in email templates with Jinja2 variables"""
    log("✉️ ", "TASK 5: Fixing email template Jinja2 variables", Colors.BLUE)

    # Check if activity table exists and has email_templates column
    if not check_table_exists(cursor, 'activity'):
        log("⏭️ ", "  Activity table doesn't exist, skipping", Colors.YELLOW)
        return True

    if not check_column_exists(cursor, 'activity', 'email_templates'):
        log("⏭️ ", "  email_templates column doesn't exist, skipping", Colors.YELLOW)
        return True

    # Get all activities with email templates
    cursor.execute("SELECT id, name, email_templates FROM activity WHERE email_templates IS NOT NULL")
    activities = cursor.fetchall()

    if not activities:
        log("⏭️ ", "  No activities with email templates found", Colors.YELLOW)
        return True

    updated = 0
    skipped = 0

    default_intro = '<p>Bonjour,</p><p>Nous aimerions connaître votre expérience récente avec nous pour l\'activité <strong>{{ activity_name }}</strong>!</p><p>Cela ne prendra que quelques minutes - seulement <strong>{{ question_count }}</strong> questions rapides.</p>'

    for activity_id, activity_name, email_templates_json in activities:
        try:
            templates = json.loads(email_templates_json) if email_templates_json else {}

            if 'survey_invitation' not in templates:
                skipped += 1
                continue

            survey_template = templates['survey_invitation']
            intro_text = survey_template.get('intro_text', '')

            # Check if already has Jinja2 variables
            if intro_text and '{{' in intro_text and '}}' in intro_text:
                skipped += 1
                continue

            # Update with Jinja2 variables
            survey_template['intro_text'] = default_intro
            templates['survey_invitation'] = survey_template

            # Save back to database
            cursor.execute(
                "UPDATE activity SET email_templates = ? WHERE id = ?",
                (json.dumps(templates), activity_id)
            )
            updated += 1

        except (json.JSONDecodeError, KeyError) as e:
            log("⚠️ ", f"  Skipped activity {activity_id}: {e}", Colors.YELLOW)
            continue

    log("✅", f"  Updated {updated} email template(s), skipped {skipped}", Colors.GREEN)
    return True

# ============================================================================
# TASK 6: Verify Database Schema
# ============================================================================
def task6_verify_schema(cursor):
    """Verify that all expected changes were applied"""
    log("🔍", "TASK 6: Verifying database schema", Colors.BLUE)

    checks = [
        ('admin', 'first_name', 'Admin names'),
        ('admin', 'last_name', 'Admin names'),
        ('admin', 'avatar_filename', 'Admin avatar'),
        ('activity', 'location_address_raw', 'Location fields'),
        ('activity', 'location_address_formatted', 'Location fields'),
        ('activity', 'location_coordinates', 'Location fields'),
        ('activity', 'offer_passport_renewal', 'Passport renewal setting'),
    ]

    all_good = True
    for table, column, description in checks:
        if check_table_exists(cursor, table):
            if check_column_exists(cursor, table, column):
                log("✅", f"  {description}: '{column}' exists", Colors.GREEN)
            else:
                log("❌", f"  {description}: '{column}' MISSING", Colors.RED)
                all_good = False
        else:
            log("⚠️ ", f"  Table '{table}' doesn't exist", Colors.YELLOW)

    # Check survey template
    if check_table_exists(cursor, 'survey_template'):
        cursor.execute("SELECT COUNT(*) FROM survey_template WHERE name LIKE 'Sondage%'")
        count = cursor.fetchone()[0]
        if count > 0:
            log("✅", f"  French survey template: {count} found", Colors.GREEN)
        else:
            log("⚠️ ", "  French survey template: not found", Colors.YELLOW)

    return all_good

# ============================================================================
# TASK 7: Add email_received_date to ebank_payment table
# ============================================================================
def task7_add_email_received_date(cursor):
    """Add email_received_date column to ebank_payment table"""
    log("📅", "TASK 7: Adding email_received_date to ebank_payment table", Colors.BLUE)

    # Check if ebank_payment table exists
    if not check_table_exists(cursor, 'ebank_payment'):
        log("⏭️ ", "  ebank_payment table doesn't exist, skipping", Colors.YELLOW)
        return True

    # Check if column already exists
    if check_column_exists(cursor, 'ebank_payment', 'email_received_date'):
        log("⏭️ ", "  Column 'email_received_date' already exists", Colors.YELLOW)
        return True

    try:
        # Add the new column
        cursor.execute("ALTER TABLE ebank_payment ADD COLUMN email_received_date DATETIME")
        log("✅", "  Added column 'email_received_date' to ebank_payment", Colors.GREEN)

        # Check how many existing records don't have this date
        cursor.execute("SELECT COUNT(*) FROM ebank_payment WHERE email_received_date IS NULL")
        null_count = cursor.fetchone()[0]

        if null_count > 0:
            log("ℹ️ ", f"  {null_count} existing payment(s) will have NULL email_received_date (bot run date only)", Colors.BLUE)
            log("ℹ️ ", "  Future payments will have actual email received dates", Colors.BLUE)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add email_received_date column: {e}", Colors.RED)
        raise

# ============================================================================
# TASK 8: Fix ReminderLog CASCADE DELETE
# ============================================================================
def task8_fix_reminderlog_cascade(cursor):
    """Migrate reminder_log from old pass_id to passport_id with CASCADE DELETE"""
    log("🔗", "TASK 8: Fixing reminder_log CASCADE DELETE", Colors.BLUE)

    # Check if reminder_log table exists
    if not check_table_exists(cursor, 'reminder_log'):
        log("⏭️ ", "  reminder_log table doesn't exist, skipping", Colors.YELLOW)
        return True

    # Get current table schema to check what columns exist
    cursor.execute("PRAGMA table_info(reminder_log)")
    columns_info = cursor.fetchall()
    column_names = [col[1] for col in columns_info]

    # Check if we have old pass_id or new passport_id
    has_pass_id = 'pass_id' in column_names
    has_passport_id = 'passport_id' in column_names

    if not has_pass_id and not has_passport_id:
        log("⏭️ ", "  reminder_log table has neither pass_id nor passport_id, skipping", Colors.YELLOW)
        return True

    # Check current foreign key constraint
    cursor.execute("PRAGMA foreign_key_list(reminder_log)")
    fk_info = cursor.fetchall()

    # If already has passport_id with CASCADE, we're done
    if has_passport_id and fk_info:
        for fk in fk_info:
            # fk format: (id, seq, table, from, to, on_update, on_delete, match)
            if len(fk) >= 7 and fk[2] == 'passport' and 'CASCADE' in str(fk[6]):
                log("⏭️ ", "  CASCADE DELETE already configured with passport_id", Colors.YELLOW)
                return True

    # Need to migrate from pass_id to passport_id or fix CASCADE
    if has_pass_id:
        log("🔄", "  Migrating from old 'pass_id' to 'passport_id' with CASCADE DELETE")
    else:
        log("🔄", "  Recreating reminder_log table with CASCADE DELETE")

    try:
        # Disable foreign keys temporarily
        cursor.execute("PRAGMA foreign_keys = OFF")

        # Create new table with passport_id and CASCADE (matching Flask migration format)
        cursor.execute("""CREATE TABLE IF NOT EXISTS "reminder_log_new" (
    id INTEGER NOT NULL PRIMARY KEY,
    passport_id INTEGER NOT NULL,
    reminder_sent_at DATETIME,
    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE CASCADE
)""")

        # Copy data - handle both old pass_id and new passport_id column names
        if has_pass_id:
            # Migrate from old pass_id to new passport_id
            cursor.execute("""
                INSERT INTO reminder_log_new (id, passport_id, reminder_sent_at)
                SELECT id, pass_id, reminder_sent_at
                FROM reminder_log
            """)
        else:
            # Already has passport_id, just copy
            cursor.execute("""
                INSERT INTO reminder_log_new (id, passport_id, reminder_sent_at)
                SELECT id, passport_id, reminder_sent_at
                FROM reminder_log
            """)

        rows_copied = cursor.rowcount

        # Drop old table
        cursor.execute("DROP TABLE reminder_log")

        # Rename new table
        cursor.execute("ALTER TABLE reminder_log_new RENAME TO reminder_log")

        # Re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")

        if has_pass_id:
            log("✅", f"  reminder_log migrated: pass_id → passport_id with CASCADE DELETE ({rows_copied} rows preserved)", Colors.GREEN)
        else:
            log("✅", f"  reminder_log recreated with CASCADE DELETE ({rows_copied} rows preserved)", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to fix reminder_log CASCADE: {e}", Colors.RED)
        # Try to re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")
        raise

# ============================================================================
# TASK 9: Fix Passport Deletion FK Constraints (SET NULL)
# ============================================================================
def task9_fix_passport_deletion_fks(cursor):
    """Add ON DELETE SET NULL to passport_id foreign keys in signup, ebank_payment, and survey_response"""
    log("🔗", "TASK 9: Fixing passport deletion FK constraints (SET NULL)", Colors.BLUE)

    tables_to_fix = [
        {
            'name': 'signup',
            'fk_column': 'passport_id',
            'columns': 'id, user_id, activity_id, subject, description, form_url, form_data, signed_up_at, paid, paid_at, passport_id, status, passport_type_id',
            'schema': """
                CREATE TABLE signup_new (
                    id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    activity_id INTEGER NOT NULL,
                    subject VARCHAR(200),
                    description TEXT,
                    form_url VARCHAR(500),
                    form_data TEXT,
                    signed_up_at DATETIME,
                    paid BOOLEAN,
                    paid_at DATETIME,
                    passport_id INTEGER,
                    status VARCHAR(50),
                    passport_type_id INTEGER,
                    PRIMARY KEY (id),
                    FOREIGN KEY(activity_id) REFERENCES activity (id),
                    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL,
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(passport_type_id) REFERENCES passport_type (id)
                )
            """,
            'indexes': [
                "CREATE INDEX ix_signup_status ON signup (status)"
            ]
        },
        {
            'name': 'ebank_payment',
            'fk_column': 'matched_pass_id',
            'columns': 'id, timestamp, from_email, subject, bank_info_name, bank_info_amt, matched_pass_id, matched_name, matched_amt, name_score, result, mark_as_paid, note, email_received_date',
            'schema': """
                CREATE TABLE ebank_payment_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    timestamp DATETIME,
                    from_email VARCHAR(150),
                    subject TEXT,
                    bank_info_name VARCHAR(100),
                    bank_info_amt FLOAT,
                    matched_pass_id INTEGER,
                    matched_name VARCHAR(100),
                    matched_amt FLOAT,
                    name_score INTEGER,
                    result VARCHAR(50),
                    mark_as_paid BOOLEAN,
                    note TEXT,
                    email_received_date DATETIME,
                    FOREIGN KEY(matched_pass_id) REFERENCES passport (id) ON DELETE SET NULL
                )
            """,
            'indexes': []
        },
        {
            'name': 'survey_response',
            'fk_column': 'passport_id',
            'columns': 'id, survey_id, user_id, passport_id, response_token, responses, completed, completed_dt, started_dt, invited_dt, created_dt, ip_address, user_agent',
            'schema': """
                CREATE TABLE survey_response_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    survey_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    passport_id INTEGER,
                    response_token VARCHAR(32) NOT NULL UNIQUE,
                    responses TEXT,
                    completed BOOLEAN,
                    completed_dt DATETIME,
                    started_dt DATETIME,
                    invited_dt DATETIME,
                    created_dt DATETIME,
                    ip_address VARCHAR(45),
                    user_agent TEXT,
                    FOREIGN KEY(survey_id) REFERENCES survey (id),
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL
                )
            """,
            'indexes': [
                "CREATE INDEX ix_survey_response_token ON survey_response (response_token)",
                "CREATE INDEX ix_survey_response_survey ON survey_response (survey_id)"
            ]
        }
    ]

    total_fixed = 0
    total_skipped = 0

    for table_config in tables_to_fix:
        table_name = table_config['name']
        fk_column = table_config['fk_column']

        # Check if table exists
        if not check_table_exists(cursor, table_name):
            log("⏭️ ", f"  Table '{table_name}' doesn't exist, skipping", Colors.YELLOW)
            total_skipped += 1
            continue

        # Check current foreign key constraint
        cursor.execute(f"PRAGMA foreign_key_list({table_name})")
        fk_info = cursor.fetchall()

        # Check if already has ON DELETE SET NULL for passport_id
        already_fixed = False
        for fk in fk_info:
            # fk format: (id, seq, table, from, to, on_update, on_delete, match)
            if len(fk) >= 7 and fk[3] == fk_column and 'SET NULL' in str(fk[6]):
                already_fixed = True
                break

        if already_fixed:
            log("⏭️ ", f"  {table_name}.{fk_column}: ON DELETE SET NULL already configured", Colors.YELLOW)
            total_skipped += 1
            continue

        log("🔄", f"  Recreating {table_name} table with ON DELETE SET NULL")

        try:
            # Disable foreign keys temporarily
            cursor.execute("PRAGMA foreign_keys = OFF")

            # Create new table with ON DELETE SET NULL
            cursor.execute(table_config['schema'])

            # Copy data with explicit column names to preserve order
            columns = table_config['columns']
            cursor.execute(f"INSERT INTO {table_name}_new ({columns}) SELECT {columns} FROM {table_name}")
            rows_copied = cursor.rowcount

            # Drop old table
            cursor.execute(f"DROP TABLE {table_name}")

            # Rename new table
            cursor.execute(f"ALTER TABLE {table_name}_new RENAME TO {table_name}")

            # Recreate indexes
            for index_sql in table_config['indexes']:
                cursor.execute(index_sql)

            # Re-enable foreign keys
            cursor.execute("PRAGMA foreign_keys = ON")

            log("✅", f"  {table_name} recreated with ON DELETE SET NULL ({rows_copied} rows preserved)", Colors.GREEN)
            total_fixed += 1

        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to fix {table_name}: {e}", Colors.RED)
            # Try to re-enable foreign keys
            cursor.execute("PRAGMA foreign_keys = ON")
            raise

    log("📊", f"  Summary: {total_fixed} table(s) fixed, {total_skipped} already configured")
    return True


def task10_fix_passport_type_deletion_fks(cursor):
    """Add ON DELETE SET NULL to passport_type_id foreign keys in signup, passport, and survey"""
    log("🔗", "TASK 10: Fixing passport_type deletion FK constraints (SET NULL)", Colors.BLUE)

    tables_to_fix = [
        {
            'name': 'signup',
            'fk_column': 'passport_type_id',
            'columns': 'id, user_id, activity_id, subject, description, form_url, form_data, signed_up_at, paid, paid_at, passport_id, status, passport_type_id',
            'schema': """
                CREATE TABLE signup_new (
                    id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    activity_id INTEGER NOT NULL,
                    subject VARCHAR(200),
                    description TEXT,
                    form_url VARCHAR(500),
                    form_data TEXT,
                    signed_up_at DATETIME,
                    paid BOOLEAN,
                    paid_at DATETIME,
                    passport_id INTEGER,
                    status VARCHAR(50),
                    passport_type_id INTEGER,
                    PRIMARY KEY (id),
                    FOREIGN KEY(activity_id) REFERENCES activity (id),
                    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL,
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(passport_type_id) REFERENCES passport_type (id) ON DELETE SET NULL
                )
            """,
            'indexes': [
                "CREATE INDEX ix_signup_status ON signup (status)"
            ]
        },
        {
            'name': 'passport',
            'fk_column': 'passport_type_id',
            'columns': 'id, pass_code, user_id, activity_id, sold_amt, uses_remaining, created_by, created_dt, paid, paid_date, marked_paid_by, notes, passport_type_id, passport_type_name',
            'schema': """
                CREATE TABLE passport_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    pass_code VARCHAR(16) UNIQUE NOT NULL,
                    user_id INTEGER NOT NULL,
                    activity_id INTEGER NOT NULL,
                    sold_amt FLOAT,
                    uses_remaining INTEGER,
                    created_by INTEGER,
                    created_dt DATETIME,
                    paid BOOLEAN,
                    paid_date DATETIME,
                    marked_paid_by VARCHAR(120),
                    notes TEXT,
                    passport_type_id INTEGER,
                    passport_type_name VARCHAR(100),
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(activity_id) REFERENCES activity (id),
                    FOREIGN KEY(passport_type_id) REFERENCES passport_type (id) ON DELETE SET NULL,
                    FOREIGN KEY(created_by) REFERENCES admin (id)
                )
            """,
            'indexes': [
                "CREATE INDEX ix_passport_pass_code ON passport (pass_code)"
            ]
        },
        {
            'name': 'survey',
            'fk_column': 'passport_type_id',
            'columns': 'id, activity_id, template_id, passport_type_id, name, description, survey_token, created_by, created_dt, status, email_sent, email_sent_dt',
            'schema': """
                CREATE TABLE survey_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    activity_id INTEGER NOT NULL,
                    template_id INTEGER NOT NULL,
                    passport_type_id INTEGER,
                    name VARCHAR(150) NOT NULL,
                    description TEXT,
                    survey_token VARCHAR(32) UNIQUE NOT NULL,
                    created_by INTEGER,
                    created_dt DATETIME,
                    status VARCHAR(50),
                    email_sent BOOLEAN,
                    email_sent_dt DATETIME,
                    FOREIGN KEY(activity_id) REFERENCES activity (id),
                    FOREIGN KEY(template_id) REFERENCES survey_template (id),
                    FOREIGN KEY(passport_type_id) REFERENCES passport_type (id) ON DELETE SET NULL,
                    FOREIGN KEY(created_by) REFERENCES admin (id)
                )
            """,
            'indexes': [
                "CREATE INDEX ix_survey_token ON survey (survey_token)"
            ]
        }
    ]

    total_fixed = 0
    total_skipped = 0

    for table_config in tables_to_fix:
        table_name = table_config['name']
        fk_column = table_config['fk_column']

        # Check if table exists
        if not check_table_exists(cursor, table_name):
            log("⏭️ ", f"  Table '{table_name}' doesn't exist, skipping", Colors.YELLOW)
            total_skipped += 1
            continue

        # Check current foreign key constraint
        cursor.execute(f"PRAGMA foreign_key_list({table_name})")
        fk_info = cursor.fetchall()

        # Check if already has ON DELETE SET NULL for passport_type_id
        already_fixed = False
        for fk in fk_info:
            # fk format: (id, seq, table, from, to, on_update, on_delete, match)
            if len(fk) >= 7 and fk[3] == fk_column and 'SET NULL' in str(fk[6]):
                already_fixed = True
                break

        if already_fixed:
            log("⏭️ ", f"  {table_name}.{fk_column}: ON DELETE SET NULL already configured", Colors.YELLOW)
            total_skipped += 1
            continue

        log("🔄", f"  Recreating {table_name} table with ON DELETE SET NULL")

        try:
            # Disable foreign keys temporarily
            cursor.execute("PRAGMA foreign_keys = OFF")

            # Create new table with ON DELETE SET NULL
            cursor.execute(table_config['schema'])

            # Copy data with explicit column names to preserve order
            columns = table_config['columns']
            cursor.execute(f"INSERT INTO {table_name}_new ({columns}) SELECT {columns} FROM {table_name}")
            rows_copied = cursor.rowcount

            # Drop old table
            cursor.execute(f"DROP TABLE {table_name}")

            # Rename new table
            cursor.execute(f"ALTER TABLE {table_name}_new RENAME TO {table_name}")

            # Recreate indexes
            for index_sql in table_config['indexes']:
                cursor.execute(index_sql)

            # Re-enable foreign keys
            cursor.execute("PRAGMA foreign_keys = ON")

            log("✅", f"  {table_name} recreated with ON DELETE SET NULL ({rows_copied} rows preserved)", Colors.GREEN)
            total_fixed += 1

        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to fix {table_name}: {e}", Colors.RED)
            # Try to re-enable foreign keys
            cursor.execute("PRAGMA foreign_keys = ON")
            raise

    log("📊", f"  Summary: {total_fixed} table(s) fixed, {total_skipped} already configured")
    return True


def task11_drop_old_pass_table(cursor):
    """Drop obsolete 'pass' table if it exists (replaced by 'passport')"""
    log("🗑️ ", "TASK 11: Removing obsolete 'pass' table", Colors.BLUE)

    # Check if old pass table exists
    if not check_table_exists(cursor, 'pass'):
        log("⏭️ ", "  Old 'pass' table doesn't exist, skipping", Colors.YELLOW)
        return True

    # Check if it's empty (safety check)
    cursor.execute("SELECT COUNT(*) FROM pass")
    count = cursor.fetchone()[0]

    if count > 0:
        log("⚠️ ", f"  WARNING: 'pass' table has {count} records - manual review needed", Colors.YELLOW)
        log("💡", "  Keeping table for safety - please manually review and migrate data", Colors.YELLOW)
        return True

    try:
        cursor.execute("DROP TABLE pass")
        log("✅", "  Obsolete 'pass' table removed (was empty)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to drop 'pass' table: {e}", Colors.RED)
        raise


def task12_fix_survey_deletion_fk(cursor):
    """Add ON DELETE CASCADE to survey_response.survey_id foreign key"""
    log("🔗", "TASK 12: Fixing survey deletion FK constraint (CASCADE)", Colors.BLUE)

    table_name = 'survey_response'
    fk_column = 'survey_id'

    # Check if table exists
    if not check_table_exists(cursor, table_name):
        log("⏭️ ", f"  Table '{table_name}' doesn't exist, skipping", Colors.YELLOW)
        return True

    # Check current foreign key constraint
    cursor.execute(f"PRAGMA foreign_key_list({table_name})")
    fk_info = cursor.fetchall()

    # Check if already has ON DELETE CASCADE for survey_id
    already_fixed = False
    for fk in fk_info:
        # fk format: (id, seq, table, from, to, on_update, on_delete, match)
        if len(fk) >= 7 and fk[3] == fk_column and 'CASCADE' in str(fk[6]):
            already_fixed = True
            break

    if already_fixed:
        log("⏭️ ", f"  {table_name}.{fk_column}: ON DELETE CASCADE already configured", Colors.YELLOW)
        return True

    log("🔄", f"  Recreating {table_name} table with ON DELETE CASCADE for {fk_column}")

    try:
        # Disable foreign keys temporarily
        cursor.execute("PRAGMA foreign_keys = OFF")

        # Create new table with ON DELETE CASCADE
        cursor.execute("""
            CREATE TABLE survey_response_new (
                id INTEGER NOT NULL PRIMARY KEY,
                survey_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                passport_id INTEGER,
                response_token VARCHAR(32) NOT NULL UNIQUE,
                responses TEXT,
                completed BOOLEAN,
                completed_dt DATETIME,
                started_dt DATETIME,
                invited_dt DATETIME,
                created_dt DATETIME,
                ip_address VARCHAR(45),
                user_agent TEXT,
                FOREIGN KEY(survey_id) REFERENCES survey (id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES user (id),
                FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL
            )
        """)

        # Copy data with explicit column names to preserve order
        columns = 'id, survey_id, user_id, passport_id, response_token, responses, completed, completed_dt, started_dt, invited_dt, created_dt, ip_address, user_agent'
        cursor.execute(f"INSERT INTO survey_response_new ({columns}) SELECT {columns} FROM survey_response")
        rows_copied = cursor.rowcount

        # Drop old table
        cursor.execute(f"DROP TABLE survey_response")

        # Rename new table
        cursor.execute(f"ALTER TABLE survey_response_new RENAME TO survey_response")

        # Recreate indexes
        cursor.execute("CREATE INDEX ix_survey_response_token ON survey_response (response_token)")
        cursor.execute("CREATE INDEX ix_survey_response_survey ON survey_response (survey_id)")

        # Re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")

        log("✅", f"  survey_response recreated with ON DELETE CASCADE ({rows_copied} rows preserved)", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to fix survey_response: {e}", Colors.RED)
        # Try to re-enable foreign keys
        cursor.execute("PRAGMA foreign_keys = ON")
        raise


# ============================================================================
# TASK 13: Add Payment Status Columns (Migration 0307966a5581)
# ============================================================================
def task13_add_payment_status_columns(cursor):
    """Add payment status tracking to income and expense tables"""
    log("💳", "TASK 13: Adding payment status columns", Colors.BLUE)

    added = 0
    skipped = 0

    # Expense table columns
    expense_columns = [
        ('payment_status', "VARCHAR(20) DEFAULT 'paid'"),
        ('payment_date', 'DATETIME'),
        ('due_date', 'DATETIME'),
        ('payment_method', 'VARCHAR(50)')
    ]

    if check_table_exists(cursor, 'expense'):
        for col_name, col_type in expense_columns:
            if check_column_exists(cursor, 'expense', col_name):
                log("⏭️ ", f"  expense.{col_name} already exists", Colors.YELLOW)
                skipped += 1
            else:
                try:
                    cursor.execute(f"ALTER TABLE expense ADD COLUMN {col_name} {col_type}")
                    log("✅", f"  Added expense.{col_name}", Colors.GREEN)
                    added += 1
                except sqlite3.OperationalError as e:
                    log("❌", f"  Failed to add expense.{col_name}: {e}", Colors.RED)
                    raise
    else:
        log("⏭️ ", "  expense table doesn't exist, skipping", Colors.YELLOW)

    # Income table columns
    income_columns = [
        ('payment_status', "VARCHAR(20) DEFAULT 'received'"),
        ('payment_date', 'DATETIME'),
        ('payment_method', 'VARCHAR(50)')
    ]

    if check_table_exists(cursor, 'income'):
        for col_name, col_type in income_columns:
            if check_column_exists(cursor, 'income', col_name):
                log("⏭️ ", f"  income.{col_name} already exists", Colors.YELLOW)
                skipped += 1
            else:
                try:
                    cursor.execute(f"ALTER TABLE income ADD COLUMN {col_name} {col_type}")
                    log("✅", f"  Added income.{col_name}", Colors.GREEN)
                    added += 1
                except sqlite3.OperationalError as e:
                    log("❌", f"  Failed to add income.{col_name}: {e}", Colors.RED)
                    raise
    else:
        log("⏭️ ", "  income table doesn't exist, skipping", Colors.YELLOW)

    log("📊", f"  Summary: {added} columns added, {skipped} already existed")
    return True


# ============================================================================
# TASK 14: Add Custom Payment Instructions Flag (Migration af5045ed1c22)
# ============================================================================
def task14_add_custom_payment_flag(cursor):
    """Add use_custom_payment_instructions to passport_type"""
    log("💰", "TASK 14: Adding custom payment instructions flag", Colors.BLUE)

    if not check_table_exists(cursor, 'passport_type'):
        log("⏭️ ", "  passport_type table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'passport_type', 'use_custom_payment_instructions'):
        log("⏭️ ", "  use_custom_payment_instructions already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("""
            ALTER TABLE passport_type
            ADD COLUMN use_custom_payment_instructions BOOLEAN DEFAULT 0
        """)
        log("✅", "  Added use_custom_payment_instructions column", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add column: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 15: Create Financial Views (Migrations a9e8d26b87b3 + 90c766ac9eed)
# ============================================================================
def task15_create_financial_views(cursor):
    """Create accounting-standard financial views (FIXED VERSION from migration 90c766ac9eed)"""
    log("📊", "TASK 15: Creating financial views", Colors.BLUE)

    # Drop old views if they exist
    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
        log("🔄", "  Dropped old views if they existed", Colors.BLUE)
    except:
        pass

    # Create detail view
    try:
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                p.notes as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                'Passport System' as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                NULL as customer,
                NULL as vendor,
                i.note as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id

            UNION ALL

            SELECT
                strftime('%Y-%m', e.date) as month,
                a.name as project,
                'Expense' as transaction_type,
                e.date as transaction_date,
                e.category as account,
                NULL as customer,
                NULL as vendor,
                e.description as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Created monthly_transactions_detail view", Colors.GREEN)
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create transactions detail view: {e}", Colors.RED)
        raise

    # Create summary view (FIXED VERSION from migration 90c766ac9eed)
    try:
        cursor.execute("""
            CREATE VIEW monthly_financial_summary AS
            WITH
            all_month_activity AS (
                SELECT DISTINCT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id
                FROM passport
                WHERE paid = 0

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'received'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'pending'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'paid'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'unpaid'
            ),
            monthly_passports_cash AS (
                SELECT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_cash
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                GROUP BY month, activity_id
            ),
            monthly_passports_ar AS (
                SELECT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_ar
                FROM passport
                WHERE paid = 0
                GROUP BY month, activity_id
            ),
            monthly_income_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_cash
                FROM income
                WHERE payment_status = 'received'
                GROUP BY month, activity_id
            ),
            monthly_income_ar AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_ar
                FROM income
                WHERE payment_status = 'pending'
                GROUP BY month, activity_id
            ),
            monthly_expenses_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as expenses_cash
                FROM expense
                WHERE payment_status = 'paid'
                GROUP BY month, activity_id
            ),
            monthly_expenses_ap AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as expenses_ap
                FROM expense
                WHERE payment_status = 'unpaid'
                GROUP BY month, activity_id
            )
            SELECT
                ma.month,
                ma.activity_id,
                a.name as account,

                COALESCE(pc.passport_sales_cash, 0) as passport_sales,
                COALESCE(ic.other_income_cash, 0) as other_income,
                COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) as cash_received,
                COALESCE(ec.expenses_cash, 0) as cash_paid,
                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) - COALESCE(ec.expenses_cash, 0)) as net_cash_flow,

                COALESCE(par.passport_sales_ar, 0) as passport_ar,
                COALESCE(iar.other_income_ar, 0) as other_income_ar,
                COALESCE(par.passport_sales_ar, 0) + COALESCE(iar.other_income_ar, 0) as accounts_receivable,
                COALESCE(eap.expenses_ap, 0) as accounts_payable,

                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                 COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) as total_revenue,
                (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0)) as total_expenses,
                ((COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                  COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) -
                 (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0))) as net_income

            FROM all_month_activity ma
            JOIN activity a ON ma.activity_id = a.id
            LEFT JOIN monthly_passports_cash pc ON ma.month = pc.month AND ma.activity_id = pc.activity_id
            LEFT JOIN monthly_passports_ar par ON ma.month = par.month AND ma.activity_id = par.activity_id
            LEFT JOIN monthly_income_cash ic ON ma.month = ic.month AND ma.activity_id = ic.activity_id
            LEFT JOIN monthly_income_ar iar ON ma.month = iar.month AND ma.activity_id = iar.activity_id
            LEFT JOIN monthly_expenses_cash ec ON ma.month = ec.month AND ma.activity_id = ec.activity_id
            LEFT JOIN monthly_expenses_ap eap ON ma.month = eap.month AND ma.activity_id = eap.activity_id
            ORDER BY ma.month DESC, a.name
        """)
        log("✅", "  Created monthly_financial_summary view (FIXED VERSION)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create financial summary view: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 16: Add AI Answer Column (Migration 937a43599a19)
# ============================================================================
def task16_add_ai_answer_column(cursor):
    """Add ai_answer column to query_log for chatbot responses"""
    log("🤖", "TASK 16: Adding ai_answer column to query_log", Colors.BLUE)

    if not check_table_exists(cursor, 'query_log'):
        log("⏭️ ", "  query_log table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'query_log', 'ai_answer'):
        log("⏭️ ", "  ai_answer column already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("ALTER TABLE query_log ADD COLUMN ai_answer TEXT")
        log("✅", "  Added ai_answer column", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add ai_answer column: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 18: Add Stripe Subscription Settings for Beta Testers
# ============================================================================
def task18_add_stripe_subscription_settings(cursor):
    """Add Stripe subscription setting keys with empty values for beta testers"""
    log("💳", "TASK 18: Adding Stripe subscription settings", Colors.BLUE)

    # Check if setting table exists
    if not check_table_exists(cursor, 'setting'):
        log("⏭️ ", "  setting table doesn't exist, skipping", Colors.YELLOW)
        return True

    stripe_settings = [
        ('STRIPE_CUSTOMER_ID', ''),
        ('STRIPE_SUBSCRIPTION_ID', ''),
        ('PAYMENT_AMOUNT', ''),
        ('SUBSCRIPTION_RENEWAL_DATE', ''),
        ('MINIPASS_TIER', ''),
        ('BILLING_FREQUENCY', '')
    ]

    added = 0
    skipped = 0

    for key, default_value in stripe_settings:
        # Check if setting already exists
        cursor.execute("SELECT id, value FROM setting WHERE key = ?", (key,))
        existing = cursor.fetchone()

        if existing:
            log("⏭️ ", f"  {key} already exists", Colors.YELLOW)
            skipped += 1
        else:
            try:
                cursor.execute("""
                    INSERT INTO setting (key, value)
                    VALUES (?, ?)
                """, (key, default_value))
                log("✅", f"  Added {key} with empty value", Colors.GREEN)
                added += 1
            except sqlite3.OperationalError as e:
                log("❌", f"  Failed to add {key}: {e}", Colors.RED)
                raise

    log("📊", f"  Summary: {added} settings added, {skipped} already existed")
    log("ℹ️ ", "  Empty values indicate beta tester - will show appreciation message", Colors.BLUE)
    return True


# ============================================================================
# TASK 19: Fix Activity Table PRIMARY KEY Constraint
# ============================================================================
def task19_fix_activity_primary_key(cursor):
    """Fix activity table PRIMARY KEY constraint (lost by CREATE TABLE AS SELECT bug)"""
    log("🔑", "TASK 19: Fixing activity table PRIMARY KEY", Colors.BLUE)

    # Check if PRIMARY KEY already exists
    cursor.execute("PRAGMA table_info(activity)")
    columns_info = cursor.fetchall()
    for col in columns_info:
        # col[5] is pk flag (1 = primary key)
        if col[1] == 'id' and col[5] == 1:
            log("⏭️ ", "  activity.id already has PRIMARY KEY", Colors.YELLOW)
            return True

    log("🔄", "  Recreating activity table with PRIMARY KEY")

    try:
        cursor.execute("PRAGMA foreign_keys = OFF")

        # Drop views that depend on activity table (Task 15 will recreate them)
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
        log("🔄", "  Dropped dependent views (will be recreated by Task 15)")

        # Get current columns
        cursor.execute("PRAGMA table_info(activity)")
        columns = [col[1] for col in cursor.fetchall()]
        columns_str = ', '.join(columns)

        # Create new table with proper PRIMARY KEY
        cursor.execute("""
            CREATE TABLE activity_new (
                id INTEGER NOT NULL PRIMARY KEY,
                name TEXT NOT NULL,
                type TEXT,
                description TEXT,
                sessions_included INTEGER,
                price_per_user REAL,
                goal_users INTEGER,
                goal_revenue REAL,
                cost_to_run REAL,
                created_by INTEGER,
                created_dt DATETIME,
                status TEXT,
                payment_instructions TEXT,
                start_date DATETIME,
                end_date DATETIME,
                image_filename TEXT,
                email_templates TEXT,
                logo_filename TEXT,
                location_address_raw TEXT,
                location_address_formatted TEXT,
                location_coordinates TEXT,
                FOREIGN KEY(created_by) REFERENCES admin(id)
            )
        """)

        # Copy data
        cursor.execute(f"INSERT INTO activity_new ({columns_str}) SELECT {columns_str} FROM activity")
        rows_copied = cursor.rowcount

        # Drop old table
        cursor.execute("DROP TABLE activity")

        # Rename new table
        cursor.execute("ALTER TABLE activity_new RENAME TO activity")

        cursor.execute("PRAGMA foreign_keys = ON")

        log("✅", f"  activity table recreated with PRIMARY KEY ({rows_copied} rows preserved)", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        cursor.execute("PRAGMA foreign_keys = ON")
        log("❌", f"  Failed to fix activity PRIMARY KEY: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 20: Add Push Subscription Table for Web Push Notifications
# ============================================================================
def task20_add_push_subscription_table(cursor):
    """Add push_subscription table for web push notifications"""
    log("🔔", "TASK 20: Adding push_subscription table", Colors.BLUE)

    # Check if table already exists
    if check_table_exists(cursor, 'push_subscription'):
        log("⏭️ ", "  push_subscription table already exists", Colors.YELLOW)
        return True

    try:
        # Create the table
        cursor.execute("""
            CREATE TABLE push_subscription (
                id INTEGER NOT NULL PRIMARY KEY,
                admin_id INTEGER NOT NULL,
                endpoint TEXT NOT NULL UNIQUE,
                p256dh_key TEXT NOT NULL,
                auth_key TEXT NOT NULL,
                user_agent VARCHAR(255),
                created_dt DATETIME,
                last_used_dt DATETIME,
                FOREIGN KEY(admin_id) REFERENCES admin (id) ON DELETE CASCADE
            )
        """)
        log("✅", "  Created push_subscription table", Colors.GREEN)

        # Create index on admin_id
        cursor.execute("CREATE INDEX ix_push_subscription_admin ON push_subscription (admin_id)")
        log("✅", "  Created index ix_push_subscription_admin", Colors.GREEN)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create push_subscription table: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 17: Remove Organizations Table (Migration cb97872b8def)
# ============================================================================
def task17_remove_organizations_table(cursor):
    """Remove unused organizations table and migrate data to Settings"""
    log("🗑️ ", "TASK 17: Removing organizations table", Colors.BLUE)

    # Check if organizations table exists
    if not check_table_exists(cursor, 'organizations'):
        log("⏭️ ", "  Organizations table doesn't exist (already removed)", Colors.YELLOW)

        # Still ensure Settings are populated
        cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'ORG_NAME'")
        if cursor.fetchone()[0] == 0:
            cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                          ('ORG_NAME', ''))
            log("✅", "  Created empty ORG_NAME placeholder (will be set during deployment)", Colors.GREEN)

        cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'ORG_ADDRESS'")
        if cursor.fetchone()[0] == 0:
            cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                          ('ORG_ADDRESS', '821 rue des Sables, Rimouski, QC G5L 6Y7'))
            log("✅", "  Created default ORG_ADDRESS in settings", Colors.GREEN)

        return True

    # Migrate organization data to Settings
    log("🔄", "  Migrating organization data to Settings table", Colors.BLUE)
    try:
        cursor.execute("SELECT name, mail_username FROM organizations LIMIT 1")
        org_data = cursor.fetchone()

        if org_data:
            org_name = org_data[0] or ''
            org_email = org_data[1]

            # Insert ORG_NAME
            cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'ORG_NAME'")
            if cursor.fetchone()[0] == 0:
                cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                              ('ORG_NAME', org_name))
                log("✅", f"  Migrated ORG_NAME: {org_name}", Colors.GREEN)

            # Insert MAIL_USERNAME if exists
            if org_email:
                cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'MAIL_USERNAME'")
                if cursor.fetchone()[0] == 0:
                    cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                                  ('MAIL_USERNAME', org_email))
                    log("✅", f"  Migrated MAIL_USERNAME: {org_email}", Colors.GREEN)
    except Exception as e:
        log("⚠️ ", f"  Could not read organization data: {e}", Colors.YELLOW)
        cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'ORG_NAME'")
        if cursor.fetchone()[0] == 0:
            cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                          ('ORG_NAME', ''))
            log("✅", "  Created empty ORG_NAME placeholder (will be set during deployment)", Colors.GREEN)

    # Ensure ORG_ADDRESS exists
    cursor.execute("SELECT COUNT(*) FROM setting WHERE key = 'ORG_ADDRESS'")
    if cursor.fetchone()[0] == 0:
        cursor.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                      ('ORG_ADDRESS', '821 rue des Sables, Rimouski, QC G5L 6Y7'))
        log("✅", "  Created ORG_ADDRESS", Colors.GREEN)

    # Drop views that reference organization columns
    log("🔄", "  Dropping views before table modifications", Colors.BLUE)
    cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
    cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")

    # Remove organization_id from user table if it exists
    if check_column_exists(cursor, 'user', 'organization_id'):
        log("🔄", "  Removing organization_id from user table", Colors.BLUE)
        try:
            cursor.execute("PRAGMA foreign_keys = OFF")
            cursor.execute("""
                CREATE TABLE user_new (
                    id INTEGER PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    email VARCHAR(100),
                    phone_number VARCHAR(20),
                    email_opt_out BOOLEAN NOT NULL DEFAULT 0
                )
            """)
            cursor.execute("""
                INSERT INTO user_new (id, name, email, phone_number, email_opt_out)
                SELECT id, name, email, phone_number, COALESCE(email_opt_out, 0) FROM user
            """)
            cursor.execute("DROP TABLE user")
            cursor.execute("ALTER TABLE user_new RENAME TO user")
            cursor.execute("PRAGMA foreign_keys = ON")
            log("✅", "  Removed organization_id from user table", Colors.GREEN)
        except Exception as e:
            cursor.execute("PRAGMA foreign_keys = ON")
            log("❌", f"  Failed to modify user table: {e}", Colors.RED)
            raise

    # Remove organization_id from activity table if it exists
    if check_column_exists(cursor, 'activity', 'organization_id'):
        log("🔄", "  Removing organization_id from activity table", Colors.BLUE)
        try:
            cursor.execute("PRAGMA foreign_keys = OFF")

            # Get all columns except organization_id
            cursor.execute("PRAGMA table_info(activity)")
            columns = [row[1] for row in cursor.fetchall() if row[1] != 'organization_id']
            columns_str = ', '.join(columns)

            # Create new table WITH proper PRIMARY KEY constraint (not CREATE TABLE AS SELECT which loses constraints)
            cursor.execute("""
                CREATE TABLE activity_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    name TEXT NOT NULL,
                    type TEXT,
                    description TEXT,
                    sessions_included INTEGER,
                    price_per_user REAL,
                    goal_users INTEGER,
                    goal_revenue REAL,
                    cost_to_run REAL,
                    created_by INTEGER,
                    created_dt DATETIME,
                    status TEXT,
                    payment_instructions TEXT,
                    start_date DATETIME,
                    end_date DATETIME,
                    image_filename TEXT,
                    email_templates TEXT,
                    logo_filename TEXT,
                    location_address_raw TEXT,
                    location_address_formatted TEXT,
                    location_coordinates TEXT,
                    FOREIGN KEY(created_by) REFERENCES admin(id)
                )
            """)

            # Copy data
            cursor.execute(f"INSERT INTO activity_new ({columns_str}) SELECT {columns_str} FROM activity")

            cursor.execute("DROP TABLE activity")
            cursor.execute("ALTER TABLE activity_new RENAME TO activity")
            cursor.execute("PRAGMA foreign_keys = ON")
            log("✅", "  Removed organization_id from activity table", Colors.GREEN)
        except Exception as e:
            cursor.execute("PRAGMA foreign_keys = ON")
            log("❌", f"  Failed to modify activity table: {e}", Colors.RED)
            raise

    # Finally, drop organizations table
    try:
        cursor.execute("DROP TABLE organizations")
        log("✅", "  Dropped organizations table", Colors.GREEN)
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to drop organizations table: {e}", Colors.RED)
        raise

    return True


# ============================================================================
# TASK 21: Fix AP Fiscal Year Filtering for Unpaid Expenses
# ============================================================================
def task21_fix_ap_fiscal_year_filtering(cursor):
    """Fix AP fiscal year filtering - unpaid expenses use effective date (payment_date > due_date > date)

    This fixes a bug where unpaid expenses with a bill date in a previous fiscal year
    but a payment_date in the current fiscal year would not appear in AP for the current FY.

    Uses Cash Flow Planning approach: unpaid bills appear in the fiscal year when payment
    is EXPECTED (based on payment_date/due_date), which is better for budget planning.
    """
    log("💰", "TASK 21: Fixing AP fiscal year filtering in views", Colors.BLUE)

    # Drop both views first (they will be recreated with the fix)
    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
        log("🔄", "  Dropped existing views", Colors.BLUE)
    except:
        pass

    # Create monthly_transactions_detail WITH FIX for unpaid expenses
    try:
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                p.notes as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                'Passport System' as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                NULL as customer,
                NULL as vendor,
                i.note as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id

            UNION ALL

            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                NULL as customer,
                NULL as vendor,
                e.description as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Created monthly_transactions_detail view (with AP fix)", Colors.GREEN)
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create transactions detail view: {e}", Colors.RED)
        raise

    # Create monthly_financial_summary WITH FIX for unpaid expenses
    try:
        cursor.execute("""
            CREATE VIEW monthly_financial_summary AS
            WITH
            -- Get ALL distinct month+activity combinations from ALL transaction sources
            all_month_activity AS (
                SELECT DISTINCT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id
                FROM passport
                WHERE paid = 0

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'received'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'pending'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'paid'

                UNION

                -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'unpaid'
            ),
            monthly_passports_cash AS (
                SELECT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_cash
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                GROUP BY month, activity_id
            ),
            monthly_passports_ar AS (
                SELECT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_ar
                FROM passport
                WHERE paid = 0
                GROUP BY month, activity_id
            ),
            monthly_income_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_cash
                FROM income
                WHERE payment_status = 'received'
                GROUP BY month, activity_id
            ),
            monthly_income_ar AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_ar
                FROM income
                WHERE payment_status = 'pending'
                GROUP BY month, activity_id
            ),
            monthly_expenses_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as expenses_cash
                FROM expense
                WHERE payment_status = 'paid'
                GROUP BY month, activity_id
            ),
            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            monthly_expenses_ap AS (
                SELECT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id,
                    SUM(amount) as expenses_ap
                FROM expense
                WHERE payment_status = 'unpaid'
                GROUP BY strftime('%Y-%m', COALESCE(payment_date, due_date, date)), activity_id
            )
            SELECT
                ma.month,
                ma.activity_id,
                a.name as account,

                COALESCE(pc.passport_sales_cash, 0) as passport_sales,
                COALESCE(ic.other_income_cash, 0) as other_income,
                COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) as cash_received,
                COALESCE(ec.expenses_cash, 0) as cash_paid,
                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) - COALESCE(ec.expenses_cash, 0)) as net_cash_flow,

                COALESCE(par.passport_sales_ar, 0) as passport_ar,
                COALESCE(iar.other_income_ar, 0) as other_income_ar,
                COALESCE(par.passport_sales_ar, 0) + COALESCE(iar.other_income_ar, 0) as accounts_receivable,
                COALESCE(eap.expenses_ap, 0) as accounts_payable,

                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                 COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) as total_revenue,
                (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0)) as total_expenses,
                ((COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                  COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) -
                 (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0))) as net_income

            FROM all_month_activity ma
            JOIN activity a ON ma.activity_id = a.id
            LEFT JOIN monthly_passports_cash pc ON ma.month = pc.month AND ma.activity_id = pc.activity_id
            LEFT JOIN monthly_passports_ar par ON ma.month = par.month AND ma.activity_id = par.activity_id
            LEFT JOIN monthly_income_cash ic ON ma.month = ic.month AND ma.activity_id = ic.activity_id
            LEFT JOIN monthly_income_ar iar ON ma.month = iar.month AND ma.activity_id = iar.activity_id
            LEFT JOIN monthly_expenses_cash ec ON ma.month = ec.month AND ma.activity_id = ec.activity_id
            LEFT JOIN monthly_expenses_ap eap ON ma.month = eap.month AND ma.activity_id = eap.activity_id
            ORDER BY ma.month DESC, a.name
        """)
        log("✅", "  Created monthly_financial_summary view (with AP fix)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create financial summary view: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 22: Add Passport Renewal Setting to Activity
# ============================================================================
def task22_add_passport_renewal_setting(cursor):
    """Add offer_passport_renewal column to activity table"""
    log("🔄", "TASK 22: Adding passport renewal setting to Activity", Colors.BLUE)

    if not check_table_exists(cursor, 'activity'):
        log("⏭️ ", "  Activity table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'activity', 'offer_passport_renewal'):
        log("⏭️ ", "  Column 'offer_passport_renewal' already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("ALTER TABLE activity ADD COLUMN offer_passport_renewal BOOLEAN DEFAULT 0 NOT NULL")
        log("✅", "  Added column 'offer_passport_renewal' (default: disabled)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add offer_passport_renewal: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 23: Add email_uid to EbankPayment for reliable email move
# ============================================================================
def task23_add_email_uid_column(cursor):
    """Add email_uid column to ebank_payment table for reliable email move operations"""
    log("📧", "TASK 23: Adding email_uid to ebank_payment table", Colors.BLUE)

    if not check_table_exists(cursor, 'ebank_payment'):
        log("⏭️ ", "  ebank_payment table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'ebank_payment', 'email_uid'):
        log("⏭️ ", "  Column 'email_uid' already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("ALTER TABLE ebank_payment ADD COLUMN email_uid VARCHAR(50)")
        log("✅", "  Added column 'email_uid' to ebank_payment", Colors.GREEN)

        # Info about existing records
        cursor.execute("SELECT COUNT(*) FROM ebank_payment WHERE email_uid IS NULL")
        null_count = cursor.fetchone()[0]

        if null_count > 0:
            log("ℹ️ ", f"  {null_count} existing payment(s) will have NULL email_uid", Colors.BLUE)
            log("ℹ️ ", "  Future payments will have UID stored for reliable email move", Colors.BLUE)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add email_uid column: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 24: Add Workflow Type and Quantity Limit Fields
# ============================================================================
def task25_add_signup_code_column(cursor):
    """Add signup_code column to Signup table for reliable payment matching"""
    log("🔄", "TASK 25: Adding signup_code column for payment matching", Colors.BLUE)

    if check_column_exists(cursor, 'signup', 'signup_code'):
        log("⏭️ ", "  signup_code column already exists", Colors.YELLOW)
    else:
        try:
            cursor.execute("ALTER TABLE signup ADD COLUMN signup_code VARCHAR(20)")
            log("✅", "  Added signup_code column", Colors.GREEN)
        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to add signup_code: {e}", Colors.RED)
            raise

    # Backfill existing signups with codes (format: MP-INS-0001234)
    log("🔄", "  Backfilling existing signups with codes...", Colors.BLUE)
    cursor.execute("UPDATE signup SET signup_code = 'MP-INS-' || printf('%07d', id) WHERE signup_code IS NULL")
    rows_updated = cursor.rowcount
    log("✅", f"  Backfilled {rows_updated} signups with codes", Colors.GREEN)

    return True


def task26_add_stripe_payment_fields(cursor):
    """Add Stripe credit card payment fields to Activity and Signup tables"""
    log("🔄", "TASK 26: Adding Stripe payment fields", Colors.BLUE)

    added = 0
    skipped = 0

    # Activity.accept_credit_card
    if check_column_exists(cursor, 'activity', 'accept_credit_card'):
        log("⏭️ ", "  Activity.accept_credit_card already exists", Colors.YELLOW)
        skipped += 1
    else:
        try:
            cursor.execute("ALTER TABLE activity ADD COLUMN accept_credit_card BOOLEAN DEFAULT 0")
            log("✅", "  Added Activity.accept_credit_card", Colors.GREEN)
            added += 1
        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to add Activity.accept_credit_card: {e}", Colors.RED)
            raise

    # Signup.payment_method
    if check_column_exists(cursor, 'signup', 'payment_method'):
        log("⏭️ ", "  Signup.payment_method already exists", Colors.YELLOW)
        skipped += 1
    else:
        try:
            cursor.execute("ALTER TABLE signup ADD COLUMN payment_method VARCHAR(20) DEFAULT 'interac'")
            log("✅", "  Added Signup.payment_method", Colors.GREEN)
            added += 1
        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to add Signup.payment_method: {e}", Colors.RED)
            raise

    # Signup.stripe_checkout_session_id
    if check_column_exists(cursor, 'signup', 'stripe_checkout_session_id'):
        log("⏭️ ", "  Signup.stripe_checkout_session_id already exists", Colors.YELLOW)
        skipped += 1
    else:
        try:
            cursor.execute("ALTER TABLE signup ADD COLUMN stripe_checkout_session_id VARCHAR(255)")
            log("✅", "  Added Signup.stripe_checkout_session_id", Colors.GREEN)
            added += 1
        except sqlite3.OperationalError as e:
            log("❌", f"  Failed to add Signup.stripe_checkout_session_id: {e}", Colors.RED)
            raise

    # Backfill existing signups
    cursor.execute("UPDATE signup SET payment_method = 'interac' WHERE payment_method IS NULL")
    rows_updated = cursor.rowcount
    if rows_updated > 0:
        log("✅", f"  Backfilled {rows_updated} signups with payment_method='interac'", Colors.GREEN)

    log("📊", f"  Summary: {added} added, {skipped} already existed")
    return True


def task27_add_reply_to_email_field(cursor):
    """Add reply_to_email field to EbankPayment table"""
    log("📧", "TASK 27: Adding reply_to_email field", Colors.BLUE)

    if check_column_exists(cursor, 'ebank_payment', 'reply_to_email'):
        log("⏭️ ", "  Column already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("ALTER TABLE ebank_payment ADD COLUMN reply_to_email VARCHAR(150)")
        log("✅", "  Added column 'reply_to_email'", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed: {e}", Colors.RED)
        raise


def task28_add_stripe_transaction_table(cursor):
    """Create stripe_transaction table for clearing account accounting"""
    log("💳", "TASK 28: Creating stripe_transaction table", Colors.BLUE)

    if check_table_exists(cursor, "stripe_transaction"):
        log("⏭️ ", "  stripe_transaction table already exists, skipping", Colors.YELLOW)
        return True

    try:
        cursor.execute("""
            CREATE TABLE stripe_transaction (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id   TEXT UNIQUE,
                charge_id    TEXT,
                payout_id    TEXT,
                gross_amount REAL NOT NULL,
                stripe_fee   REAL,
                net_amount   REAL,
                charge_date  DATETIME NOT NULL,
                payout_date  DATETIME,
                status       TEXT DEFAULT 'pending',
                created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
                signup_id    INTEGER REFERENCES signup(id) ON DELETE SET NULL,
                passport_id  INTEGER REFERENCES passport(id) ON DELETE SET NULL,
                income_id    INTEGER REFERENCES income(id) ON DELETE SET NULL
            )
        """)
        log("✅", "  stripe_transaction table created", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed: {e}", Colors.RED)
        raise


def task24_add_workflow_quantity_fields(cursor):
    """Add workflow type and quantity limit fields to Activity and Signup tables"""
    log("🔄", "TASK 24: Adding workflow type and quantity limit fields", Colors.BLUE)

    # Activity table fields
    activity_fields = [
        ('workflow_type', "VARCHAR(50) DEFAULT 'approval_first'"),
        ('allow_quantity_selection', "BOOLEAN DEFAULT 0"),
        ('is_quantity_limited', "BOOLEAN DEFAULT 0"),
        ('max_sessions', "INTEGER"),
        ('show_remaining_quantity', "BOOLEAN DEFAULT 0"),
    ]

    # Signup table fields
    signup_fields = [
        ('requested_sessions', "INTEGER DEFAULT 1"),
        ('requested_amount', "FLOAT DEFAULT 0.0"),
    ]

    added = 0
    skipped = 0

    # Add Activity fields
    for field_name, field_def in activity_fields:
        if check_column_exists(cursor, 'activity', field_name):
            log("⏭️ ", f"  Activity.{field_name} already exists", Colors.YELLOW)
            skipped += 1
        else:
            try:
                cursor.execute(f"ALTER TABLE activity ADD COLUMN {field_name} {field_def}")
                log("✅", f"  Added Activity.{field_name}", Colors.GREEN)
                added += 1
            except sqlite3.OperationalError as e:
                log("❌", f"  Failed to add Activity.{field_name}: {e}", Colors.RED)
                raise

    # Add Signup fields
    for field_name, field_def in signup_fields:
        if check_column_exists(cursor, 'signup', field_name):
            log("⏭️ ", f"  Signup.{field_name} already exists", Colors.YELLOW)
            skipped += 1
        else:
            try:
                cursor.execute(f"ALTER TABLE signup ADD COLUMN {field_name} {field_def}")
                log("✅", f"  Added Signup.{field_name}", Colors.GREEN)
                added += 1
            except sqlite3.OperationalError as e:
                log("❌", f"  Failed to add Signup.{field_name}: {e}", Colors.RED)
                raise

    log("📊", f"  Summary: {added} added, {skipped} already existed")
    return True


def task29_optimize_existing_activity_images(cursor):
    """Retroactively compress and resize existing activity cover photos."""
    from PIL import Image

    log("🖼️ ", "TASK 29: Optimizing existing activity images", Colors.BLUE)

    upload_dir = os.path.normpath(
        os.path.join(os.path.dirname(__file__), '..', 'static', 'uploads', 'activity_images')
    )
    if not os.path.isdir(upload_dir):
        log("⏭️ ", f"  Upload dir not found: {upload_dir}", Colors.YELLOW)
        return True

    cursor.execute("SELECT id, image_filename FROM activity WHERE image_filename IS NOT NULL")
    activities = cursor.fetchall()

    processed = skipped = failed = 0
    total_saved_kb = 0

    for activity_id, image_filename in activities:
        if image_filename.startswith('unsplash_'):
            skipped += 1
            continue

        filepath = os.path.join(upload_dir, image_filename)
        if not os.path.isfile(filepath):
            log("⚠️ ", f"  Missing file: {image_filename}", Colors.YELLOW)
            continue

        original_kb = os.path.getsize(filepath) / 1024
        is_png = image_filename.lower().endswith('.png')

        # Skip small JPEGs (PNGs always processed — converting to JPEG saves space)
        if original_kb < 300 and not is_png:
            skipped += 1
            continue

        try:
            with Image.open(filepath) as img:
                if img.mode in ('RGBA', 'P'):
                    bg = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode == 'P':
                        img = img.convert('RGBA')
                    bg.paste(img, mask=img.split()[3])
                    img = bg
                elif img.mode != 'RGB':
                    img = img.convert('RGB')

                img.thumbnail((1200, 800), Image.Resampling.LANCZOS)

                base = os.path.splitext(image_filename)[0]
                new_filename = base + '.jpg'
                new_filepath = os.path.join(upload_dir, new_filename)
                img.save(new_filepath, 'JPEG', quality=85, optimize=True)

            new_kb = os.path.getsize(new_filepath) / 1024
            total_saved_kb += original_kb - new_kb
            log("✅", f"  {image_filename}: {original_kb:.0f}KB → {new_kb:.0f}KB", Colors.GREEN)

            if new_filename != image_filename:
                cursor.execute(
                    "UPDATE activity SET image_filename = ? WHERE id = ?",
                    (new_filename, activity_id)
                )
                log("🔄", f"  DB updated: {image_filename} → {new_filename}", Colors.BLUE)
                # NOTE: old .png file intentionally kept as backup on disk

            processed += 1

        except Exception as e:
            log("❌", f"  Failed {image_filename}: {e}", Colors.RED)
            failed += 1

    log("📊", f"  Processed: {processed}, Skipped: {skipped}, Failed: {failed}")
    log("💾", f"  Freed: {total_saved_kb/1024:.1f}MB", Colors.GREEN)
    return True


# ============================================================================
# TASK 30: Add Discord Webhook URL to Activity Table
# ============================================================================
def task31_add_performance_indexes(cursor):
    """Add missing indexes on foreign key columns used in frequent queries"""
    log("⚡", "TASK 31: Adding performance indexes", Colors.BLUE)

    indexes = [
        ("ix_signup_activity",      "CREATE INDEX IF NOT EXISTS ix_signup_activity ON signup (activity_id)"),
        ("ix_signup_user",          "CREATE INDEX IF NOT EXISTS ix_signup_user ON signup (user_id)"),
        ("ix_signup_passport_type", "CREATE INDEX IF NOT EXISTS ix_signup_passport_type ON signup (passport_type_id)"),
        ("ix_passport_activity",    "CREATE INDEX IF NOT EXISTS ix_passport_activity ON passport (activity_id)"),
        ("ix_passport_user",        "CREATE INDEX IF NOT EXISTS ix_passport_user ON passport (user_id)"),
        ("ix_passport_type",        "CREATE INDEX IF NOT EXISTS ix_passport_type ON passport (passport_type_id)"),
        ("ix_passport_created_by",  "CREATE INDEX IF NOT EXISTS ix_passport_created_by ON passport (created_by)"),
        ("ix_ebank_matched_pass",   "CREATE INDEX IF NOT EXISTS ix_ebank_matched_pass ON ebank_payment (matched_pass_id)"),
        ("ix_reminder_passport",    "CREATE INDEX IF NOT EXISTS ix_reminder_passport ON reminder_log (passport_id)"),
        ("ix_activity_created_by",  "CREATE INDEX IF NOT EXISTS ix_activity_created_by ON activity (created_by)"),
    ]

    for name, sql in indexes:
        cursor.execute(sql)
        log("✅", f"  Index {name} created (or already existed)", Colors.GREEN)

    return True


def task30_add_discord_webhook(cursor):
    """Add Discord webhook URL and invite URL fields to Activity table"""
    log("🎮", "TASK 30: Adding Discord fields to Activity table", Colors.BLUE)

    if check_column_exists(cursor, 'activity', 'discord_webhook_url'):
        log("⏭️ ", "  Activity.discord_webhook_url already exists", Colors.YELLOW)
    else:
        cursor.execute("ALTER TABLE activity ADD COLUMN discord_webhook_url VARCHAR(500)")
        log("✅", "  Added Activity.discord_webhook_url", Colors.GREEN)

    if check_column_exists(cursor, 'activity', 'discord_invite_url'):
        log("⏭️ ", "  Activity.discord_invite_url already exists", Colors.YELLOW)
    else:
        cursor.execute("ALTER TABLE activity ADD COLUMN discord_invite_url VARCHAR(500)")
        log("✅", "  Added Activity.discord_invite_url", Colors.GREEN)

    return True


# ============================================================================
# TASK 32: Fix Stripe Cash Received — Exclude Stripe Passports from Cash KPIs
# ============================================================================
def task32_fix_stripe_cash_received(cursor):
    """Exclude Stripe-paid passports from cash_received KPI.

    When a Stripe checkout completes, auto_create_passport_from_signup() sets
    passport.paid = True with marked_paid_by = 'stripe-checkout'.  The summary
    view was counting these as immediate Cash Received, even though the bank
    payout hasn't arrived yet (7-day delay).

    Fix: filter out marked_paid_by LIKE 'stripe%' from the passport cash CTEs.
    The Income record (payment_status = 'pending' → 'received') already tracks
    the Stripe cash flow correctly via monthly_income_cash / monthly_income_ar.
    """
    log("💳", "TASK 32: Fixing Stripe cash received in financial views", Colors.BLUE)

    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
        log("🔄", "  Dropped existing views", Colors.BLUE)
    except Exception:
        pass

    # Recreate monthly_transactions_detail — exclude Stripe passports (Income
    # records already represent them with correct pending/received status)
    try:
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                p.notes as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                'Passport System' as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id
            WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                NULL as customer,
                NULL as vendor,
                i.note as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id

            UNION ALL

            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                NULL as customer,
                NULL as vendor,
                e.description as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Created monthly_transactions_detail view (with Stripe fix)", Colors.GREEN)
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create transactions detail view: {e}", Colors.RED)
        raise

    # Recreate monthly_financial_summary — exclude Stripe passports from cash CTE
    # and from the all_month_activity passport cash months segment
    try:
        cursor.execute("""
            CREATE VIEW monthly_financial_summary AS
            WITH
            -- Get ALL distinct month+activity combinations from ALL transaction sources
            all_month_activity AS (
                -- passport cash months (exclude Stripe — tracked via Income instead)
                SELECT DISTINCT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                  AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id
                FROM passport
                WHERE paid = 0

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'received'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM income
                WHERE payment_status = 'pending'

                UNION

                SELECT DISTINCT
                    strftime('%Y-%m', date) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'paid'

                UNION

                -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'unpaid'
            ),
            monthly_passports_cash AS (
                SELECT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_cash
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                  AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')
                GROUP BY month, activity_id
            ),
            monthly_passports_ar AS (
                SELECT
                    strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_ar
                FROM passport
                WHERE paid = 0
                GROUP BY month, activity_id
            ),
            monthly_income_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_cash
                FROM income
                WHERE payment_status = 'received'
                GROUP BY month, activity_id
            ),
            monthly_income_ar AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_ar
                FROM income
                WHERE payment_status = 'pending'
                GROUP BY month, activity_id
            ),
            monthly_expenses_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as expenses_cash
                FROM expense
                WHERE payment_status = 'paid'
                GROUP BY month, activity_id
            ),
            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            monthly_expenses_ap AS (
                SELECT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id,
                    SUM(amount) as expenses_ap
                FROM expense
                WHERE payment_status = 'unpaid'
                GROUP BY strftime('%Y-%m', COALESCE(payment_date, due_date, date)), activity_id
            )
            SELECT
                ma.month,
                ma.activity_id,
                a.name as account,

                COALESCE(pc.passport_sales_cash, 0) as passport_sales,
                COALESCE(ic.other_income_cash, 0) as other_income,
                COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) as cash_received,
                COALESCE(ec.expenses_cash, 0) as cash_paid,
                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) - COALESCE(ec.expenses_cash, 0)) as net_cash_flow,

                COALESCE(par.passport_sales_ar, 0) as passport_ar,
                COALESCE(iar.other_income_ar, 0) as other_income_ar,
                COALESCE(par.passport_sales_ar, 0) + COALESCE(iar.other_income_ar, 0) as accounts_receivable,
                COALESCE(eap.expenses_ap, 0) as accounts_payable,

                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                 COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) as total_revenue,
                (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0)) as total_expenses,
                ((COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                  COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) -
                 (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0))) as net_income

            FROM all_month_activity ma
            JOIN activity a ON ma.activity_id = a.id
            LEFT JOIN monthly_passports_cash pc ON ma.month = pc.month AND ma.activity_id = pc.activity_id
            LEFT JOIN monthly_passports_ar par ON ma.month = par.month AND ma.activity_id = par.activity_id
            LEFT JOIN monthly_income_cash ic ON ma.month = ic.month AND ma.activity_id = ic.activity_id
            LEFT JOIN monthly_income_ar iar ON ma.month = iar.month AND ma.activity_id = iar.activity_id
            LEFT JOIN monthly_expenses_cash ec ON ma.month = ec.month AND ma.activity_id = ec.activity_id
            LEFT JOIN monthly_expenses_ap eap ON ma.month = eap.month AND ma.activity_id = eap.activity_id
            ORDER BY ma.month DESC, a.name
        """)
        log("✅", "  Created monthly_financial_summary view (with Stripe fix)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create financial summary view: {e}", Colors.RED)
        raise


# ============================================================================
def task33_add_stripe_customer_to_views(cursor):
    """Add customer name and clean memo to Stripe Income/Expense rows.

    1. Add stripe_transaction_id FK to expense table (links expense → stripe_transaction).
    2. Rebuild monthly_transactions_detail view so Income and Expense rows
       originating from Stripe show the customer name (via stripe_transaction →
       signup → user) and a human-readable memo instead of raw IDs.
    """
    log("💳", "TASK 33: Adding Stripe customer name to financial views", Colors.BLUE)

    # Step 1: Add stripe_transaction_id column to expense if it doesn't exist
    try:
        cursor.execute("""
            ALTER TABLE expense
            ADD COLUMN stripe_transaction_id INTEGER REFERENCES stripe_transaction(id)
        """)
        log("✅", "  Added stripe_transaction_id column to expense", Colors.GREEN)
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e).lower():
            log("⏭️", "  stripe_transaction_id column already exists, skipping", Colors.BLUE)
        else:
            raise

    # Step 2: Drop old views
    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
        log("🔄", "  Dropped existing views", Colors.BLUE)
    except Exception:
        pass

    # Step 3: Recreate monthly_transactions_detail with Stripe customer JOINs
    try:
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                p.notes as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                'Passport System' as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id
            WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE i.note
                END as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.income_id = i.id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            UNION ALL

            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE e.description
                END as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Created monthly_transactions_detail view (with Stripe customer names)", Colors.GREEN)
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create transactions detail view: {e}", Colors.RED)
        raise

    # Step 4: Recreate monthly_financial_summary (same as task32 — no changes needed here)
    try:
        cursor.execute("""
            CREATE VIEW monthly_financial_summary AS
            WITH
            -- Get ALL distinct month+activity combinations from ALL transaction sources
            all_month_activity AS (
                -- passport cash months (exclude Stripe — tracked via Income instead)
                SELECT DISTINCT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                  AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')

                UNION

                SELECT DISTINCT strftime('%Y-%m', date) as month, activity_id FROM income
                UNION
                SELECT DISTINCT strftime('%Y-%m', date) as month, activity_id FROM expense
                UNION
                SELECT DISTINCT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id
                FROM expense
                WHERE payment_status = 'unpaid'
            ),
            monthly_passports_cash AS (
                SELECT
                    strftime('%Y-%m', paid_date) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_cash
                FROM passport
                WHERE paid = 1 AND paid_date IS NOT NULL
                  AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')
                GROUP BY month, activity_id
            ),
            monthly_passports_ar AS (
                SELECT
                    strftime('%Y-%m', created_dt) as month,
                    activity_id,
                    SUM(sold_amt) as passport_sales_ar
                FROM passport
                WHERE paid = 0
                GROUP BY month, activity_id
            ),
            monthly_income_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_cash
                FROM income
                WHERE payment_status = 'received'
                GROUP BY month, activity_id
            ),
            monthly_income_ar AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as other_income_ar
                FROM income
                WHERE payment_status = 'pending'
                GROUP BY month, activity_id
            ),
            monthly_expenses_cash AS (
                SELECT
                    strftime('%Y-%m', date) as month,
                    activity_id,
                    SUM(amount) as expenses_cash
                FROM expense
                WHERE payment_status = 'paid'
                GROUP BY month, activity_id
            ),
            -- FIX: For unpaid expenses, use effective date (payment_date > due_date > date)
            monthly_expenses_ap AS (
                SELECT
                    strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                    activity_id,
                    SUM(amount) as expenses_ap
                FROM expense
                WHERE payment_status = 'unpaid'
                GROUP BY strftime('%Y-%m', COALESCE(payment_date, due_date, date)), activity_id
            )
            SELECT
                ma.month,
                ma.activity_id,
                a.name as account,

                COALESCE(pc.passport_sales_cash, 0) as passport_sales,
                COALESCE(ic.other_income_cash, 0) as other_income,
                COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) as cash_received,
                COALESCE(ec.expenses_cash, 0) as cash_paid,
                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0) - COALESCE(ec.expenses_cash, 0)) as net_cash_flow,

                COALESCE(par.passport_sales_ar, 0) as passport_ar,
                COALESCE(iar.other_income_ar, 0) as other_income_ar,
                COALESCE(par.passport_sales_ar, 0) + COALESCE(iar.other_income_ar, 0) as accounts_receivable,
                COALESCE(eap.expenses_ap, 0) as accounts_payable,

                (COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                 COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) as total_revenue,
                (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0)) as total_expenses,
                ((COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
                  COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0)) -
                 (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0))) as net_income

            FROM all_month_activity ma
            JOIN activity a ON ma.activity_id = a.id
            LEFT JOIN monthly_passports_cash pc ON ma.month = pc.month AND ma.activity_id = pc.activity_id
            LEFT JOIN monthly_passports_ar par ON ma.month = par.month AND ma.activity_id = par.activity_id
            LEFT JOIN monthly_income_cash ic ON ma.month = ic.month AND ma.activity_id = ic.activity_id
            LEFT JOIN monthly_income_ar iar ON ma.month = iar.month AND ma.activity_id = iar.activity_id
            LEFT JOIN monthly_expenses_cash ec ON ma.month = ec.month AND ma.activity_id = ec.activity_id
            LEFT JOIN monthly_expenses_ap eap ON ma.month = eap.month AND ma.activity_id = eap.activity_id
            ORDER BY ma.month DESC, a.name
        """)
        log("✅", "  Created monthly_financial_summary view", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create financial summary view: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 34: Add payment_method to Passport table
# ============================================================================
def task34_add_passport_payment_method(cursor):
    """Add payment_method column to passport and backfill from linked signups."""
    log("💳", "TASK 34: Adding payment_method to passport table", Colors.BLUE)

    # Step 1: Add column
    try:
        cursor.execute("ALTER TABLE passport ADD COLUMN payment_method VARCHAR(50)")
        log("✅", "  Added payment_method column to passport", Colors.GREEN)
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e).lower():
            log("⏭️", "  payment_method column already exists, skipping", Colors.BLUE)
        else:
            raise

    # Step 2: Backfill from linked signups
    cursor.execute("""
        UPDATE passport
        SET payment_method = (
            SELECT s.payment_method
            FROM signup s
            WHERE s.passport_id = passport.id
            LIMIT 1
        )
        WHERE EXISTS (
            SELECT 1 FROM signup s WHERE s.passport_id = passport.id
        )
    """)
    log("✅", "  Backfilled payment_method from signup records", Colors.GREEN)
    return True


# ============================================================================
# TASK 35: Show payment_method in monthly_transactions_detail memo
# ============================================================================
def task35_payment_method_in_view(cursor):
    """Rebuild monthly_transactions_detail so manual payments show Cash/POS/Cheque in memo."""
    log("💳", "TASK 35: Rebuilding monthly_transactions_detail with payment method in memo", Colors.BLUE)

    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                CASE
                    WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                    THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                         || CASE p.payment_method
                                WHEN 'cash' THEN 'Cash'
                                WHEN 'pos' THEN 'POS/TPV'
                                WHEN 'cheque' THEN 'Cheque'
                            END
                    ELSE p.notes
                END as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                'Passport System' as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id
            WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE i.note
                END as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.income_id = i.id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            UNION ALL

            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE e.description
                END as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Rebuilt monthly_transactions_detail with payment method in memo", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to rebuild view: {e}", Colors.RED)
        raise


# TASK 36: Add password reset token fields to Admin table
# ============================================================================
def task36_add_password_reset_token(cursor):
    """Add reset_token and reset_token_expiry columns to admin table"""
    log("🔑", "TASK 36: Adding password reset token fields to admin table", Colors.BLUE)

    for col, col_type in [("reset_token", "VARCHAR(255)"), ("reset_token_expiry", "DATETIME")]:
        try:
            cursor.execute(f"ALTER TABLE admin ADD COLUMN {col} {col_type}")
            log("✅", f"  Added admin.{col}", Colors.GREEN)
        except sqlite3.OperationalError as e:
            if "duplicate column" in str(e).lower():
                log("⏭️ ", f"  admin.{col} already exists — skipping", Colors.YELLOW)
            else:
                raise
    return True


# TASK 37: Fix entered_by in financial CSV — use marked_paid_by instead of hardcoded 'Passport System'
# ============================================================================
def task37_fix_entered_by_in_view(cursor):
    """Rebuild monthly_transactions_detail so passport rows show the actual admin/bot email in entered_by."""
    log("🧾", "TASK 37: Rebuilding monthly_transactions_detail with marked_paid_by as entered_by", Colors.BLUE)

    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                CASE
                    WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                    THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                         || CASE p.payment_method
                                WHEN 'cash' THEN 'Cash'
                                WHEN 'pos' THEN 'POS/TPV'
                                WHEN 'cheque' THEN 'Cheque'
                            END
                    ELSE p.notes
                END as memo,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                COALESCE(p.marked_paid_by, 'Passport System') as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id
            WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE i.note
                END as memo,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.income_id = i.id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            UNION ALL

            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE e.description
                END as memo,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Rebuilt monthly_transactions_detail (entered_by now uses marked_paid_by)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to rebuild view: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 38: Add passport_number column to financial view + fix interac memo
# ============================================================================
def task38_add_passport_number_to_financial_view(cursor):
    """Rebuild monthly_transactions_detail to include passport_number column and fix interac memo."""
    log("🔢", "TASK 38: Adding passport_number column to monthly_transactions_detail", Colors.BLUE)

    try:
        cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
        cursor.execute("""
            CREATE VIEW monthly_transactions_detail AS
            SELECT
                strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
                a.name as project,
                'Income' as transaction_type,
                COALESCE(p.paid_date, p.created_dt) as transaction_date,
                'Passport Sales' as account,
                u.name as customer,
                NULL as vendor,
                CASE
                    WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                    THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                         || CASE p.payment_method
                                WHEN 'cash' THEN 'Cash'
                                WHEN 'pos' THEN 'POS/TPV'
                                WHEN 'cheque' THEN 'Cheque'
                            END
                    WHEN p.payment_method = 'interac'
                    THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END || 'E-Transfer'
                    ELSE p.notes
                END as memo,
                p.pass_code AS passport_number,
                p.sold_amt as amount,
                CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
                COALESCE(p.marked_paid_by, 'Passport System') as entered_by
            FROM passport p
            JOIN activity a ON p.activity_id = a.id
            LEFT JOIN user u ON p.user_id = u.id
            WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

            UNION ALL

            SELECT
                strftime('%Y-%m', i.date) as month,
                a.name as project,
                'Income' as transaction_type,
                i.date as transaction_date,
                i.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE i.note
                END as memo,
                p_stripe.pass_code AS passport_number,
                i.amount,
                CASE
                    WHEN i.payment_status = 'received' THEN 'Paid'
                    WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                    ELSE 'Unpaid (AR)'
                END as payment_status,
                COALESCE(i.created_by, 'System') as entered_by
            FROM income i
            JOIN activity a ON i.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.income_id = i.id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            UNION ALL

            SELECT
                strftime('%Y-%m', CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END) as month,
                a.name as project,
                'Expense' as transaction_type,
                CASE
                    WHEN e.payment_status = 'unpaid'
                    THEN COALESCE(e.payment_date, e.due_date, e.date)
                    ELSE e.date
                END as transaction_date,
                e.category as account,
                u_stripe.name as customer,
                NULL as vendor,
                CASE
                    WHEN st.id IS NOT NULL
                    THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                    ELSE e.description
                END as memo,
                p_stripe.pass_code AS passport_number,
                e.amount,
                CASE
                    WHEN e.payment_status = 'paid' THEN 'Paid'
                    WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                    ELSE 'Unpaid (AP)'
                END as payment_status,
                COALESCE(e.created_by, 'System') as entered_by
            FROM expense e
            JOIN activity a ON e.activity_id = a.id
            LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
            LEFT JOIN signup sg ON sg.id = st.signup_id
            LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
            LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id

            ORDER BY month DESC, transaction_date DESC
        """)
        log("✅", "  Added passport_number column and fixed interac memo in monthly_transactions_detail", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Task 38 failed: {e}", Colors.RED)
        raise


def task39_add_announcement_log(cursor):
    """Create announcement_log table for storing sent announcements per activity."""
    log("📋", "Task 39: announcement_log table", Colors.BLUE)
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS announcement_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                activity_id INTEGER NOT NULL REFERENCES activity(id),
                sent_at DATETIME NOT NULL,
                subject VARCHAR(150) NOT NULL,
                message TEXT NOT NULL,
                sent_by VARCHAR(200),
                recipient_count INTEGER DEFAULT 0
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_announcement_log_activity
            ON announcement_log(activity_id, sent_at)
        """)
        log("✅", "  announcement_log table created (or already existed)", Colors.GREEN)
        return True
    except sqlite3.OperationalError as e:
        log("❌", f"  Task 39 failed: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 40: Add Activity Passport Inheritance Table
# ============================================================================
def task40_add_activity_passport_inheritance_table(cursor):
    """Add activity_passport_inheritance table for cross-activity passport visibility"""
    log("🔗", "TASK 40: Adding activity_passport_inheritance table", Colors.BLUE)

    if check_table_exists(cursor, 'activity_passport_inheritance'):
        log("⏭️ ", "  activity_passport_inheritance table already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("""
            CREATE TABLE activity_passport_inheritance (
                id INTEGER NOT NULL PRIMARY KEY,
                activity_id INTEGER NOT NULL,
                source_activity_id INTEGER NOT NULL,
                created_dt DATETIME,
                created_by INTEGER,
                FOREIGN KEY(activity_id) REFERENCES activity (id) ON DELETE CASCADE,
                FOREIGN KEY(source_activity_id) REFERENCES activity (id) ON DELETE CASCADE,
                FOREIGN KEY(created_by) REFERENCES admin (id),
                UNIQUE(activity_id, source_activity_id)
            )
        """)
        log("✅", "  Created activity_passport_inheritance table", Colors.GREEN)

        cursor.execute("CREATE INDEX ix_api_activity ON activity_passport_inheritance (activity_id)")
        log("✅", "  Created index ix_api_activity", Colors.GREEN)

        cursor.execute("CREATE INDEX ix_api_source_activity ON activity_passport_inheritance (source_activity_id)")
        log("✅", "  Created index ix_api_source_activity", Colors.GREEN)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create activity_passport_inheritance table: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 41: Add Redemption Context Activity Column
# ============================================================================
def task41_add_redemption_context_activity(cursor):
    """Add context_activity_id column to redemption table (cross-activity redemption tracking)"""
    log("📍", "TASK 41: Adding context_activity_id to redemption table", Colors.BLUE)

    if not check_table_exists(cursor, 'redemption'):
        log("⏭️ ", "  redemption table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'redemption', 'context_activity_id'):
        log("⏭️ ", "  Column 'context_activity_id' already exists", Colors.YELLOW)
        return True

    try:
        cursor.execute("ALTER TABLE redemption ADD COLUMN context_activity_id INTEGER")
        log("✅", "  Added column 'context_activity_id' to redemption", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add context_activity_id column: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 42: Add Activity Scheduling Toggle
# ============================================================================
def task42_add_activity_uses_scheduling(cursor):
    """Add uses_scheduling column to activity table (session scheduling feature flag)"""
    log("📅", "TASK 42: Adding uses_scheduling to activity table", Colors.BLUE)

    if not check_table_exists(cursor, 'activity'):
        log("⏭️ ", "  activity table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'activity', 'uses_scheduling'):
        log("⏭️ ", "  Column 'uses_scheduling' already exists", Colors.YELLOW)
        return True

    try:
        # Default 0 = OFF, so every existing activity keeps its current behaviour exactly.
        cursor.execute("ALTER TABLE activity ADD COLUMN uses_scheduling BOOLEAN NOT NULL DEFAULT 0")
        log("✅", "  Added column 'uses_scheduling' to activity (default OFF)", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add uses_scheduling column: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 43: Add Session Scheduling Tables
# ============================================================================
def task43_add_session_scheduling_tables(cursor):
    """Add activity_slot and slot_booking tables (dated sessions with seat limits)"""
    log("🎟️ ", "TASK 43: Adding session scheduling tables", Colors.BLUE)

    created_any = False

    try:
        if check_table_exists(cursor, 'activity_slot'):
            log("⏭️ ", "  activity_slot table already exists", Colors.YELLOW)
        else:
            # starts_at/ends_at are NAIVE LOCAL wall-clock (matches activity.start_date).
            # created_dt and every slot_booking timestamp are UTC-aware. Do not mix.
            cursor.execute("""
                CREATE TABLE activity_slot (
                    id INTEGER NOT NULL PRIMARY KEY,
                    activity_id INTEGER NOT NULL,
                    starts_at DATETIME NOT NULL,
                    ends_at DATETIME,
                    capacity INTEGER NOT NULL DEFAULT 1,
                    seats_taken INTEGER NOT NULL DEFAULT 0,
                    label VARCHAR(120),
                    status VARCHAR(20) NOT NULL DEFAULT 'active',
                    created_dt DATETIME,
                    created_by INTEGER,
                    FOREIGN KEY(activity_id) REFERENCES activity (id) ON DELETE CASCADE,
                    FOREIGN KEY(created_by) REFERENCES admin (id),
                    CONSTRAINT uq_activity_slot_start UNIQUE (activity_id, starts_at),
                    CONSTRAINT ck_activity_slot_seats_nonneg CHECK (seats_taken >= 0),
                    CONSTRAINT ck_activity_slot_seats_le_cap CHECK (seats_taken <= capacity)
                )
            """)
            log("✅", "  Created activity_slot table", Colors.GREEN)

            cursor.execute("""CREATE INDEX ix_activity_slot_activity_id
                              ON activity_slot (activity_id)""")
            cursor.execute("""CREATE INDEX ix_activity_slot_activity_status_start
                              ON activity_slot (activity_id, status, starts_at)""")
            log("✅", "  Created activity_slot indexes", Colors.GREEN)
            created_any = True

        if check_table_exists(cursor, 'slot_booking'):
            log("⏭️ ", "  slot_booking table already exists", Colors.YELLOW)
        else:
            # passport_id is nullable on purpose: the seat is held from the moment of signup,
            # which can be days before a Passport exists (Interac + admin approval path).
            cursor.execute("""
                CREATE TABLE slot_booking (
                    id INTEGER NOT NULL PRIMARY KEY,
                    slot_id INTEGER NOT NULL,
                    activity_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    signup_id INTEGER,
                    passport_id INTEGER,
                    status VARCHAR(20) NOT NULL DEFAULT 'held',
                    credit_consumed BOOLEAN NOT NULL DEFAULT 0,
                    held_until DATETIME,
                    created_dt DATETIME,
                    confirmed_dt DATETIME,
                    cancelled_dt DATETIME,
                    cancelled_reason VARCHAR(50),
                    FOREIGN KEY(slot_id) REFERENCES activity_slot (id) ON DELETE CASCADE,
                    FOREIGN KEY(activity_id) REFERENCES activity (id) ON DELETE CASCADE,
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(signup_id) REFERENCES signup (id) ON DELETE SET NULL,
                    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL,
                    CONSTRAINT uq_slot_booking_signup UNIQUE (signup_id)
                )
            """)
            log("✅", "  Created slot_booking table", Colors.GREEN)

            cursor.execute("CREATE INDEX ix_slot_booking_slot_id ON slot_booking (slot_id)")
            cursor.execute("CREATE INDEX ix_slot_booking_activity_id ON slot_booking (activity_id)")
            cursor.execute("CREATE INDEX ix_slot_booking_slot_status ON slot_booking (slot_id, status)")
            cursor.execute("CREATE INDEX ix_slot_booking_expiry ON slot_booking (status, held_until)")
            cursor.execute("CREATE INDEX ix_slot_booking_passport ON slot_booking (passport_id)")
            # Partial unique index: one passport cannot hold two live seats in the same slot.
            cursor.execute("""
                CREATE UNIQUE INDEX uq_slot_booking_passport_slot
                    ON slot_booking (passport_id, slot_id)
                 WHERE passport_id IS NOT NULL AND status IN ('held','confirmed')
            """)
            log("✅", "  Created slot_booking indexes", Colors.GREEN)
            created_any = True

        if not created_any:
            log("⏭️ ", "  Both scheduling tables already present, nothing to do", Colors.YELLOW)

        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to create session scheduling tables: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 44: Add Slot Booking Attendance Stamp
# ============================================================================
def task44_add_slot_booking_attended(cursor):
    """Add attended_dt to slot_booking (marks a booking as fulfilled at check-in)"""
    log("✔️ ", "TASK 44: Adding attended_dt to slot_booking", Colors.BLUE)

    if not check_table_exists(cursor, 'slot_booking'):
        log("⏭️ ", "  slot_booking table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'slot_booking', 'attended_dt'):
        log("⏭️ ", "  Column 'attended_dt' already exists", Colors.YELLOW)
        return True

    try:
        # NULL = booked but not attended. Nothing to backfill: existing bookings are
        # simply treated as not-yet-attended, which is the correct starting state.
        cursor.execute("ALTER TABLE slot_booking ADD COLUMN attended_dt DATETIME")
        log("✅", "  Added column 'attended_dt' to slot_booking", Colors.GREEN)

        # Drives the "is there an unattended booking for this passport today?" lookup.
        cursor.execute("""CREATE INDEX IF NOT EXISTS ix_slot_booking_attended
                          ON slot_booking (passport_id, attended_dt)""")
        log("✅", "  Created index ix_slot_booking_attended", Colors.GREEN)
        return True

    except sqlite3.OperationalError as e:
        log("❌", f"  Failed to add attended_dt column: {e}", Colors.RED)
        raise


def enable_wal_mode(conn):
    """Enable WAL journal mode — MUST run outside a transaction.

    Slot claiming puts a write on the public signup path. Without WAL (readers block the
    writer) and without busy_timeout, concurrent bookings surface as 'database is locked'
    500s. busy_timeout is set per-request in app.py's before_request hook; WAL is persistent
    once set, so it belongs here.
    """
    log("⚡", "POST-TASK: Enabling WAL journal mode", Colors.BLUE)
    try:
        current = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if str(current).lower() == "wal":
            log("⏭️ ", "  WAL mode already enabled", Colors.YELLOW)
            return True
        result = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(result).lower() == "wal":
            log("✅", "  Journal mode set to WAL", Colors.GREEN)
            return True
        log("⚠️ ", f"  Could not switch to WAL (now '{result}') - not fatal", Colors.YELLOW)
        return False
    except sqlite3.Error as e:
        log("⚠️ ", f"  WAL mode change failed: {e} - not fatal", Colors.YELLOW)
        return False


def task45_clear_unmodified_email_copy(cursor):
    """Drop stored email copy that is just a verbatim copy of the old defaults.

    Opening the email template editor saved a full copy of every default into
    Activity.email_templates, whether or not the owner changed anything. That stored copy
    shadows config/email_defaults.json, so an activity would keep the old wording forever
    even after the defaults are rewritten.

    This clears only fields that still hash to a known old default, letting those activities
    inherit the new copy. Anything an owner actually wrote hashes to something else and is
    left exactly as it is. A template key is removed entirely once nothing custom remains.
    """
    log("✔️ ", "TASK 45: Clearing unmodified email copy so new defaults apply", Colors.BLUE)

    if not check_column_exists(cursor, 'activity', 'email_templates'):
        log("⏭️ ", "  activity.email_templates doesn't exist, skipping", Colors.YELLOW)
        return True

    # sha256 of every string shipped as a default before the 2026-08 copy rewrite.
    OLD_DEFAULT_HASHES = {
        "00e26bdff3e046410857e2b8a3306b6bc59f4a45dbb51386f4f890cdfc7a42a2",
        "1cc2ce4a13dd40dbdb6fb9dc8bd1d3e00aa14e55165ffcfff00f6f844f8918b3",
        "1dc49b4fb315886e9fe39e7e3044560ff8e334c849e615bde23254dde7564569",
        "21b620f1e782b2dd5cdd7d466afd5cb4b7c23fef7b0d50363ba2b05e395b0c0d",
        "2471dc639c7efbc7d5d76bfee90f42ae02a129367fb041879f470915a0b7806f",
        "29a354664467eea8379735a285adca347facb6a97218d8a8a21f9b759d199c77",
        "2bfaf9bb4153c909e7c3f30b31672fde86297f19eb9c84dbe815c51ddd991bae",
        "34268494ad22aada8b922c6be0908cb85c96b7baf992f325f545716a95111be3",
        "40ff3d974680f454d3734ced8d2d3715452f8faf8466dd0357b7d07ab6299846",
        "459b77c14690261abaf2ccf847eef84b41d8544f41244c1f1fdd71976e03510d",
        "4a6b3b03879a8b9e35e97890cdc8a6a55812c3a5cc13ca6aace0c65b7c492381",
        "4b45a42f30bbda10200653b7d077b8cb47a851b9b9a4323b8a717bbdc42a03bc",
        "4d3215c9207ea30f24bdcd448b31d627d8ba5acc05d37a155803f622b56695b2",
        "53f286edbd8c837a48814bc5fa829e458bc51eddb132092d77d4f4b77e6da9aa",
        "55f160b7adc64165a3c3dfde4f8e95ab7a5060d67c01caaa01570a430372c215",
        "5d32d66a724f9a2355b4c91c2ea08c12b3d312f5ce3db4276411c1716ea6ee5a",
        "6ed050fa9a10e1cd5a6642640c1100ec871664b1f5764c3e9f7668318c0e3e6c",
        "776c1c0c3b2a5e6a2769d265627850e3ee3d89caafdfc4131a62fa89c1839e2c",
        "8f9f9b08ec0d1a6a81b17a3886ff739659eb2cea7e55d17ed08c44f903b9c5bf",
        "90f7d0a2c6888e56481b623fb0311026f287d036eb7e836ee8b0ed67efa58679",
        "91642b4c20e14149bd4099b0d32e0447037030cc6e8c026a018e1496bd8cc4cc",
        "9a252280c382c83990891599f5215c851816afbf91449ee071ba0757c882108b",
        "a3a9039f592d6506ec9a771b841c5a83c00fc8915730574399517031efebabf4",
        "a50e0610d5145289f9c4b3c6e7a2124a76cfdb0b3dfe5d8930823f539c9e1e2c",
        "a60c212aff3ef587c9cab0bf44e289988753739dbbf8858b5d89ef39d08761fe",
        "a87e203f98bcf0f7e41e28a75cfa6739e9e9f60d74675a8efcec8060f3dc1cc9",
        "ad2da3a59464565c418a8c21b2dc556b62147433edb6dd6f253bd2089e4c1111",
        "b584fb2a6cb2f44561e664d826b1cb244127198b842d49c3e1d93bcb3d168faa",
        "c868172cc0dd4f8f893d3354333aab90910e1b4854adcd8625505a1143f39e31",
        "cc1bf3685fb1339dff278257cb1b7ed1bfa5ba7810437343864629dfd5720577",
        "cda69897212a2c58ee8cfe88e216e84fa3e2d301f692bd77d3f7a2807ac21ac8",
        "e55b338cc63b3ac61fdd5128158c42004a2598dff2930d1273d6f59af48cc695",
        "ee37bea7ea6c9ba7e7dd68733c8ba0bc98a5f005f5cddd4deae47e17dabddf9e",
        "fb4691152e1ccc3a9a019f0560dcc0aba9c150bbb5bca4c77155cb8c56c1cd85",
    }

    # Image and toggle choices are real settings, not copy - never clear them.
    KEEP_KEYS = {'hero_image', 'activity_logo', 'show_qr_code'}

    cursor.execute(
        "SELECT id, name, email_templates FROM activity "
        "WHERE email_templates IS NOT NULL AND email_templates != ''"
    )
    rows = cursor.fetchall()
    if not rows:
        log("⏭️ ", "  No activities with stored email templates", Colors.YELLOW)
        return True

    activities_changed = 0
    fields_cleared = 0
    fields_kept = 0

    for activity_id, activity_name, raw in rows:
        try:
            stored = json.loads(raw)
        except (ValueError, TypeError):
            log("⚠️ ", f"  Activity {activity_id} has unreadable email_templates, skipping", Colors.YELLOW)
            continue

        if not isinstance(stored, dict):
            continue

        changed = False
        for template_key in list(stored.keys()):
            fields = stored.get(template_key)
            if not isinstance(fields, dict):
                continue

            for field in list(fields.keys()):
                if field in KEEP_KEYS:
                    continue
                value = fields.get(field)
                if not isinstance(value, str) or not value.strip():
                    continue
                digest = hashlib.sha256(value.encode('utf-8')).hexdigest()
                if digest in OLD_DEFAULT_HASHES:
                    del fields[field]
                    fields_cleared += 1
                    changed = True
                else:
                    fields_kept += 1

            # Nothing custom left -> drop the key so the activity fully inherits defaults.
            if not any(v for v in fields.values()):
                del stored[template_key]
                changed = True

        if changed:
            cursor.execute(
                "UPDATE activity SET email_templates = ? WHERE id = ?",
                (json.dumps(stored, ensure_ascii=False) if stored else None, activity_id)
            )
            activities_changed += 1
            log("✅", f"  {activity_name}: reset to inherit default copy", Colors.GREEN)

    log("✅", f"  {activities_changed} activity(ies) updated, "
              f"{fields_cleared} default field(s) cleared, "
              f"{fields_kept} customized field(s) preserved", Colors.GREEN)
    return True


def task46_consolidate_admin_message(cursor):
    """Collapse the legacy intro_text/custom_message/conclusion_text trio into one
    admin_message field, per stored template.

    The email admin editor used to expose three separate fields; they're now one. The app's
    read path (utils.consolidate_admin_message) already folds the old shape into
    admin_message at render/edit time, so this isn't required for correctness — but it's the
    same one-time DB-wide sweep task45 did for the same JSON column, so activities aren't
    left carrying dead fields indefinitely, waiting on someone to open the editor and save.
    """
    log("✔️ ", "TASK 46: Consolidating admin_message field", Colors.BLUE)

    if not check_column_exists(cursor, 'activity', 'email_templates'):
        log("⏭️ ", "  activity.email_templates doesn't exist, skipping", Colors.YELLOW)
        return True

    cursor.execute(
        "SELECT id, name, email_templates FROM activity "
        "WHERE email_templates IS NOT NULL AND email_templates != ''"
    )
    rows = cursor.fetchall()
    if not rows:
        log("⏭️ ", "  No activities with stored email templates", Colors.YELLOW)
        return True

    legacy_keys = ('intro_text', 'custom_message', 'conclusion_text')
    activities_changed = 0
    templates_changed = 0

    for activity_id, activity_name, raw in rows:
        try:
            stored = json.loads(raw)
        except (ValueError, TypeError):
            log("⚠️ ", f"  Activity {activity_id} has unreadable email_templates, skipping", Colors.YELLOW)
            continue

        if not isinstance(stored, dict):
            continue

        changed = False
        for template_key, fields in stored.items():
            if not isinstance(fields, dict):
                continue
            if not any(key in fields for key in legacy_keys):
                continue

            if not fields.get('admin_message'):
                parts = [fields.get(k) or '' for k in ('intro_text', 'custom_message', 'conclusion_text')]
                admin_message = ''.join(parts)
                if admin_message:
                    fields['admin_message'] = admin_message

            for key in legacy_keys:
                fields.pop(key, None)

            templates_changed += 1
            changed = True

        if changed:
            cursor.execute(
                "UPDATE activity SET email_templates = ? WHERE id = ?",
                (json.dumps(stored, ensure_ascii=False), activity_id)
            )
            activities_changed += 1
            log("✅", f"  {activity_name}: consolidated to admin_message", Colors.GREEN)

    log("✅", f"  {activities_changed} activity(ies) updated, "
              f"{templates_changed} template(s) consolidated", Colors.GREEN)
    return True


def task47_drop_legacy_chat_tables(cursor):
    """Remove conversation tables used only by the discarded chatbot backend.

    Wayne is stateless and retains only QueryLog for auditing. DROP IF EXISTS
    keeps this safe for both older databases and installations where the legacy
    Alembic cleanup had already removed these tables.
    """
    log("🧹", "TASK 47: Removing legacy chatbot tables", Colors.BLUE)
    for table_name in ("chat_message", "chat_usage", "chat_conversation"):
        cursor.execute(f"DROP TABLE IF EXISTS {table_name}")
        log("✅", f"  Removed {table_name} if present", Colors.GREEN)
    return True


def task48_add_user_autocomplete_index(cursor):
    """Index customer names for bounded, case-insensitive autocomplete searches."""
    log("🔎", "TASK 48: Adding customer autocomplete index", Colors.BLUE)

    if not check_table_exists(cursor, "user"):
        log("⏭️ ", "  user table doesn't exist, skipping", Colors.YELLOW)
        return True

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS ix_user_name_nocase ON user (name COLLATE NOCASE)"
    )
    log("✅", "  Customer autocomplete index is ready", Colors.GREEN)
    return True


def task49_add_activity_show_in_shop(cursor):
    """Add show_in_shop to activity table (controls visibility on the public /shop page)"""
    log("🛍️ ", "TASK 49: Adding show_in_shop to activity table", Colors.BLUE)

    if not check_table_exists(cursor, 'activity'):
        log("⏭️ ", "  activity table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'activity', 'show_in_shop'):
        log("⏭️ ", "  Column 'show_in_shop' already exists", Colors.YELLOW)
        return True

    cursor.execute("ALTER TABLE activity ADD COLUMN show_in_shop BOOLEAN NOT NULL DEFAULT 0")
    log("✅", "  Added column 'show_in_shop'", Colors.GREEN)
    return True


def task50_add_product_table(cursor):
    """Add product table (simple shop items: name, photo, price — no inventory tracking)"""
    log("🛍️ ", "TASK 50: Adding product table", Colors.BLUE)

    if check_table_exists(cursor, 'product'):
        log("⏭️ ", "  product table already exists", Colors.YELLOW)
        return True

    cursor.execute("""
        CREATE TABLE product (
            id INTEGER NOT NULL PRIMARY KEY,
            name VARCHAR(150) NOT NULL,
            description TEXT,
            photo_filename VARCHAR(255),
            price FLOAT NOT NULL DEFAULT 0.0,
            size_label VARCHAR(100),
            active BOOLEAN NOT NULL DEFAULT 1,
            created_by INTEGER,
            created_dt DATETIME,
            FOREIGN KEY(created_by) REFERENCES admin (id)
        )
    """)
    log("✅", "  Created product table", Colors.GREEN)
    return True


def task51_add_order_table(cursor):
    """Add shop_order table (a purchase of a Product — product name/price snapshotted at order time).

    Named shop_order, not order: "order" is a reserved SQL keyword and Wayne (the AI
    chatbot) generates raw SQL against these table names.
    """
    log("🧾", "TASK 51: Adding shop_order table", Colors.BLUE)

    if check_table_exists(cursor, 'shop_order'):
        log("⏭️ ", "  shop_order table already exists", Colors.YELLOW)
        if not check_column_exists(cursor, 'shop_order', 'size'):
            cursor.execute("ALTER TABLE shop_order ADD COLUMN size VARCHAR(50)")
            log("✅", "  Added column 'size' to existing shop_order table", Colors.GREEN)
        return True

    cursor.execute("""
        CREATE TABLE shop_order (
            id INTEGER NOT NULL PRIMARY KEY,
            order_code VARCHAR(20) UNIQUE,
            product_id INTEGER,
            product_name VARCHAR(150) NOT NULL,
            unit_price FLOAT NOT NULL DEFAULT 0.0,
            quantity INTEGER NOT NULL DEFAULT 1,
            amount FLOAT NOT NULL DEFAULT 0.0,
            size VARCHAR(50),
            buyer_name VARCHAR(150) NOT NULL,
            buyer_email VARCHAR(150),
            buyer_phone VARCHAR(20),
            notes TEXT,
            payment_method VARCHAR(20) DEFAULT 'interac',
            stripe_checkout_session_id VARCHAR(255),
            status VARCHAR(20) DEFAULT 'awaiting_payment',
            created_dt DATETIME,
            paid_at DATETIME,
            FOREIGN KEY(product_id) REFERENCES product (id) ON DELETE SET NULL
        )
    """)
    log("✅", "  Created shop_order table", Colors.GREEN)

    cursor.execute("CREATE INDEX ix_shop_order_status ON shop_order (status)")
    cursor.execute("CREATE INDEX ix_shop_order_product_id ON shop_order (product_id)")
    log("✅", "  Created shop_order indexes", Colors.GREEN)
    return True


def task52_add_ebank_payment_matched_order(cursor):
    """Add matched_order_id to ebank_payment (lets the Interac bot match shop orders too)"""
    log("🔗", "TASK 52: Adding matched_order_id to ebank_payment table", Colors.BLUE)

    if not check_table_exists(cursor, 'ebank_payment'):
        log("⏭️ ", "  ebank_payment table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_column_exists(cursor, 'ebank_payment', 'matched_order_id'):
        log("⏭️ ", "  Column 'matched_order_id' already exists", Colors.YELLOW)
        return True

    cursor.execute("ALTER TABLE ebank_payment ADD COLUMN matched_order_id INTEGER REFERENCES shop_order (id)")
    log("✅", "  Added column 'matched_order_id'", Colors.GREEN)
    return True


def task53_add_cart_order_table(cursor):
    """Add cart_order table (the parent record for a multi-item shop checkout — one buyer,
    one payment, one or more Order/Signup line items) and link shop_order/signup/ebank_payment
    to it. Matches Alembic revision 206e67970b9a."""
    log("🛒", "TASK 53: Adding cart_order table for multi-item shop checkout", Colors.BLUE)

    if not check_table_exists(cursor, 'cart_order'):
        cursor.execute("""
            CREATE TABLE cart_order (
                id INTEGER NOT NULL PRIMARY KEY,
                cart_code VARCHAR(20) UNIQUE,
                buyer_name VARCHAR(150) NOT NULL,
                buyer_email VARCHAR(150),
                buyer_phone VARCHAR(20),
                payment_method VARCHAR(20) DEFAULT 'interac',
                stripe_checkout_session_id VARCHAR(255),
                total_amount FLOAT NOT NULL DEFAULT 0.0,
                status VARCHAR(20) DEFAULT 'awaiting_payment',
                created_dt DATETIME,
                paid_at DATETIME
            )
        """)
        cursor.execute("CREATE INDEX ix_cart_order_status ON cart_order (status)")
        log("✅", "  Created cart_order table", Colors.GREEN)
    else:
        log("⏭️ ", "  cart_order table already exists", Colors.YELLOW)

    if check_table_exists(cursor, 'shop_order') and not check_column_exists(cursor, 'shop_order', 'cart_order_id'):
        cursor.execute("ALTER TABLE shop_order ADD COLUMN cart_order_id INTEGER REFERENCES cart_order (id)")
        cursor.execute("CREATE INDEX ix_shop_order_cart_order_id ON shop_order (cart_order_id)")
        log("✅", "  Added column 'cart_order_id' to shop_order", Colors.GREEN)
    else:
        log("⏭️ ", "  shop_order.cart_order_id already exists (or table missing)", Colors.YELLOW)

    if check_table_exists(cursor, 'signup') and not check_column_exists(cursor, 'signup', 'cart_order_id'):
        cursor.execute("ALTER TABLE signup ADD COLUMN cart_order_id INTEGER REFERENCES cart_order (id)")
        cursor.execute("CREATE INDEX ix_signup_cart_order_id ON signup (cart_order_id)")
        log("✅", "  Added column 'cart_order_id' to signup", Colors.GREEN)
    else:
        log("⏭️ ", "  signup.cart_order_id already exists (or table missing)", Colors.YELLOW)

    if check_table_exists(cursor, 'ebank_payment') and not check_column_exists(cursor, 'ebank_payment', 'matched_cart_order_id'):
        cursor.execute("ALTER TABLE ebank_payment ADD COLUMN matched_cart_order_id INTEGER REFERENCES cart_order (id)")
        log("✅", "  Added column 'matched_cart_order_id' to ebank_payment", Colors.GREEN)
    else:
        log("⏭️ ", "  ebank_payment.matched_cart_order_id already exists (or table missing)", Colors.YELLOW)

    return True


# ============================================================================
# TASK 54: Add Remaining Performance Indexes
# ============================================================================
def task54_add_more_performance_indexes(cursor):
    """Add indexes on columns filtered on every request (sidebar counts, dashboard,
    passport list) that task31 didn't cover: Passport.paid/uses_remaining and
    EbankPayment.result/EmailLog.result, both filtered with no index on every page load."""
    log("⚡", "TASK 54: Adding remaining performance indexes", Colors.BLUE)

    indexes = [
        ("ix_passport_paid",           "CREATE INDEX IF NOT EXISTS ix_passport_paid ON passport (paid)"),
        ("ix_passport_uses_remaining", "CREATE INDEX IF NOT EXISTS ix_passport_uses_remaining ON passport (uses_remaining)"),
        ("ix_ebank_payment_result",    "CREATE INDEX IF NOT EXISTS ix_ebank_payment_result ON ebank_payment (result)"),
        ("ix_email_log_result",        "CREATE INDEX IF NOT EXISTS ix_email_log_result ON email_log (result)"),
    ]

    for name, sql in indexes:
        cursor.execute(sql)
        log("✅", f"  Index {name} created (or already existed)", Colors.GREEN)

    return True


def task55_financial_views_with_products(cursor):
    """Recreate both financial views so shop product sales appear in the financials, and fix
    unpaid passports being dropped from accounts receivable.

    Two changes:

    1. Products. shop_order rows have no activity_id — a t-shirt belongs to the shop, not to an
       activity — so they enter the month spine with a NULL activity, the activity join becomes
       a LEFT JOIN, and the NULL case is labelled 'Boutique'. Without the LEFT JOIN the inner
       join would delete every product row. The product CTEs attach by month only and are gated
       on `activity_id IS NULL`, because NULL = NULL is never true in SQL.

    2. Accounts receivable fix. all_month_activity had no branch for unpaid passports, so an
       unpaid passport was silently dropped whenever its activity had no other transaction in
       the same month — the month/activity pair never entered the spine. Verified on seeded data
       (test/financial/): AR reported 120.00 where the passports totalled 170.00, and on real
       data $100 of receivables was missing.

    Order statuses that count as paid: paid, ready, picked_up. awaiting_payment is a receivable.
    cancelled is excluded entirely.
    """
    log("📊", "TASK 55: Financial views — product sales + receivables fix", Colors.BLUE)

    cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")
    cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
    log("🗑️", "  Dropped existing financial views", Colors.YELLOW)

    cursor.execute("""
        CREATE VIEW monthly_financial_summary AS
        WITH
        all_month_activity AS (
            -- passport cash months (exclude Stripe — tracked via Income instead)
            SELECT DISTINCT strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month, activity_id
            FROM passport
            WHERE paid = 1
              AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')

            UNION

            -- Unpaid passports (AR). Without this branch an unpaid passport is dropped whenever
            -- its activity has no other transaction in the same month. Must use the same date
            -- expression as monthly_passports_ar below or the join misses again.
            SELECT DISTINCT strftime('%Y-%m', created_dt) as month, activity_id
            FROM passport WHERE paid = 0

            UNION
            SELECT DISTINCT strftime('%Y-%m', date) as month, activity_id FROM income
            UNION
            -- Paid expenses enter the spine under their PAYMENT month, matching
            -- monthly_expenses_cash below. Using `date` here left a late-settled bill with no
            -- spine row in the month it was actually paid, so the cost vanished from the join.
            SELECT DISTINCT strftime('%Y-%m', COALESCE(payment_date, date)) as month, activity_id
            FROM expense WHERE payment_status = 'paid'
            UNION
            SELECT DISTINCT strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                   activity_id
            FROM expense WHERE payment_status = 'unpaid'

            UNION

            -- Product sales enter with a NULL activity and are labelled 'Boutique' below.
            SELECT DISTINCT strftime('%Y-%m', COALESCE(paid_at, created_dt)) as month, NULL as activity_id
            FROM shop_order
            WHERE status IN ('paid','ready','picked_up')

            UNION

            SELECT DISTINCT strftime('%Y-%m', created_dt) as month, NULL as activity_id
            FROM shop_order WHERE status = 'awaiting_payment'
        ),
        monthly_products_cash AS (
            SELECT strftime('%Y-%m', COALESCE(paid_at, created_dt)) as month, SUM(amount) as product_sales_cash
            FROM shop_order
            WHERE status IN ('paid','ready','picked_up')
            GROUP BY month
        ),
        monthly_products_ar AS (
            SELECT strftime('%Y-%m', created_dt) as month, SUM(amount) as product_sales_ar
            FROM shop_order WHERE status = 'awaiting_payment'
            GROUP BY month
        ),
        monthly_passports_cash AS (
            SELECT strftime('%Y-%m', COALESCE(paid_date, created_dt)) as month, activity_id,
                   SUM(sold_amt) as passport_sales_cash
            FROM passport
            WHERE paid = 1
              AND (marked_paid_by IS NULL OR marked_paid_by NOT LIKE 'stripe%')
            GROUP BY month, activity_id
        ),
        monthly_passports_ar AS (
            SELECT strftime('%Y-%m', created_dt) as month, activity_id,
                   SUM(sold_amt) as passport_sales_ar
            FROM passport WHERE paid = 0
            GROUP BY month, activity_id
        ),
        monthly_income_cash AS (
            SELECT strftime('%Y-%m', date) as month, activity_id,
                   SUM(amount) as other_income_cash
            FROM income WHERE payment_status = 'received'
            GROUP BY month, activity_id
        ),
        monthly_income_ar AS (
            SELECT strftime('%Y-%m', date) as month, activity_id,
                   SUM(amount) as other_income_ar
            FROM income WHERE payment_status = 'pending'
            GROUP BY month, activity_id
        ),
        -- A paid expense belongs to the month it was PAID, not the month it was invoiced.
        -- Bucketing by `date` meant settling a January bill in June filed the cost back in
        -- January, silently restating a closed month. payment_date is what the "mark paid"
        -- action stamps; `date` is the fallback for rows paid before that was recorded.
        monthly_expenses_cash AS (
            SELECT strftime('%Y-%m', COALESCE(payment_date, date)) as month, activity_id,
                   SUM(amount) as expenses_cash
            FROM expense WHERE payment_status = 'paid'
            GROUP BY strftime('%Y-%m', COALESCE(payment_date, date)), activity_id
        ),
        -- Unpaid expenses use their effective date (payment_date > due_date > date)
        monthly_expenses_ap AS (
            SELECT strftime('%Y-%m', COALESCE(payment_date, due_date, date)) as month,
                   activity_id, SUM(amount) as expenses_ap
            FROM expense WHERE payment_status = 'unpaid'
            GROUP BY strftime('%Y-%m', COALESCE(payment_date, due_date, date)), activity_id
        )
        SELECT
            ma.month,
            ma.activity_id,
            CASE
                WHEN ma.activity_id IS NULL THEN 'Boutique'
                ELSE COALESCE(a.name, 'Deleted activity #' || ma.activity_id)
            END as account,

            COALESCE(pc.passport_sales_cash, 0) as passport_sales,
            COALESCE(ic.other_income_cash, 0) as other_income,
            COALESCE(prc.product_sales_cash, 0) as product_sales,
            COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0)
                + COALESCE(prc.product_sales_cash, 0) as cash_received,
            COALESCE(ec.expenses_cash, 0) as cash_paid,
            (COALESCE(pc.passport_sales_cash, 0) + COALESCE(ic.other_income_cash, 0)
                + COALESCE(prc.product_sales_cash, 0) - COALESCE(ec.expenses_cash, 0)) as net_cash_flow,

            COALESCE(par.passport_sales_ar, 0) as passport_ar,
            COALESCE(iar.other_income_ar, 0) as other_income_ar,
            COALESCE(pra.product_sales_ar, 0) as product_ar,
            COALESCE(par.passport_sales_ar, 0) + COALESCE(iar.other_income_ar, 0)
                + COALESCE(pra.product_sales_ar, 0) as accounts_receivable,
            COALESCE(eap.expenses_ap, 0) as accounts_payable,

            (COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
             COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0) +
             COALESCE(prc.product_sales_cash, 0) + COALESCE(pra.product_sales_ar, 0)) as total_revenue,
            (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0)) as total_expenses,
            ((COALESCE(pc.passport_sales_cash, 0) + COALESCE(par.passport_sales_ar, 0) +
              COALESCE(ic.other_income_cash, 0) + COALESCE(iar.other_income_ar, 0) +
              COALESCE(prc.product_sales_cash, 0) + COALESCE(pra.product_sales_ar, 0)) -
             (COALESCE(ec.expenses_cash, 0) + COALESCE(eap.expenses_ap, 0))) as net_income

        FROM all_month_activity ma
        LEFT JOIN activity a ON ma.activity_id = a.id
        LEFT JOIN monthly_passports_cash pc ON ma.month = pc.month AND ma.activity_id = pc.activity_id
        LEFT JOIN monthly_passports_ar par ON ma.month = par.month AND ma.activity_id = par.activity_id
        LEFT JOIN monthly_income_cash ic ON ma.month = ic.month AND ma.activity_id = ic.activity_id
        LEFT JOIN monthly_income_ar iar ON ma.month = iar.month AND ma.activity_id = iar.activity_id
        LEFT JOIN monthly_expenses_cash ec ON ma.month = ec.month AND ma.activity_id = ec.activity_id
        LEFT JOIN monthly_expenses_ap eap ON ma.month = eap.month AND ma.activity_id = eap.activity_id
        -- Product CTEs have no activity to join on (NULL = NULL is never true), so they attach
        -- by month and are gated to the Boutique row.
        LEFT JOIN monthly_products_cash prc ON ma.month = prc.month AND ma.activity_id IS NULL
        LEFT JOIN monthly_products_ar  pra ON ma.month = pra.month AND ma.activity_id IS NULL
        ORDER BY ma.month DESC, account
    """)
    log("✅", "  monthly_financial_summary created (product_sales, product_ar)", Colors.GREEN)

    cursor.execute("""
        CREATE VIEW monthly_transactions_detail AS
        SELECT
            strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
            a.name as project,
            'Income' as transaction_type,
            COALESCE(p.paid_date, p.created_dt) as transaction_date,
            'Passport Sales' as account,
            u.name as customer,
            NULL as vendor,
            CASE
                WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                     || CASE p.payment_method
                            WHEN 'cash' THEN 'Cash'
                            WHEN 'pos' THEN 'POS/TPV'
                            WHEN 'cheque' THEN 'Cheque'
                        END
                WHEN p.payment_method = 'interac'
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END || 'E-Transfer'
                ELSE p.notes
            END as memo,
            p.pass_code AS passport_number,
            p.sold_amt as amount,
            CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
            COALESCE(p.marked_paid_by, 'Passport System') as entered_by
        FROM passport p
        LEFT JOIN activity a ON p.activity_id = a.id
        LEFT JOIN user u ON p.user_id = u.id
        WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

        UNION ALL

        SELECT
            strftime('%Y-%m', i.date) as month,
            a.name as project,
            'Income' as transaction_type,
            i.date as transaction_date,
            i.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE i.note
            END as memo,
            p_stripe.pass_code AS passport_number,
            i.amount,
            CASE
                WHEN i.payment_status = 'received' THEN 'Paid'
                WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            COALESCE(i.created_by, 'System') as entered_by
        FROM income i
        LEFT JOIN activity a ON i.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.income_id = i.id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        WHERE i.payment_status IN ('received', 'pending')

        UNION ALL

        SELECT
            strftime('%Y-%m', CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END) as month,
            a.name as project,
            'Expense' as transaction_type,
            CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END as transaction_date,
            e.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE e.description
            END as memo,
            p_stripe.pass_code AS passport_number,
            e.amount,
            CASE
                WHEN e.payment_status = 'paid' THEN 'Paid'
                WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                ELSE 'Unpaid (AP)'
            END as payment_status,
            COALESCE(e.created_by, 'System') as entered_by
        FROM expense e
        LEFT JOIN activity a ON e.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        WHERE e.payment_status IN ('paid', 'unpaid')

        UNION ALL

        -- Product sales. No activity join: a product belongs to the shop, so the project is the
        -- literal 'Boutique'.
        SELECT
            strftime('%Y-%m', COALESCE(o.paid_at, o.created_dt)) as month,
            'Boutique' as project,
            'Income' as transaction_type,
            COALESCE(o.paid_at, o.created_dt) as transaction_date,
            'Product Sales' as account,
            o.buyer_name as customer,
            NULL as vendor,
            o.quantity || ' x ' || o.product_name as memo,
            o.order_code AS passport_number,
            o.amount,
            CASE
                WHEN o.status IN ('paid','ready','picked_up') THEN 'Paid'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            'Shop System' as entered_by
        FROM shop_order o
        WHERE o.status IN ('awaiting_payment','paid','ready','picked_up')

        ORDER BY month DESC, transaction_date DESC
    """)
    log("✅", "  monthly_transactions_detail created (Boutique branch)", Colors.GREEN)

    return True


def task56_transactions_detail_add_keys(cursor):
    """Add activity_id, source_type, record_id and receipt_filename to
    monthly_transactions_detail so every money screen can read the view instead of rolling its
    own SQL over the raw tables.

    Why each column:

      activity_id      the view's only activity key was `project`, the activity NAME, and names
                       are not unique (a real tenant has two activities both called "Cours de
                       Wing Foil"). Filtering a per-activity figure by name silently merges them.
      source_type      'passport' | 'income' | 'expense' | 'product' — which table the row is from.
      record_id        that row's id in its own table.
      receipt_filename income/expense receipts, so the ZIP export can attach documents without a
                       second bespoke query. NULL for passports and products, which have none.

    Product rows carry activity_id NULL: a t-shirt belongs to the shop, not to an activity.

    Purely additive — no existing column changes, so every figure the view reports stays
    identical. Consumers unblocked: the ZIP export (app.py), the revenue sparkline (utils.py)
    and Wayne's payment_summary.
    """
    log("📊", "TASK 56: Detail view — activity_id, source_type, record_id, receipt_filename",
        Colors.BLUE)

    cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")

    cursor.execute("""
        CREATE VIEW monthly_transactions_detail AS
        SELECT
            strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
            COALESCE(a.name, 'Deleted activity #' || p.activity_id) as project,
            a.id as activity_id,
            'passport' as source_type,
            p.id as record_id,
            NULL as receipt_filename,
            'Income' as transaction_type,
            COALESCE(p.paid_date, p.created_dt) as transaction_date,
            'Passport Sales' as account,
            u.name as customer,
            NULL as vendor,
            CASE
                WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                     || CASE p.payment_method
                            WHEN 'cash' THEN 'Cash'
                            WHEN 'pos' THEN 'POS/TPV'
                            WHEN 'cheque' THEN 'Cheque'
                        END
                WHEN p.payment_method = 'interac'
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END || 'E-Transfer'
                ELSE p.notes
            END as memo,
            p.pass_code AS passport_number,
            p.sold_amt as amount,
            CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
            COALESCE(p.marked_paid_by, 'Passport System') as entered_by
        FROM passport p
        LEFT JOIN activity a ON p.activity_id = a.id
        LEFT JOIN user u ON p.user_id = u.id
        WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

        UNION ALL

        SELECT
            strftime('%Y-%m', i.date) as month,
            COALESCE(a.name, 'Deleted activity #' || i.activity_id) as project,
            a.id as activity_id,
            'income' as source_type,
            i.id as record_id,
            i.receipt_filename,
            'Income' as transaction_type,
            i.date as transaction_date,
            i.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE i.note
            END as memo,
            p_stripe.pass_code AS passport_number,
            i.amount,
            CASE
                WHEN i.payment_status = 'received' THEN 'Paid'
                WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            COALESCE(i.created_by, 'System') as entered_by
        FROM income i
        LEFT JOIN activity a ON i.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.income_id = i.id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        WHERE i.payment_status IN ('received', 'pending')

        UNION ALL

        SELECT
            strftime('%Y-%m', CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END) as month,
            COALESCE(a.name, 'Deleted activity #' || e.activity_id) as project,
            a.id as activity_id,
            'expense' as source_type,
            e.id as record_id,
            e.receipt_filename,
            'Expense' as transaction_type,
            CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END as transaction_date,
            e.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE e.description
            END as memo,
            p_stripe.pass_code AS passport_number,
            e.amount,
            CASE
                WHEN e.payment_status = 'paid' THEN 'Paid'
                WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                ELSE 'Unpaid (AP)'
            END as payment_status,
            COALESCE(e.created_by, 'System') as entered_by
        FROM expense e
        LEFT JOIN activity a ON e.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        WHERE e.payment_status IN ('paid', 'unpaid')

        UNION ALL

        -- Product sales. activity_id is NULL: a product belongs to the shop, not an activity,
        -- so the project is the literal 'Boutique'.
        SELECT
            strftime('%Y-%m', COALESCE(o.paid_at, o.created_dt)) as month,
            'Boutique' as project,
            NULL as activity_id,
            'product' as source_type,
            o.id as record_id,
            NULL as receipt_filename,
            'Income' as transaction_type,
            COALESCE(o.paid_at, o.created_dt) as transaction_date,
            'Product Sales' as account,
            o.buyer_name as customer,
            NULL as vendor,
            o.quantity || ' x ' || o.product_name as memo,
            o.order_code AS passport_number,
            o.amount,
            CASE
                WHEN o.status IN ('paid','ready','picked_up') THEN 'Paid'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            'Shop System' as entered_by
        FROM shop_order o
        WHERE o.status IN ('awaiting_payment','paid','ready','picked_up')

        ORDER BY month DESC, transaction_date DESC
    """)
    log("✅", "  monthly_transactions_detail recreated with activity_id/source_type/record_id/receipt_filename",
        Colors.GREEN)

    # Smoke-test both views before declaring success. SQLite validates NOTHING at CREATE VIEW
    # time — a view over a missing table or column is created happily and only explodes the
    # first time someone opens the Financials page. Querying them here turns a silent bad
    # migration into a loud rollback while the whole script is still in its transaction.
    for view_name in ("monthly_financial_summary", "monthly_transactions_detail"):
        try:
            cursor.execute(f"SELECT COUNT(*) FROM {view_name}")
            cursor.fetchone()
        except Exception as exc:
            log("❌", f"  {view_name} was created but is not queryable: {exc}", Colors.RED)
            raise

    # Both views must report the same revenue — they are two presentations of one ledger, and
    # a mismatch means one of them is dropping rows the other keeps (that class of bug once hid
    # $100 of receivables here).
    cursor.execute("SELECT COALESCE(SUM(total_revenue), 0) FROM monthly_financial_summary")
    summary_revenue = cursor.fetchone()[0] or 0
    cursor.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM monthly_transactions_detail
        WHERE transaction_type = 'Income'
    """)
    detail_revenue = cursor.fetchone()[0] or 0
    if abs(float(summary_revenue) - float(detail_revenue)) > 0.01:
        log("❌", f"  Views disagree: summary ${summary_revenue:,.2f} vs detail ${detail_revenue:,.2f}",
            Colors.RED)
        raise RuntimeError(
            f"Financial views disagree after migration: monthly_financial_summary reports "
            f"{summary_revenue:.2f} but monthly_transactions_detail reports {detail_revenue:.2f}"
        )
    log("✅", f"  Both views queryable and reconciled at ${float(summary_revenue):,.2f}", Colors.GREEN)

    return True


# ============================================================================
# TASK 57: Merge duplicate shop-cart signups from the pre-fix quantity bug
# ============================================================================
def task57_merge_duplicate_shop_cart_signups(cursor):
    """Merge pre-existing duplicate Signup rows left behind by the shop-cart quantity bug
    (fix-shop-cart-passport-quantity.md): before the fix, /shop/activity/<id> had no quantity
    field, so buying N tickets meant clicking "Add to cart" N times, and checkout turned each
    click into its own Signup row (each with its own freshly-created duplicate User row) —
    e.g. 5 identical "Yan Marechal" signups at $40 instead of one at $200 with
    requested_sessions=5. The fix stops this going forward; this task cleans up what the bug
    already left behind.

    Only merges UNPAID duplicates (no Passport created yet) — merging already-paid duplicates
    would mean combining separate Passports/uses_remaining, which is riskier and out of scope
    here (see fix-shop-cart-passport-quantity.md's own "Rollout" note).

    Detection: unpaid Signup rows sharing the same (cart_order_id, activity_id,
    passport_type_id), where cart_order_id is set (i.e. came from a shop-cart checkout, not
    the standalone /signup/<id> flow) and every row's linked User has the SAME normalized
    name + email. That last check is the safety guard — two different real people could in
    theory have bought the same passport type in the same cart before the quantity fix existed
    (the only way to sign up 2 people at once was clicking "Add to cart" twice), so this only
    merges rows that are actually the same person entered repeatedly, matching what real
    duplicate data looks like (identical name/email/phone).

    The oldest row (lowest id) in each group survives, with requested_sessions and
    requested_amount summed across the group; the other rows are deleted. Their now-orphaned
    duplicate User rows are deliberately left in place (not deleted) rather than chasing every
    FK that might reference a user — lower risk, and they become invisible once their signup
    is gone.

    Idempotent: running it again finds no qualifying groups (each survivor is now alone in its
    (cart_order_id, activity_id, passport_type_id) group) and changes nothing.
    """
    log("🧹", "TASK 57: Merging duplicate shop-cart signups (pre-fix quantity bug)", Colors.BLUE)

    if not check_table_exists(cursor, 'signup'):
        log("⏭️ ", "  Table 'signup' doesn't exist, skipping", Colors.YELLOW)
        return True
    if not check_column_exists(cursor, 'signup', 'cart_order_id'):
        log("⏭️ ", "  Column 'cart_order_id' doesn't exist on signup yet, skipping", Colors.YELLOW)
        return True

    cursor.execute("""
        SELECT s.id, s.user_id, s.cart_order_id, s.activity_id, s.passport_type_id,
               s.requested_sessions, s.requested_amount, u.name, u.email
        FROM signup s
        JOIN user u ON u.id = s.user_id
        WHERE s.cart_order_id IS NOT NULL
          AND s.passport_id IS NULL
        ORDER BY s.cart_order_id, s.activity_id, s.passport_type_id, s.id ASC
    """)
    rows = cursor.fetchall()

    def normalize(text):
        return (text or "").strip().lower()

    groups = {}
    for row in rows:
        (signup_id, user_id, cart_order_id, activity_id, passport_type_id,
         requested_sessions, requested_amount, user_name, user_email) = row
        key = (cart_order_id, activity_id, passport_type_id)
        groups.setdefault(key, []).append({
            "id": signup_id,
            "user_id": user_id,
            "requested_sessions": requested_sessions or 1,
            "requested_amount": requested_amount or 0.0,
            "name": normalize(user_name),
            "email": normalize(user_email),
        })

    groups_merged = 0
    rows_removed = 0

    for key, members in groups.items():
        if len(members) < 2:
            continue
        identities = {(m["name"], m["email"]) for m in members}
        if len(identities) != 1:
            # Different people shared this cart/activity/passport-type combo (the only way
            # to sign up 2 different people at once before the quantity fix) — not a
            # duplicate-bug artifact, leave every row untouched.
            continue

        survivor, *duplicates = members  # already ordered by id ASC
        total_sessions = sum(m["requested_sessions"] for m in members)
        total_amount = sum(m["requested_amount"] for m in members)

        cursor.execute(
            "UPDATE signup SET requested_sessions = ?, requested_amount = ? WHERE id = ?",
            (total_sessions, total_amount, survivor["id"]),
        )
        duplicate_ids = [m["id"] for m in duplicates]
        cursor.executemany("DELETE FROM signup WHERE id = ?", [(did,) for did in duplicate_ids])

        groups_merged += 1
        rows_removed += len(duplicate_ids)
        log("✅", f"  Merged {len(members)} duplicate signup(s) for {survivor['name'] or survivor['email']!r} "
                  f"(cart_order_id={key[0]}, activity_id={key[1]}) into signup id={survivor['id']}: "
                  f"requested_sessions={total_sessions}, requested_amount={total_amount}", Colors.GREEN)

    if groups_merged:
        log("📊", f"  Summary: {groups_merged} duplicate group(s) merged, {rows_removed} duplicate signup row(s) removed")
    else:
        log("✅", "  No duplicate shop-cart signup groups found — nothing to merge", Colors.GREEN)

    return True


# ============================================================================
# TASK 58: Force true AUTOINCREMENT on id-derived payment-reference-code tables
# ============================================================================
def task58_enforce_autoincrement_on_code_tables(cursor):
    """cart_order.cart_code, signup.signup_code and shop_order.order_code are all built as
    f"PREFIX-{row.id:07d}" — a plain SQLite `INTEGER PRIMARY KEY` allocates the next id as
    max(existing id) + 1, recomputed fresh at insert time, not a persistent counter. A DB
    restore (or any future row deletion) that removes the row holding a table's current max
    id makes the next insert reissue that same id — and therefore the same public
    payment-matching reference code, to a different order/signup. True SQLite AUTOINCREMENT
    (`INTEGER PRIMARY KEY AUTOINCREMENT`) makes SQLite track the high-water mark in its own
    `sqlite_sequence` table so it can't regress from row deletion (a restore can still roll
    the whole file — and sqlite_sequence with it — back to an earlier snapshot; that residual
    gap is closed separately by the app-level code_watermarks.json watermark, not by this
    migration).

    SQLite can't ALTER a table to add AUTOINCREMENT after creation, so each table is
    recreated (rename old -> create new with AUTOINCREMENT -> copy rows -> recreate indexes
    -> drop old), preserving every existing row's id and code exactly as-is — this is a
    structural fix only, it renumbers nothing.

    Idempotent: skipped per-table if that table's stored CREATE TABLE SQL already contains
    AUTOINCREMENT.

    The rename step runs under PRAGMA legacy_alter_table = ON — see the comment at the top of
    the body. Without it SQLite rewrites other tables' FOREIGN KEY clauses to follow the
    rename, and task59 below has to clean up after it.
    """
    log("🔒", "TASK 58: Enforcing AUTOINCREMENT on cart_order/signup/shop_order", Colors.BLUE)

    def already_autoincrement(table_name):
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
        )
        row = cursor.fetchone()
        return bool(row and row[0] and "AUTOINCREMENT" in row[0].upper())

    def recreate_indexes(table_name, index_defs):
        for index_sql in index_defs:
            cursor.execute(index_sql)

    cursor.execute("PRAGMA foreign_keys = OFF")
    # On SQLite >= 3.25, "ALTER TABLE x RENAME TO x_old" rewrites every reference to x in
    # OTHER objects' stored SQL to follow the rename — including the FOREIGN KEY clauses of
    # unrelated tables. Those tables then point at x_old, which is dropped a few statements
    # later, leaving a dangling FK: every later write to them dies with
    # "no such table: main.x_old" as soon as PRAGMA foreign_keys is ON (app.py does that per
    # request). That is how slot_booking/stripe_transaction/ebank_payment got broken and made
    # activity deletion 500. legacy_alter_table = ON restores the pre-3.25 behaviour, where
    # RENAME touches nothing but the table itself — which is exactly what a rebuild wants.
    cursor.execute("PRAGMA legacy_alter_table = ON")
    any_migrated = False

    # monthly_transactions_detail/monthly_financial_summary read from signup/shop_order —
    # SQLite's ALTER TABLE RENAME auto-rewrites view bodies to follow the rename, which
    # leaves them referencing a "_old" table that gets dropped a moment later. Drop them
    # first and rebuild with task55/task56's own (already-idempotent) definitions once the
    # table recreation below is done, rather than hand-duplicating view SQL here.
    cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")
    cursor.execute("DROP VIEW IF EXISTS monthly_financial_summary")

    try:
        # --- cart_order ---
        if already_autoincrement("cart_order"):
            log("⏭️ ", "  cart_order already AUTOINCREMENT, skipping", Colors.YELLOW)
        elif not check_table_exists(cursor, "cart_order"):
            log("⏭️ ", "  Table 'cart_order' doesn't exist, skipping", Colors.YELLOW)
        else:
            cursor.execute("ALTER TABLE cart_order RENAME TO cart_order_old")
            cursor.execute("""
                CREATE TABLE cart_order (
                    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                    cart_code VARCHAR(20) UNIQUE,
                    buyer_name VARCHAR(150) NOT NULL,
                    buyer_email VARCHAR(150),
                    buyer_phone VARCHAR(20),
                    payment_method VARCHAR(20),
                    stripe_checkout_session_id VARCHAR(255),
                    total_amount FLOAT NOT NULL,
                    status VARCHAR(20),
                    created_dt DATETIME,
                    paid_at DATETIME
                )
            """)
            cursor.execute("""
                INSERT INTO cart_order (id, cart_code, buyer_name, buyer_email, buyer_phone,
                    payment_method, stripe_checkout_session_id, total_amount, status,
                    created_dt, paid_at)
                SELECT id, cart_code, buyer_name, buyer_email, buyer_phone,
                    payment_method, stripe_checkout_session_id, total_amount, status,
                    created_dt, paid_at
                FROM cart_order_old
            """)
            rows_copied = cursor.rowcount
            cursor.execute("DROP TABLE cart_order_old")
            log("✅", f"  cart_order recreated with AUTOINCREMENT ({rows_copied} rows preserved)", Colors.GREEN)
            any_migrated = True

        # --- signup ---
        if already_autoincrement("signup"):
            log("⏭️ ", "  signup already AUTOINCREMENT, skipping", Colors.YELLOW)
        elif not check_table_exists(cursor, "signup"):
            log("⏭️ ", "  Table 'signup' doesn't exist, skipping", Colors.YELLOW)
        else:
            cursor.execute("ALTER TABLE signup RENAME TO signup_old")
            cursor.execute("""
                CREATE TABLE signup (
                    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    activity_id INTEGER NOT NULL,
                    passport_type_id INTEGER,
                    subject VARCHAR(200),
                    description TEXT,
                    form_url VARCHAR(500),
                    form_data TEXT,
                    signed_up_at DATETIME,
                    paid BOOLEAN,
                    paid_at DATETIME,
                    passport_id INTEGER,
                    status VARCHAR(50),
                    cart_order_id INTEGER,
                    requested_sessions INTEGER DEFAULT 1,
                    requested_amount FLOAT DEFAULT 0.0,
                    signup_code VARCHAR(20),
                    payment_method VARCHAR(20) DEFAULT 'interac',
                    stripe_checkout_session_id VARCHAR(255),
                    CONSTRAINT fk_signup_cart_order_id FOREIGN KEY(cart_order_id) REFERENCES cart_order (id) ON DELETE SET NULL,
                    FOREIGN KEY(passport_type_id) REFERENCES passport_type (id) ON DELETE SET NULL,
                    FOREIGN KEY(passport_id) REFERENCES passport (id) ON DELETE SET NULL,
                    FOREIGN KEY(user_id) REFERENCES user (id),
                    FOREIGN KEY(activity_id) REFERENCES activity (id)
                )
            """)
            cursor.execute("""
                INSERT INTO signup (id, user_id, activity_id, passport_type_id, subject,
                    description, form_url, form_data, signed_up_at, paid, paid_at,
                    passport_id, status, cart_order_id, requested_sessions, requested_amount,
                    signup_code, payment_method, stripe_checkout_session_id)
                SELECT id, user_id, activity_id, passport_type_id, subject,
                    description, form_url, form_data, signed_up_at, paid, paid_at,
                    passport_id, status, cart_order_id, requested_sessions, requested_amount,
                    signup_code, payment_method, stripe_checkout_session_id
                FROM signup_old
            """)
            rows_copied = cursor.rowcount
            cursor.execute("DROP TABLE signup_old")
            recreate_indexes("signup", [
                "CREATE INDEX ix_signup_status ON signup (status)",
                "CREATE INDEX ix_signup_activity ON signup (activity_id)",
                "CREATE INDEX ix_signup_user ON signup (user_id)",
                "CREATE INDEX ix_signup_passport_type ON signup (passport_type_id)",
            ])
            log("✅", f"  signup recreated with AUTOINCREMENT ({rows_copied} rows preserved)", Colors.GREEN)
            any_migrated = True

        # --- shop_order ---
        if already_autoincrement("shop_order"):
            log("⏭️ ", "  shop_order already AUTOINCREMENT, skipping", Colors.YELLOW)
        elif not check_table_exists(cursor, "shop_order"):
            log("⏭️ ", "  Table 'shop_order' doesn't exist, skipping", Colors.YELLOW)
        else:
            cursor.execute("ALTER TABLE shop_order RENAME TO shop_order_old")
            cursor.execute("""
                CREATE TABLE shop_order (
                    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                    order_code VARCHAR(20) UNIQUE,
                    product_id INTEGER,
                    product_name VARCHAR(150) NOT NULL,
                    unit_price FLOAT NOT NULL DEFAULT 0.0,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    amount FLOAT NOT NULL DEFAULT 0.0,
                    size VARCHAR(50),
                    buyer_name VARCHAR(150) NOT NULL,
                    buyer_email VARCHAR(150),
                    buyer_phone VARCHAR(20),
                    notes TEXT,
                    payment_method VARCHAR(20) DEFAULT 'interac',
                    stripe_checkout_session_id VARCHAR(255),
                    status VARCHAR(20) DEFAULT 'awaiting_payment',
                    created_dt DATETIME,
                    paid_at DATETIME,
                    cart_order_id INTEGER REFERENCES cart_order (id),
                    FOREIGN KEY(product_id) REFERENCES product (id) ON DELETE SET NULL
                )
            """)
            cursor.execute("""
                INSERT INTO shop_order (id, order_code, product_id, product_name, unit_price,
                    quantity, amount, size, buyer_name, buyer_email, buyer_phone, notes,
                    payment_method, stripe_checkout_session_id, status, created_dt, paid_at,
                    cart_order_id)
                SELECT id, order_code, product_id, product_name, unit_price,
                    quantity, amount, size, buyer_name, buyer_email, buyer_phone, notes,
                    payment_method, stripe_checkout_session_id, status, created_dt, paid_at,
                    cart_order_id
                FROM shop_order_old
            """)
            rows_copied = cursor.rowcount
            cursor.execute("DROP TABLE shop_order_old")
            recreate_indexes("shop_order", [
                "CREATE INDEX ix_shop_order_status ON shop_order (status)",
                "CREATE INDEX ix_shop_order_product_id ON shop_order (product_id)",
                "CREATE INDEX ix_shop_order_cart_order_id ON shop_order (cart_order_id)",
            ])
            log("✅", f"  shop_order recreated with AUTOINCREMENT ({rows_copied} rows preserved)", Colors.GREEN)
            any_migrated = True

        cursor.execute("PRAGMA legacy_alter_table = OFF")
        cursor.execute("PRAGMA foreign_keys = ON")

        # Rebuild the two views dropped above, using the same task functions that created
        # them originally (both are DROP VIEW IF EXISTS + CREATE VIEW, safe to call again) —
        # this leaves them byte-identical to a fresh full run of every task in order.
        task55_financial_views_with_products(cursor)
        task56_transactions_detail_add_keys(cursor)

        # Seed instance/code_watermarks.json from MAX(id) for any table that just got
        # migrated, so a DB migrating for the first time starts with a correct watermark
        # rather than an absent one (enforce_watermarks() at app startup/restore-time is a
        # no-op if the file doesn't exist yet).
        if any_migrated:
            watermark_path = os.path.join(os.path.dirname(DB_PATH), "code_watermarks.json")
            data = {}
            if os.path.exists(watermark_path):
                try:
                    with open(watermark_path, "r") as f:
                        data = json.load(f)
                except (json.JSONDecodeError, OSError):
                    data = {}
            for table_name in ("cart_order", "signup", "shop_order"):
                cursor.execute(f"SELECT MAX(id) FROM {table_name}")
                max_id = cursor.fetchone()[0] or 0
                if max_id > data.get(table_name, 0):
                    data[table_name] = max_id
            tmp_path = watermark_path + ".tmp"
            with open(tmp_path, "w") as f:
                json.dump(data, f)
            os.replace(tmp_path, watermark_path)
            log("✅", f"  Seeded {watermark_path} from current MAX(id) per table", Colors.GREEN)

        return True

    except sqlite3.OperationalError as e:
        cursor.execute("PRAGMA legacy_alter_table = OFF")
        cursor.execute("PRAGMA foreign_keys = ON")
        log("❌", f"  Failed to enforce AUTOINCREMENT: {e}", Colors.RED)
        raise


# ============================================================================
# TASK 59: Repair FOREIGN KEY clauses left pointing at a dropped "<table>_old"
# ============================================================================
def task59_repair_dangling_fk_references(cursor):
    """Retarget any FOREIGN KEY still pointing at a "<table>_old" that no longer exists.

    Cleans up after the SQLite rename-rewrite behaviour described in task58: a rebuild done
    as "rename x -> x_old / create new x / copy / drop x_old" silently repointed OTHER
    tables' foreign keys at x_old, and dropping x_old left them dangling. Any write to an
    affected table then fails with "no such table: main.x_old" once foreign_keys is ON,
    which is how deleting an activity started returning a 500.

    task58 no longer causes this, but databases already upgraded carry the damage, so it has
    to be repaired here rather than only prevented.

    Detection uses PRAGMA foreign_key_list rather than matching "_old" in the schema text,
    so a column merely named like `sold_amt` is never mistaken for a dangling reference.

    Only the FK target name in the stored CREATE TABLE SQL changes — column order, types,
    defaults, constraints, indexes and every row are preserved byte-for-byte. Idempotent: a
    no-op on a healthy database.
    """
    log("\U0001f527", "TASK 59: Repairing dangling '_old' foreign key references", Colors.BLUE)

    def find_dangling():
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing = {r[0] for r in cursor.fetchall()}
        broken = {}
        for table in sorted(existing):
            if table.startswith("sqlite_"):
                continue
            cursor.execute(f'PRAGMA foreign_key_list("{table}")')
            for row in cursor.fetchall():
                target = row[2]
                if target in existing:
                    continue
                if not target.endswith("_old") or target[:-4] not in existing:
                    log("\u26a0\ufe0f ", f"  {table}: FK -> missing '{target}', not a _old rename; left alone", Colors.YELLOW)
                    continue
                broken.setdefault(table, {})[target] = target[:-4]
        return broken

    broken = find_dangling()
    if not broken:
        log("\u2705", "  No dangling foreign key references found", Colors.GREEN)
        return True

    # See task58: without this, the renames below would themselves rewrite other tables'
    # references (e.g. expense -> stripe_transaction) and recreate the very bug being fixed.
    cursor.execute("PRAGMA legacy_alter_table = ON")
    try:
        for table, mapping in broken.items():
            cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
            )
            new_sql = cursor.fetchone()[0]
            for bad, good in mapping.items():
                pattern = re.compile(
                    r'(REFERENCES\s+)(?:"%s"|\[%s\]|`%s`|%s)(?!\w)' % ((re.escape(bad),) * 4),
                    re.IGNORECASE,
                )
                new_sql, n = pattern.subn(r'\1"%s"' % good, new_sql)
                if not n:
                    raise sqlite3.OperationalError(
                        f"task59: could not retarget '{bad}' in {table} DDL"
                    )

            cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
                "AND sql IS NOT NULL",
                (table,),
            )
            index_defs = [r[0] for r in cursor.fetchall()]
            cursor.execute(f'PRAGMA table_info("{table}")')
            cols = ",".join('"%s"' % r[1] for r in cursor.fetchall())

            cursor.execute(f'ALTER TABLE "{table}" RENAME TO "{table}_fkfix"')
            cursor.execute(new_sql)
            cursor.execute(
                f'INSERT INTO "{table}" ({cols}) SELECT {cols} FROM "{table}_fkfix"'
            )
            rows_copied = cursor.rowcount
            # Dropping the old table drops its indexes too, freeing their names to be reused.
            cursor.execute(f'DROP TABLE "{table}_fkfix"')
            for index_sql in index_defs:
                cursor.execute(index_sql)

            fixed = ", ".join(f"{b} -> {g}" for b, g in mapping.items())
            log("\u2705", f"  {table} repaired ({fixed}; {rows_copied} rows, "
                           f"{len(index_defs)} indexes preserved)", Colors.GREEN)

        leftover = find_dangling()
        if leftover:
            raise sqlite3.OperationalError(f"task59: dangling FKs remain: {leftover}")
        cursor.execute("PRAGMA foreign_key_check")
        violations = cursor.fetchall()
        if violations:
            raise sqlite3.OperationalError(f"task59: foreign_key_check failed: {violations}")
        log("\u2705", "  foreign_key_check clean after repair", Colors.GREEN)
    finally:
        cursor.execute("PRAGMA legacy_alter_table = OFF")

    return True


# ============================================================================
# TASK 60: Indexes for redemptions, email lookups and date-range KPIs
# ============================================================================
def task60_add_lookup_and_date_indexes(cursor):
    """Indexes the pre-production audit found missing. redemption.passport_id backs every pass
    view and redeem (and is the fastest-growing table); user.email backs the unsubscribe and
    contact lookups; signup.passport_id backs Passport.signups; the date columns back the KPI
    date ranges and the newest-first list/log ordering."""
    log("\u26a1", "TASK 60: Adding lookup and date-range indexes", Colors.BLUE)

    indexes = [
        ("redemption", "ix_redemption_passport",     "CREATE INDEX IF NOT EXISTS ix_redemption_passport ON redemption (passport_id)"),
        ("redemption", "ix_redemption_date_used",    "CREATE INDEX IF NOT EXISTS ix_redemption_date_used ON redemption (date_used)"),
        ("user", "ix_user_email",                    "CREATE INDEX IF NOT EXISTS ix_user_email ON user (email)"),
        ("signup", "ix_signup_passport",             "CREATE INDEX IF NOT EXISTS ix_signup_passport ON signup (passport_id)"),
        ("signup", "ix_signup_signed_up_at",         "CREATE INDEX IF NOT EXISTS ix_signup_signed_up_at ON signup (signed_up_at)"),
        ("passport", "ix_passport_created_dt",       "CREATE INDEX IF NOT EXISTS ix_passport_created_dt ON passport (created_dt)"),
        ("email_log", "ix_email_log_timestamp",      "CREATE INDEX IF NOT EXISTS ix_email_log_timestamp ON email_log (timestamp)"),
        ("admin_action_log", "ix_admin_action_log_timestamp",
         "CREATE INDEX IF NOT EXISTS ix_admin_action_log_timestamp ON admin_action_log (timestamp)"),
    ]

    for table, name, sql in indexes:
        if not check_table_exists(cursor, table):
            log("\u23ed\ufe0f ", f"  {table} missing, skipping {name}", Colors.YELLOW)
            continue
        cursor.execute(sql)
        log("\u2705", f"  Index {name} created (or already existed)", Colors.GREEN)

    return True


def task61_clear_pre_quebec_rewrite_email_copy(cursor):
    """Let activities inherit the 2026-09 Quebec-French email wording.

    Same approach as task 45: an activity's stored email_templates shadows
    config/email_defaults.json. Only a subject/title/admin_message/cta_text that still hashes
    to the exact previous default is cleared; anything an owner wrote is left untouched.
    """
    log("✔️ ", "TASK 61: Clearing unmodified pre-rewrite email copy", Colors.BLUE)

    if not check_column_exists(cursor, 'activity', 'email_templates'):
        log("⏭️ ", "  activity.email_templates doesn't exist, skipping", Colors.YELLOW)
        return True

    # sha256 of every subject/title/admin_message/cta_text default before the 2026-09 rewrite.
    OLD_DEFAULT_HASHES = {
        "0d4ba711f379cc7b423866daf04f576094f778947d39987d72560a5922fad764",
        "1dc49b4fb315886e9fe39e7e3044560ff8e334c849e615bde23254dde7564569",
        "23153e6e372bb665d250b5965d41d5e9fff6fdc0b237ddebe0108227acbfd2e1",
        "3233842c3634f51b662801184c94553979862e9991dd9190fc89866a0fba3906",
        "40ff3d974680f454d3734ced8d2d3715452f8faf8466dd0357b7d07ab6299846",
        "4b45a42f30bbda10200653b7d077b8cb47a851b9b9a4323b8a717bbdc42a03bc",
        "4d3215c9207ea30f24bdcd448b31d627d8ba5acc05d37a155803f622b56695b2",
        "504f305f3da7f00d008832f62dfb802934f7be5e5f02f126b8f97f673c37ac4f",
        "55f160b7adc64165a3c3dfde4f8e95ab7a5060d67c01caaa01570a430372c215",
        "5d32d66a724f9a2355b4c91c2ea08c12b3d312f5ce3db4276411c1716ea6ee5a",
        "659be658f16c7fde6ba705623dfe5dee7eb39785299f29ff31783e80bcbfa4dc",
        "7d9a8cf19ea84c543337752ffe786c15436483f2be47c7e39c13dbf9c0581b88",
        "8c273041d67742991e9c153999efc2fec4d851c94b1d571e70eb3650dcb956c2",
        "8f9f9b08ec0d1a6a81b17a3886ff739659eb2cea7e55d17ed08c44f903b9c5bf",
        "90f7d0a2c6888e56481b623fb0311026f287d036eb7e836ee8b0ed67efa58679",
        "b60b24f268751429b6ed478bedd873b50d32356e2068f71a12ec544a67884aeb",
        "c885125cd4333499351ee80b1e350b6acd0cf2b89bd85c943e897f798e021777",
        "c96c136466d419ba542a755c55330c111ea8b345141c714f9f1c04b000607893",
        "cda69897212a2c58ee8cfe88e216e84fa3e2d301f692bd77d3f7a2807ac21ac8",
        "d29d65e43ad3450cd7691ebcf231334e5008508fc72616daef7e1e3d91217c1f",
        "f6213ceca0efa752dbcb46a5b398d870b78448297a12be818235d4d8882c95ac",
    }
    COPY_FIELDS = ('subject', 'title', 'admin_message', 'cta_text')

    cursor.execute(
        "SELECT id, name, email_templates FROM activity "
        "WHERE email_templates IS NOT NULL AND email_templates != ''"
    )
    activities_changed = 0
    fields_cleared = 0

    for activity_id, activity_name, raw in cursor.fetchall():
        try:
            stored = json.loads(raw)
        except (ValueError, TypeError):
            log("⚠️ ", f"  Activity {activity_id} has unreadable email_templates, skipping", Colors.YELLOW)
            continue
        if not isinstance(stored, dict):
            continue

        changed = False
        for template_key in list(stored.keys()):
            fields = stored.get(template_key)
            if not isinstance(fields, dict):
                continue
            for field in COPY_FIELDS:
                value = fields.get(field)
                if isinstance(value, str) and hashlib.sha256(value.encode('utf-8')).hexdigest() in OLD_DEFAULT_HASHES:
                    del fields[field]
                    fields_cleared += 1
                    changed = True
            # Nothing custom left -> drop the key so the activity fully inherits defaults.
            if not any(v for v in fields.values()):
                del stored[template_key]
                changed = True

        if changed:
            cursor.execute(
                "UPDATE activity SET email_templates = ? WHERE id = ?",
                (json.dumps(stored, ensure_ascii=False) if stored else None, activity_id)
            )
            activities_changed += 1
            log("✅", f"  {activity_name}: now uses the new default wording", Colors.GREEN)

    log("✅", f"  {activities_changed} activity(ies) updated, {fields_cleared} old default field(s) cleared", Colors.GREEN)
    return True


# ============================================================================
# TASK 63: Detail view — passport type and ticket/donation on every income row
# ============================================================================
def task63_transactions_detail_ticket_or_donation(cursor):
    """Add passport_type and ticket_or_donation to monthly_transactions_detail.

    Asked by FBI (2026-11): see ticket money and donation money separately in the financial
    export. The label belongs in the view, because the two views are the only source of truth
    for money; the export just reads the new columns.

      passport_type       the passport type's name (falls back to the name copied onto the
                          passport if the type was deleted). Passport rows, and the Stripe income
                          row that stands for a passport paid by card.
      ticket_or_donation  'Donation' when the passport TYPE has 0 sessions (same rule as the pass
                          page in utils.py), otherwise 'Ticket'. Reads the type, never
                          uses_remaining: a ticket scanned down to 0 at the door stays a Ticket.
                          NULL when the type is gone, and on expense and shop rows.

    Same SQL as task56 plus two LEFT JOINs on passport_type's primary key, so no row is added
    or dropped and every amount stays identical — checked below before the task succeeds.
    """
    log("📊", "TASK 63: Detail view — passport_type and ticket_or_donation", Colors.BLUE)

    cursor.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM monthly_transactions_detail")
    rows_before, total_before = cursor.fetchone()

    cursor.execute("DROP VIEW IF EXISTS monthly_transactions_detail")

    cursor.execute("""
        CREATE VIEW monthly_transactions_detail AS
        SELECT
            strftime('%Y-%m', COALESCE(p.paid_date, p.created_dt)) as month,
            COALESCE(a.name, 'Deleted activity #' || p.activity_id) as project,
            a.id as activity_id,
            'passport' as source_type,
            p.id as record_id,
            NULL as receipt_filename,
            'Income' as transaction_type,
            COALESCE(p.paid_date, p.created_dt) as transaction_date,
            'Passport Sales' as account,
            u.name as customer,
            NULL as vendor,
            CASE
                WHEN p.payment_method IN ('cash', 'pos', 'cheque')
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END
                     || CASE p.payment_method
                            WHEN 'cash' THEN 'Cash'
                            WHEN 'pos' THEN 'POS/TPV'
                            WHEN 'cheque' THEN 'Cheque'
                        END
                WHEN p.payment_method = 'interac'
                THEN CASE WHEN p.notes IS NOT NULL AND p.notes != '' THEN p.notes || ' | ' ELSE '' END || 'E-Transfer'
                ELSE p.notes
            END as memo,
            p.pass_code AS passport_number,
            p.sold_amt as amount,
            CASE WHEN p.paid = 1 THEN 'Paid' ELSE 'Unpaid (AR)' END as payment_status,
            COALESCE(p.marked_paid_by, 'Passport System') as entered_by,
            COALESCE(pt.name, p.passport_type_name) as passport_type,
            CASE
                WHEN pt.id IS NULL THEN NULL
                WHEN pt.sessions_included = 0 THEN 'Donation'
                ELSE 'Ticket'
            END as ticket_or_donation
        FROM passport p
        LEFT JOIN activity a ON p.activity_id = a.id
        LEFT JOIN user u ON p.user_id = u.id
        LEFT JOIN passport_type pt ON pt.id = p.passport_type_id
        WHERE (p.marked_paid_by IS NULL OR p.marked_paid_by NOT LIKE 'stripe%')

        UNION ALL

        SELECT
            strftime('%Y-%m', i.date) as month,
            COALESCE(a.name, 'Deleted activity #' || i.activity_id) as project,
            a.id as activity_id,
            'income' as source_type,
            i.id as record_id,
            i.receipt_filename,
            'Income' as transaction_type,
            i.date as transaction_date,
            i.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe Credit Card' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE i.note
            END as memo,
            p_stripe.pass_code AS passport_number,
            i.amount,
            CASE
                WHEN i.payment_status = 'received' THEN 'Paid'
                WHEN i.payment_status = 'pending' THEN 'Unpaid (AR)'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            COALESCE(i.created_by, 'System') as entered_by,
            COALESCE(pt_stripe.name, p_stripe.passport_type_name) as passport_type,
            CASE
                WHEN pt_stripe.id IS NULL THEN NULL
                WHEN pt_stripe.sessions_included = 0 THEN 'Donation'
                ELSE 'Ticket'
            END as ticket_or_donation
        FROM income i
        LEFT JOIN activity a ON i.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.income_id = i.id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        LEFT JOIN passport_type pt_stripe ON pt_stripe.id = p_stripe.passport_type_id
        WHERE i.payment_status IN ('received', 'pending')

        UNION ALL

        SELECT
            strftime('%Y-%m', CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END) as month,
            COALESCE(a.name, 'Deleted activity #' || e.activity_id) as project,
            a.id as activity_id,
            'expense' as source_type,
            e.id as record_id,
            e.receipt_filename,
            'Expense' as transaction_type,
            CASE
                WHEN e.payment_status = 'unpaid'
                THEN COALESCE(e.payment_date, e.due_date, e.date)
                ELSE COALESCE(e.payment_date, e.date)
            END as transaction_date,
            e.category as account,
            u_stripe.name as customer,
            NULL as vendor,
            CASE
                WHEN st.id IS NOT NULL
                THEN 'Stripe processing fee' || CASE WHEN p_stripe.pass_code IS NOT NULL THEN ' | ' || p_stripe.pass_code ELSE '' END
                ELSE e.description
            END as memo,
            p_stripe.pass_code AS passport_number,
            e.amount,
            CASE
                WHEN e.payment_status = 'paid' THEN 'Paid'
                WHEN e.payment_status = 'unpaid' THEN 'Unpaid (AP)'
                ELSE 'Unpaid (AP)'
            END as payment_status,
            COALESCE(e.created_by, 'System') as entered_by,
            NULL as passport_type,
            NULL as ticket_or_donation
        FROM expense e
        LEFT JOIN activity a ON e.activity_id = a.id
        LEFT JOIN stripe_transaction st ON st.id = e.stripe_transaction_id
        LEFT JOIN signup sg ON sg.id = st.signup_id
        LEFT JOIN user u_stripe ON u_stripe.id = sg.user_id
        LEFT JOIN passport p_stripe ON p_stripe.id = st.passport_id
        WHERE e.payment_status IN ('paid', 'unpaid')

        UNION ALL

        -- Product sales. activity_id is NULL: a product belongs to the shop, not an activity,
        -- so the project is the literal 'Boutique'.
        SELECT
            strftime('%Y-%m', COALESCE(o.paid_at, o.created_dt)) as month,
            'Boutique' as project,
            NULL as activity_id,
            'product' as source_type,
            o.id as record_id,
            NULL as receipt_filename,
            'Income' as transaction_type,
            COALESCE(o.paid_at, o.created_dt) as transaction_date,
            'Product Sales' as account,
            o.buyer_name as customer,
            NULL as vendor,
            o.quantity || ' x ' || o.product_name as memo,
            o.order_code AS passport_number,
            o.amount,
            CASE
                WHEN o.status IN ('paid','ready','picked_up') THEN 'Paid'
                ELSE 'Unpaid (AR)'
            END as payment_status,
            'Shop System' as entered_by,
            NULL as passport_type,
            NULL as ticket_or_donation
        FROM shop_order o
        WHERE o.status IN ('awaiting_payment','paid','ready','picked_up')

        ORDER BY month DESC, transaction_date DESC
    """)

    cursor.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM monthly_transactions_detail")
    rows_after, total_after = cursor.fetchone()
    if rows_after != rows_before or abs(float(total_after) - float(total_before)) > 0.01:
        log("❌", f"  Detail view changed: {rows_before} rows / ${float(total_before):,.2f} before, "
                  f"{rows_after} rows / ${float(total_after):,.2f} after", Colors.RED)
        raise RuntimeError("task63 changed the rows or amounts of monthly_transactions_detail")

    # Both views must still report the same revenue (see task56).
    cursor.execute("SELECT COALESCE(SUM(total_revenue), 0) FROM monthly_financial_summary")
    summary_revenue = cursor.fetchone()[0] or 0
    cursor.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM monthly_transactions_detail
        WHERE transaction_type = 'Income'
    """)
    detail_revenue = cursor.fetchone()[0] or 0
    if abs(float(summary_revenue) - float(detail_revenue)) > 0.01:
        log("❌", f"  Views disagree: summary ${summary_revenue:,.2f} vs detail ${detail_revenue:,.2f}",
            Colors.RED)
        raise RuntimeError(
            f"Financial views disagree after task63: monthly_financial_summary reports "
            f"{summary_revenue:.2f} but monthly_transactions_detail reports {detail_revenue:.2f}"
        )

    log("✅", f"  monthly_transactions_detail recreated: {rows_after} rows, "
              f"${float(total_after):,.2f}, unchanged", Colors.GREEN)
    return True


# ============================================================================
# TASK 64: Custom Shop Pages
# ============================================================================
def task64_add_shop_page_tables(cursor):
    """Add shop_page (a custom page in the shop that links to another website) and
    shop_page_entry (the people who filled one in). New tables only: no existing table,
    row or financial view is touched."""
    log("📄", "TASK 64: Adding custom shop page tables", Colors.BLUE)

    if check_table_exists(cursor, 'shop_page'):
        log("⏭️ ", "  shop_page table already exists", Colors.YELLOW)
    else:
        cursor.execute("""
            CREATE TABLE shop_page (
                id INTEGER NOT NULL PRIMARY KEY,
                title VARCHAR(150) NOT NULL,
                intro TEXT,
                photo_filename VARCHAR(255),
                steps TEXT,
                link_url VARCHAR(500) NOT NULL,
                button_text VARCHAR(60) NOT NULL,
                collect_info BOOLEAN NOT NULL DEFAULT 0,
                amounts VARCHAR(100),
                active BOOLEAN NOT NULL DEFAULT 1,
                created_by INTEGER,
                created_dt DATETIME,
                FOREIGN KEY(created_by) REFERENCES admin (id)
            )
        """)
        log("✅", "  Created shop_page table", Colors.GREEN)

    if check_table_exists(cursor, 'shop_page_entry'):
        log("⏭️ ", "  shop_page_entry table already exists", Colors.YELLOW)
    else:
        cursor.execute("""
            CREATE TABLE shop_page_entry (
                id INTEGER NOT NULL PRIMARY KEY,
                page_id INTEGER NOT NULL,
                name VARCHAR(150) NOT NULL,
                email VARCHAR(150) NOT NULL,
                amount FLOAT NOT NULL DEFAULT 0,
                status VARCHAR(20) NOT NULL DEFAULT 'planned',
                created_dt DATETIME,
                received_dt DATETIME,
                FOREIGN KEY(page_id) REFERENCES shop_page (id)
            )
        """)
        log("✅", "  Created shop_page_entry table", Colors.GREEN)

    cursor.execute("CREATE INDEX IF NOT EXISTS ix_shop_page_entry_page_id ON shop_page_entry (page_id)")
    return True


# ============================================================================
# TASK 65: Session Place, Court and Reminder Stamp
# ============================================================================
def task65_add_session_place(cursor):
    """Give each session a place and a court, and allow two courts at the same time.

    The old UNIQUE (activity_id, starts_at) made a second court at the same hour impossible.
    SQLite cannot drop a constraint, so the table is rebuilt: new table, copy, drop, rename.
    The new table takes the old name at the end, so slot_booking's foreign key text never
    changes (the opposite order is what left dangling "_old" keys; see tasks 58 and 59).
    """
    log("📍", "TASK 65: Adding place and court to sessions", Colors.BLUE)

    if not check_table_exists(cursor, 'activity_slot'):
        log("⏭️ ", "  activity_slot table doesn't exist, skipping", Colors.YELLOW)
        return True

    if check_table_exists(cursor, 'slot_booking') and not check_column_exists(cursor, 'slot_booking', 'reminder_sent_dt'):
        cursor.execute("ALTER TABLE slot_booking ADD COLUMN reminder_sent_dt DATETIME")
        log("✅", "  Added column 'reminder_sent_dt' to slot_booking", Colors.GREEN)

    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='activity_slot'")
    if 'uq_activity_slot_start_place' in cursor.fetchone()[0]:
        log("⏭️ ", "  Sessions already have a place and a court", Colors.YELLOW)
        return True

    # With foreign keys on, DROP TABLE would cascade and delete every booking.
    cursor.execute("PRAGMA foreign_keys")
    if cursor.fetchone()[0]:
        raise RuntimeError("foreign_keys is ON; refusing to rebuild activity_slot")

    def counts():
        cursor.execute("SELECT (SELECT COUNT(*) FROM activity_slot), (SELECT COUNT(*) FROM slot_booking)")
        return cursor.fetchone()

    before = counts()
    location = "location" if check_column_exists(cursor, 'activity_slot', 'location') else "''"
    court = "court" if check_column_exists(cursor, 'activity_slot', 'court') else "''"

    cursor.execute("""
        CREATE TABLE activity_slot_new (
            id INTEGER NOT NULL PRIMARY KEY,
            activity_id INTEGER NOT NULL,
            starts_at DATETIME NOT NULL,
            ends_at DATETIME,
            capacity INTEGER NOT NULL DEFAULT 1,
            seats_taken INTEGER NOT NULL DEFAULT 0,
            label VARCHAR(120),
            location VARCHAR(150) NOT NULL DEFAULT '',
            court VARCHAR(40) NOT NULL DEFAULT '',
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_dt DATETIME,
            created_by INTEGER,
            FOREIGN KEY(activity_id) REFERENCES activity (id) ON DELETE CASCADE,
            FOREIGN KEY(created_by) REFERENCES admin (id),
            CONSTRAINT uq_activity_slot_start_place UNIQUE (activity_id, starts_at, location, court),
            CONSTRAINT ck_activity_slot_seats_nonneg CHECK (seats_taken >= 0),
            CONSTRAINT ck_activity_slot_seats_le_cap CHECK (seats_taken <= capacity)
        )
    """)
    cursor.execute(f"""
        INSERT INTO activity_slot_new (id, activity_id, starts_at, ends_at, capacity, seats_taken,
                                       label, location, court, status, created_dt, created_by)
        SELECT id, activity_id, starts_at, ends_at, capacity, seats_taken,
               label, {location}, {court}, status, created_dt, created_by
          FROM activity_slot
    """)
    cursor.execute("DROP TABLE activity_slot")
    # Legacy mode: rename this table only, never touch what other objects say about it.
    cursor.execute("PRAGMA legacy_alter_table = ON")
    try:
        cursor.execute("ALTER TABLE activity_slot_new RENAME TO activity_slot")
    finally:
        cursor.execute("PRAGMA legacy_alter_table = OFF")
    cursor.execute("CREATE INDEX ix_activity_slot_activity_id ON activity_slot (activity_id)")
    cursor.execute("""CREATE INDEX ix_activity_slot_activity_status_start
                      ON activity_slot (activity_id, status, starts_at)""")

    # Every unpaid signup used to get a time limit. Now only those made while "Free unpaid spots" is
    # on have one, so turning it on later must not free these. A card checkout keeps its limit.
    cursor.execute("""
        UPDATE slot_booking SET held_until = NULL
         WHERE status = 'held' AND held_until IS NOT NULL
           AND signup_id NOT IN (SELECT id FROM signup WHERE payment_method = 'stripe')
    """)

    if counts() != before:
        raise RuntimeError(f"Row count changed while rebuilding activity_slot: {before} -> {counts()}")
    log("✅", f"  Sessions rebuilt: {before[0]} session(s) and {before[1]} booking(s) kept", Colors.GREEN)
    return True


# ============================================================================
# TASK 62: Add Any Column models.py Has That the Database Lacks
# ============================================================================
def _sqlite_default_literal(column, dialect):
    """SQL literal for a column's plain default, or None if it has none (or a callable one)."""
    if column.server_default is not None:
        value = column.server_default.arg
        if not isinstance(value, str):
            return str(value.compile(dialect=dialect))
    elif column.default is None or not column.default.is_scalar:
        return None
    else:
        value = column.default.arg
    if isinstance(value, bool):
        return '1' if value else '0'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def task66_add_session_not_full_alert(cursor):
    """Remember when the organizer got the "Session not full" email, so it is sent only once."""
    log("📍", "TASK 66: Adding the 'not full' alert date to sessions", Colors.BLUE)

    if not check_table_exists(cursor, 'activity_slot'):
        log("⏭️ ", "  activity_slot table doesn't exist, skipping", Colors.YELLOW)
        return True
    if check_column_exists(cursor, 'activity_slot', 'not_full_alert_dt'):
        log("⏭️ ", "  Column 'not_full_alert_dt' already exists", Colors.YELLOW)
        return True
    cursor.execute("ALTER TABLE activity_slot ADD COLUMN not_full_alert_dt DATETIME")
    log("✅", "  Added column 'not_full_alert_dt' to activity_slot", Colors.GREEN)
    return True


def task62_add_columns_missing_from_models(cursor):
    """Compare every table and column in models.py with the database and add what is missing.

    The tasks above only add the columns someone remembered to list. survey_template.is_default
    (added 2026-09) was never listed, so databases older than that kept the new code without the
    column and every login crashed. This task closes that gap for any future column: a missing
    column is added when that is safe (nullable, or a plain default to fill existing rows).
    A missing table, or a NOT NULL column with no plain default, stops the upgrade instead of
    letting the app start against a database it cannot use.
    """
    log("🧩", "TASK 62: Checking the database against models.py", Colors.BLUE)

    try:
        from sqlalchemy.dialects import sqlite as sqlite_dialect
        import models
    except ImportError as e:
        raise RuntimeError(f"Cannot load models.py to check the schema ({e}). "
                           "Install flask_sqlalchemy for this python3, then run the upgrade again.")

    dialect = sqlite_dialect.dialect()
    added = 0
    problems = []

    for table in models.db.metadata.sorted_tables:
        if not check_table_exists(cursor, table.name):
            problems.append(f"table '{table.name}' is missing")
            continue

        for column in table.columns:
            if check_column_exists(cursor, table.name, column.name):
                continue

            col_type = column.type.compile(dialect=dialect)
            default = _sqlite_default_literal(column, dialect)

            if default is not None:
                not_null = "" if column.nullable else " NOT NULL"
                sql = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}{not_null} DEFAULT {default}"
            elif column.nullable:
                sql = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"
            else:
                problems.append(f"'{table.name}.{column.name}' is NOT NULL with no plain default; add it with its own task")
                continue

            cursor.execute(sql)
            added += 1
            log("✅", f"  Added missing column '{table.name}.{column.name}' ({col_type}, default {default or 'NULL'})", Colors.GREEN)

    if problems:
        for problem in problems:
            log("❌", f"  {problem}", Colors.RED)
        raise RuntimeError(f"{len(problems)} schema gap(s) between models.py and the database")

    if added:
        log("✅", f"  {added} missing column(s) added; database now matches models.py", Colors.GREEN)
    else:
        log("⏭️ ", "  Database already matches models.py", Colors.YELLOW)
    return True


# ============================================================================
# MAIN UPGRADE FUNCTION
# ============================================================================
def main():
    """Run all upgrade tasks"""
    separator()
    log("🚀", f"{Colors.BOLD}MASTER PRODUCTION DATABASE UPGRADE{Colors.RESET}", Colors.BLUE)
    separator()
    log("📁", f"Database: {DB_PATH}")
    log("🕐", f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    separator()

    if not os.path.exists(DB_PATH):
        log("❌", f"Database not found at {DB_PATH}", Colors.RED)
        sys.exit(1)

    # Connect to database
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    tasks = [
        ("Schema Changes", task1_add_location_fields),
        ("Payment Status Columns", task13_add_payment_status_columns),
        ("Data Backfill", task2_backfill_financial_records),
        ("Foreign Keys", task3_fix_redemption_cascade),
        ("Survey Templates", task4_add_french_survey),
        ("Email Templates", task5_fix_email_templates),
        ("Payment Email Dates", task7_add_email_received_date),
        ("ReminderLog CASCADE", task8_fix_reminderlog_cascade),
        ("Passport Deletion FKs", task9_fix_passport_deletion_fks),
        ("PassportType Deletion FKs", task10_fix_passport_type_deletion_fks),
        ("Drop Old Pass Table", task11_drop_old_pass_table),
        ("Survey Deletion FK", task12_fix_survey_deletion_fk),
        ("Custom Payment Flag", task14_add_custom_payment_flag),
        ("AI Answer Column", task16_add_ai_answer_column),
        ("Stripe Subscription Settings", task18_add_stripe_subscription_settings),
        ("Remove Organizations", task17_remove_organizations_table),
        ("Activity PRIMARY KEY Fix", task19_fix_activity_primary_key),
        ("Push Subscription Table", task20_add_push_subscription_table),
        ("AP Fiscal Year Fix", task21_fix_ap_fiscal_year_filtering),  # Creates views with AP fix
        ("Passport Renewal Setting", task22_add_passport_renewal_setting),
        ("Email UID for Payment Move", task23_add_email_uid_column),
        ("Workflow and Quantity Fields", task24_add_workflow_quantity_fields),
        ("Signup Code for Payment Matching", task25_add_signup_code_column),
        ("Stripe Payment Fields", task26_add_stripe_payment_fields),
        ("Reply-To Email Field", task27_add_reply_to_email_field),
        ("Stripe Transaction Table", task28_add_stripe_transaction_table),
        ("Optimize Activity Images", task29_optimize_existing_activity_images),
        ("Discord Webhook Field", task30_add_discord_webhook),
        ("Performance Indexes", task31_add_performance_indexes),
        ("Fix Stripe Cash Received", task32_fix_stripe_cash_received),
        ("Stripe Customer Names in Views", task33_add_stripe_customer_to_views),
        ("Passport Payment Method", task34_add_passport_payment_method),
        ("Payment Method in Financial View", task35_payment_method_in_view),
        ("Password Reset Token Fields", task36_add_password_reset_token),
        ("Fix entered_by in Financial View", task37_fix_entered_by_in_view),
        ("Passport Number in Financial View", task38_add_passport_number_to_financial_view),
        ("Announcement Log Table", task39_add_announcement_log),
        ("Activity Passport Inheritance Table", task40_add_activity_passport_inheritance_table),
        ("Redemption Context Activity Column", task41_add_redemption_context_activity),
        ("Activity Scheduling Toggle", task42_add_activity_uses_scheduling),
        ("Session Scheduling Tables", task43_add_session_scheduling_tables),
        ("Slot Booking Attendance Stamp", task44_add_slot_booking_attended),
        ("Clear Unmodified Email Copy", task45_clear_unmodified_email_copy),
        ("Consolidate Admin Message", task46_consolidate_admin_message),
        ("Remove Legacy Chat Tables", task47_drop_legacy_chat_tables),
        ("Customer Autocomplete Index", task48_add_user_autocomplete_index),
        ("Shop: Activity Visibility Flag", task49_add_activity_show_in_shop),
        ("Shop: Product Table", task50_add_product_table),
        ("Shop: Order Table", task51_add_order_table),
        ("Shop: Ebank Payment Order Matching", task52_add_ebank_payment_matched_order),
        ("Shop: Cart Order Table", task53_add_cart_order_table),
        ("Additional Performance Indexes", task54_add_more_performance_indexes),
        ("Financial Views: Products + AR Fix", task55_financial_views_with_products),
        ("Financial Views: Detail View Keys", task56_transactions_detail_add_keys),
        ("Merge Duplicate Shop-Cart Signups", task57_merge_duplicate_shop_cart_signups),
        ("Enforce AUTOINCREMENT on Code Tables", task58_enforce_autoincrement_on_code_tables),
        ("Repair Dangling _old Foreign Keys", task59_repair_dangling_fk_references),
        ("Lookup and Date-Range Indexes", task60_add_lookup_and_date_indexes),
        ("Email Copy: Quebec-French Rewrite", task61_clear_pre_quebec_rewrite_email_copy),
        ("Financial Views: Ticket or Donation", task63_transactions_detail_ticket_or_donation),
        ("Shop: Custom Pages", task64_add_shop_page_tables),
        ("Sessions: Place, Court, Reminder", task65_add_session_place),
        ("Sessions: Not Full Alert", task66_add_session_not_full_alert),
        # After every hand-written task, so it only catches columns none of them added.
        ("Columns Missing From models.py", task62_add_columns_missing_from_models),
        # Runs last so it verifies the final schema; earlier it checked for columns
        # that later tasks had not created yet.
        ("Verification", task6_verify_schema),
    ]

    completed = 0
    failed = 0

    try:
        # Start transaction
        cursor.execute("BEGIN TRANSACTION")
        log("🔄", "Transaction started")
        print()

        # Run all tasks
        for task_name, task_func in tasks:
            try:
                result = task_func(cursor)
                if result:
                    completed += 1
                print()  # Blank line between tasks
            except Exception as e:
                log("❌", f"Task '{task_name}' failed: {e}", Colors.RED)
                failed += 1
                raise

        # Commit transaction
        conn.commit()
        log("✅", "Transaction committed successfully", Colors.GREEN)
        print()

        # WAL cannot be changed from inside a transaction, so it runs after the commit.
        # Failure here is non-fatal — the schema changes above are already durable.
        enable_wal_mode(conn)
        print()

        # Final summary
        separator()
        log("🎉", f"{Colors.BOLD}UPGRADE COMPLETED SUCCESSFULLY!{Colors.RESET}", Colors.GREEN)
        separator()
        log("📊", f"Tasks completed: {len(tasks)}/{len(tasks)}")
        log("🕐", f"Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        separator()

        print()
        log("📝", f"{Colors.BOLD}NEXT STEPS:{Colors.RESET}", Colors.BLUE)
        log("1️⃣ ", "Fix migration tracking:")
        print(f"     {Colors.YELLOW}sqlite3 instance/minipass.db \"UPDATE alembic_version SET version_num = 'c8f3a2d91b45';\" {Colors.RESET}")
        log("2️⃣ ", "Restart your application container")
        log("3️⃣ ", "Test login and verify all features work")
        separator()

        return True

    except Exception as e:
        # Rollback on error
        conn.rollback()
        separator("!")
        log("❌", f"{Colors.BOLD}UPGRADE FAILED{Colors.RESET}", Colors.RED)
        separator("!")
        log("❌", f"Error: {str(e)}", Colors.RED)
        log("↩️ ", "Transaction rolled back - database unchanged")
        log("💡", "Database is safe - no partial changes applied")
        separator("!")
        return False

    finally:
        conn.close()
        log("🔒", "Database connection closed")

if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
