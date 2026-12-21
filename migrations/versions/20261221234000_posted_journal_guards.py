"""Enforce balanced immutable posted journals in PostgreSQL.

Revision ID: 20261221234000
Revises: 15bbbcddabdb
"""
from alembic import op

revision = "20261221234000"
down_revision = "15bbbcddabdb"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
    CREATE OR REPLACE FUNCTION fyyapik_validate_journal_balance()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
      v_school_id varchar(36);
      v_entry_id varchar(36);
      v_status varchar(20);
      v_line_count bigint;
      v_debits numeric;
      v_credits numeric;
    BEGIN
      IF TG_TABLE_NAME = 'journal_entries' THEN
        v_school_id := COALESCE(NEW.school_id, OLD.school_id);
        v_entry_id := COALESCE(NEW.id, OLD.id);
      ELSIF TG_OP = 'DELETE' THEN
        v_school_id := OLD.school_id;
        v_entry_id := OLD.journal_entry_id;
      ELSE
        v_school_id := NEW.school_id;
        v_entry_id := NEW.journal_entry_id;
      END IF;

      SELECT status INTO v_status
        FROM journal_entries
       WHERE school_id = v_school_id AND id = v_entry_id;
      IF NOT FOUND OR v_status <> 'posted' THEN
        RETURN NULL;
      END IF;

      SELECT count(*), COALESCE(sum(debit_minor), 0), COALESCE(sum(credit_minor), 0)
        INTO v_line_count, v_debits, v_credits
        FROM journal_lines
       WHERE school_id = v_school_id AND journal_entry_id = v_entry_id;
      IF v_line_count < 2 OR v_debits <= 0 OR v_debits <> v_credits THEN
        RAISE EXCEPTION 'Posted journal % is not balanced', v_entry_id
          USING ERRCODE = '23514';
      END IF;
      RETURN NULL;
    END;
    $$
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION fyyapik_guard_posted_journal_entry()
    RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.status = 'posted' THEN
        RAISE EXCEPTION 'Posted journal entries are immutable; create a reversal'
          USING ERRCODE = '55000';
      END IF;
      IF TG_OP = 'DELETE' THEN
        RETURN OLD;
      END IF;
      RETURN NEW;
    END;
    $$
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION fyyapik_guard_posted_journal_line()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
      v_school_id varchar(36);
      v_entry_id varchar(36);
      v_status varchar(20);
    BEGIN
      IF TG_OP = 'UPDATE' OR TG_OP = 'DELETE' THEN
        SELECT status INTO v_status FROM journal_entries
         WHERE school_id = OLD.school_id AND id = OLD.journal_entry_id;
        IF v_status = 'posted' THEN
          RAISE EXCEPTION 'Lines belonging to posted journals are immutable'
            USING ERRCODE = '55000';
        END IF;
      END IF;
      IF TG_OP = 'INSERT' OR TG_OP = 'UPDATE' THEN
        SELECT status INTO v_status FROM journal_entries
         WHERE school_id = NEW.school_id AND id = NEW.journal_entry_id;
        IF v_status = 'posted' THEN
          RAISE EXCEPTION 'Lines belonging to posted journals are immutable'
            USING ERRCODE = '55000';
        END IF;
      END IF;
      IF TG_OP = 'DELETE' THEN
        RETURN OLD;
      END IF;
      RETURN NEW;
    END;
    $$
    """)
    op.execute("CREATE TRIGGER fyyapik_posted_entry_immutable BEFORE UPDATE OR DELETE ON journal_entries FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_posted_journal_entry()")
    op.execute("CREATE TRIGGER fyyapik_posted_line_immutable BEFORE INSERT OR UPDATE OR DELETE ON journal_lines FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_posted_journal_line()")
    op.execute("CREATE CONSTRAINT TRIGGER fyyapik_journal_balance_entry AFTER INSERT OR UPDATE ON journal_entries DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fyyapik_validate_journal_balance()")
    op.execute("CREATE CONSTRAINT TRIGGER fyyapik_journal_balance_lines AFTER INSERT OR UPDATE OR DELETE ON journal_lines DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fyyapik_validate_journal_balance()")
    op.execute("""
    CREATE OR REPLACE FUNCTION fyyapik_guard_posted_wallet_transaction()
    RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Wallet transaction history cannot be deleted'
          USING ERRCODE = '55000';
      ELSIF OLD.status = 'posted' THEN
        RAISE EXCEPTION 'Posted wallet transactions are immutable; create a reversal'
          USING ERRCODE = '55000';
      END IF;
      RETURN NEW;
    END;
    $$
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION fyyapik_guard_topup_request()
    RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' OR OLD.status IN ('approved', 'rejected') THEN
        RAISE EXCEPTION 'Top-up requests are retained and resolved requests are immutable'
          USING ERRCODE = '55000';
      END IF;
      IF ROW(NEW.school_id, NEW.student_id, NEW.reference, NEW.idempotency_key, NEW.amount_minor, NEW.requested_by)
           IS DISTINCT FROM
         ROW(OLD.school_id, OLD.student_id, OLD.reference, OLD.idempotency_key, OLD.amount_minor, OLD.requested_by) THEN
        RAISE EXCEPTION 'Submitted top-up request details are immutable'
          USING ERRCODE = '55000';
      END IF;
      IF NEW.status = 'pending' AND (NEW.wallet_transaction_id IS NOT NULL OR NEW.resolved_by IS NOT NULL OR NEW.resolved_at IS NOT NULL) THEN
        RAISE EXCEPTION 'Pending top-up request cannot have resolution metadata'
          USING ERRCODE = '23514';
      END IF;
      IF NEW.status IN ('approved', 'rejected') AND (NEW.resolved_by IS NULL OR NEW.resolved_at IS NULL) THEN
        RAISE EXCEPTION 'Resolved top-up request requires actor and timestamp'
          USING ERRCODE = '23514';
      END IF;
      IF NEW.status = 'approved' AND NEW.wallet_transaction_id IS NULL THEN
        RAISE EXCEPTION 'Approved top-up request requires a wallet transaction'
          USING ERRCODE = '23514';
      END IF;
      IF NEW.status = 'rejected' AND NEW.wallet_transaction_id IS NOT NULL THEN
        RAISE EXCEPTION 'Rejected top-up request cannot have a wallet transaction'
          USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END;
    $$
    """)
    op.execute("CREATE TRIGGER fyyapik_wallet_transaction_immutable BEFORE UPDATE OR DELETE ON wallet_transactions FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_posted_wallet_transaction()")
    op.execute("CREATE TRIGGER fyyapik_topup_request_guard BEFORE UPDATE OR DELETE ON topup_requests FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_topup_request()")


def downgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP TRIGGER IF EXISTS fyyapik_journal_balance_lines ON journal_lines")
    op.execute("DROP TRIGGER IF EXISTS fyyapik_journal_balance_entry ON journal_entries")
    op.execute("DROP TRIGGER IF EXISTS fyyapik_posted_line_immutable ON journal_lines")
    op.execute("DROP TRIGGER IF EXISTS fyyapik_posted_entry_immutable ON journal_entries")
    op.execute("DROP TRIGGER IF EXISTS fyyapik_wallet_transaction_immutable ON wallet_transactions")
    op.execute("DROP TRIGGER IF EXISTS fyyapik_topup_request_guard ON topup_requests")
    op.execute("DROP FUNCTION IF EXISTS fyyapik_validate_journal_balance()")
    op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_posted_journal_entry()")
    op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_posted_journal_line()")
    op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_posted_wallet_transaction()")
    op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_topup_request()")
