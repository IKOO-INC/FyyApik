from datetime import datetime, timedelta, timezone
from functools import wraps
import hmac
import json
import os
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import threading
import uuid

from flask import Flask, abort, flash, g, has_request_context, jsonify, redirect, render_template, request, session, url_for
from flask_migrate import Migrate
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash

from database import BusinessUnit, BusinessUnitMembership, InventoryMovement, JournalEntry, LedgerAccount, Organization, OrganizationMembership, Product, PurchaseAttempt, SalesItem, SalesTransaction, School, SettlementRequest, Student, StudentAccount, TopUpRequest, User, Wallet, WalletTransaction, db
from bumm_service import (
    BUMMConflict, BUMMForbidden, BUMMInvalid, BUMMLedgerError, BUMMNotFound,
    add_business_unit_member, available_settlement_minor, create_business_unit,
    create_product, get_wallet_limits, mark_settlement_paid, resolve_settlement,
    restock_product, submit_settlement, update_wallet_limits,
)
from rbac import TenantSelectionRequired, UnauthorizedTenant, accessible_school_ids, has_permission, resolve_active_school
from mongo_store import MongoStateStore, MongoStoreError, MongoWriteConflict
from pos_service import (
    POSConflict,
    POSForbidden,
    POSInvalidRequest,
    POSNotFound,
    create_purchase,
)
from wallet_service import (
    Conflict as WalletConflict,
    Forbidden as WalletForbidden,
    InvalidAmount as WalletInvalidAmount,
    LedgerConfigurationError,
    NotFound as WalletNotFound,
    WalletWorkflowError,
    create_topup_request,
    resolve_topup_request as resolve_relational_topup_request,
)

app = Flask(__name__, static_folder="public/static", static_url_path="/static")
_is_vercel = os.environ.get("VERCEL", "").lower() in ("1", "true", "yes")
_secret_key = os.environ.get("SECRET_KEY")
if _is_vercel and not _secret_key:
    raise RuntimeError("SECRET_KEY must be configured in the Vercel project environment.")
_database_url = os.environ.get("DATABASE_URL")
if not _database_url:
    _sqlite_path = Path("/tmp/fyyapik-development.db") if _is_vercel else Path(app.instance_path) / "fyyapik-development.db"
    if not _is_vercel:
        _sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    _database_url = "sqlite:///" + _sqlite_path.as_posix()
if _database_url.startswith("postgres://"):
    _database_url = "postgresql+psycopg://" + _database_url[len("postgres://"):]
elif _database_url.startswith("postgresql://") and "+" not in _database_url.split(":", 1)[0]:
    _database_url = "postgresql+psycopg://" + _database_url[len("postgresql://"):]
app.config["SQLALCHEMY_DATABASE_URI"] = _database_url
app.config["MONGODB_URI"] = os.environ.get("MONGODB_URI", "").strip()
app.config["MONGODB_DATABASE"] = os.environ.get("MONGODB_DATABASE", "fyyapik").strip()
app.config["RELATIONAL_API_ENABLED"] = os.environ.get("FYYAPIK_RELATIONAL_API_ENABLED", "").lower() in {"1", "true", "yes"}
# Simulator payments are deliberately restricted to local/dev environments.
app.config["POS_SIMULATOR_ENABLED"] = (
    not _is_vercel
    and os.environ.get("FYYAPIK_POS_SIMULATOR_ENABLED", "").lower() in {"1", "true", "yes"}
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
db.init_app(app)
migrate = Migrate(app, db, compare_type=True)
app.config["SECRET_KEY"] = _secret_key or "dev-only-change-this-secret"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
app.config["SESSION_REFRESH_EACH_REQUEST"] = True
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = _is_vercel
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

SEED_FILE = Path(__file__).parent / "data" / "db.json"
# This remains the local/fallback JSON path; Atlas is selected when MONGODB_URI is configured.
# Relational wallet/ledger tables continue to use the independent SQL DATABASE_URL.
DATA_FILE = Path(os.environ.get("FYYAPIK_DATA_FILE", "/tmp/fyyapik-db.json" if os.environ.get("VERCEL") else str(SEED_FILE)))
_DB_LOCK = threading.RLock()
_MONGO_STORES = {}
_MONGO_STORES_LOCK = threading.RLock()


def _mongo_state_store():
    uri = app.config.get("MONGODB_URI", "").strip()
    if not uri:
        return None
    database_name = app.config.get("MONGODB_DATABASE", "fyyapik").strip()
    key = (uri, database_name)
    with _MONGO_STORES_LOCK:
        if key not in _MONGO_STORES:
            _MONGO_STORES[key] = MongoStateStore(uri, database_name)
        return _MONGO_STORES[key]


def _csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.before_request
def validate_csrf_token():
    if request.path.startswith("/api/v1/") and not app.config.get("RELATIONAL_API_ENABLED", False):
        abort(404)
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    expected = session.get("_csrf_token")
    supplied = request.form.get("_csrf_token") or request.headers.get("X-CSRF-Token", "")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        if request.is_json:
            return jsonify(error="Token keamanan tidak valid. Muat ulang halaman lalu coba lagi."), 400
        abort(400, description="Token keamanan tidak valid. Muat ulang halaman lalu coba lagi.")
    return None


@app.after_request
def prevent_private_page_caching(response):
    has_authenticated_session = bool(session.get("user_id") or session.get("relational_user_id"))
    is_logout = request.endpoint == "logout" or (request.endpoint == "relational_session_api" and request.method == "DELETE")
    if (has_authenticated_session and not request.path.startswith("/static/")) or is_logout:
        response.headers["Cache-Control"] = "no-store, private, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.errorhandler(MongoWriteConflict)
def handle_mongo_write_conflict(_error):
    message = "Data berubah karena permintaan lain. Muat ulang halaman lalu coba kembali."
    if request.is_json:
        return jsonify(error=message), 409
    return message, 409


@app.errorhandler(MongoStoreError)
def handle_mongo_store_error(_error):
    message = "Penyimpanan Atlas tidak tersedia. Data belum disimpan; coba lagi nanti."
    if request.is_json:
        return jsonify(error=message), 503
    return message, 503


def _read_json(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _migrate_db(db):
    version = int(db.get("schema_version", 1))
    if version < 2:
        db.setdefault("topup_requests", [])
        db["schema_version"] = 2
    return db


def load_db():
    mongo_store = _mongo_state_store()
    if mongo_store is not None:
        if has_request_context() and hasattr(g, "_fyyapik_mongo_state"):
            return g._fyyapik_mongo_state
        seed = _migrate_db(_read_json(SEED_FILE))
        state, revision = mongo_store.load_or_initialize(seed, _migrate_db)
        if has_request_context():
            g._fyyapik_mongo_state = state
            g._fyyapik_mongo_revision = revision
        return state
    with _DB_LOCK:
        if not DATA_FILE.exists():
            DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
            seed = _migrate_db(_read_json(SEED_FILE))
            if DATA_FILE != SEED_FILE:
                DATA_FILE.write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return seed
        try:
            db = _read_json(DATA_FILE)
            original_version = int(db.get("schema_version", 1))
            db = _migrate_db(db)
            if original_version < 2:
                save_db(db)
            return db
        except (OSError, json.JSONDecodeError):
            return _migrate_db(_read_json(SEED_FILE))


def save_db(db):
    mongo_store = _mongo_state_store()
    if mongo_store is not None:
        expected_revision = getattr(g, "_fyyapik_mongo_revision", None) if has_request_context() else None
        revision = mongo_store.save(db, expected_revision)
        if has_request_context():
            g._fyyapik_mongo_state = db
            g._fyyapik_mongo_revision = revision
        return
    with _DB_LOCK:
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = DATA_FILE.with_suffix(DATA_FILE.suffix + ".tmp")
        temporary.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(DATA_FILE)


def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    db = load_db()
    user = next((item for item in db["users"] if item["id"] == user_id), None)
    if (
        not user
        or user.get("active", True) is False
        or session.get("_session_version") != user.get("session_version", 0)
    ):
        session.clear()
        return None
    return user


def login_path(role):
    return "admin_login" if role == "admin" else "portal_home"


def dashboard_path(role):
    return "/admin/dasboard" if role == "admin" else url_for("student_dashboard")


def login_required(role=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                target_role = role or "nasabah"
                return redirect(url_for(login_path(target_role), next=request.path))
            if role and user["role"] != role:
                flash("Akun ini tidak memiliki akses ke halaman tersebut.", "error")
                return redirect(dashboard_path(user["role"]))
            return view(*args, **kwargs)
        return wrapped
    return decorator

@app.template_filter("rupiah")
def rupiah(value):
    return f"Rp {int(value):,}".replace(",", ".")


@app.context_processor
def inject_user():
    return {"current_user": current_user(), "active": request.endpoint or "", "csrf_token": _csrf_token()}


def _student(db, student_id):
    return next((student for student in db["students"] if student["id"] == student_id), None)


def _transaction_view(db, transaction):
    student = _student(db, transaction["student_id"])
    return {**transaction, "student_name": student["name"] if student else "Siswa dihapus", "student_class": student["class"] if student else "-"}


def _new_transaction(student_id, transaction_type, amount, description, actor):
    return {
        "id": "TRX-" + uuid.uuid4().hex[:10].upper(),
        "student_id": student_id,
        "type": transaction_type,
        "amount": amount,
        "description": description,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "actor": actor,
        "status": "Berhasil",
    }


@app.route("/", methods=["GET", "POST"])
def portal_home():
    if request.method == "GET" and request.path == "/":
        authenticated = current_user()
        if authenticated:
            return redirect(dashboard_path(authenticated["role"]))
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = next((item for item in db["users"] if item["username"] == username and item["role"] == "nasabah"), None)
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["_session_version"] = user.get("session_version", 0)
            next_path = request.form.get("next", "")
            if next_path.startswith("/siswa/") and not next_path.startswith("//"):
                return redirect(next_path)
            return redirect(url_for("student_dashboard"))
        flash("Username atau password siswa/nasabah tidak sesuai.", "error")
    return render_template("entry_login.html", next_path=request.values.get("next", ""))


@app.route("/login", methods=["GET", "POST"])
def legacy_login():
    role = request.values.get("role", "nasabah")
    if role == "admin":
        return redirect(url_for("admin_login", next=request.values.get("next", "")))
    return redirect(url_for("portal_home", next=request.values.get("next", "")))


@app.route("/logout", methods=["POST"])
def logout():
    user = current_user()
    if user:
        with _DB_LOCK:
            db = load_db()
            stored_user = next((item for item in db["users"] if item["id"] == user["id"]), None)
            if stored_user:
                stored_user["session_version"] = stored_user.get("session_version", 0) + 1
                save_db(db)
    session.clear()
    return redirect(url_for("admin_login" if user and user["role"] == "admin" else "portal_home"))


@app.route("/admin")
def admin_root():
    user = current_user()
    if user:
        return redirect(dashboard_path(user["role"]))
    return redirect(url_for("admin_login"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    user = current_user()
    if request.method == "GET" and user:
        return redirect(dashboard_path(user["role"]))
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        admin = next((item for item in db["users"] if item["username"] == username and item["role"] == "admin"), None)
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session.permanent = True
            session["user_id"] = admin["id"]
            session["_session_version"] = admin.get("session_version", 0)
            next_path = request.form.get("next", "")
            if next_path.startswith("/admin/") and not next_path.startswith("//") and next_path != "/admin/login":
                return redirect(next_path)
            return redirect(dashboard_path("admin"))
        flash("Username atau password admin tidak sesuai.", "error")
    return render_template("login.html", role="admin", next_path=request.values.get("next", ""))


@app.route("/admin/dasboard")
@app.route("/admin/dashboard")
@login_required("admin")
def admin_dashboard():
    db = load_db()
    transactions = sorted(db["transactions"], key=lambda item: item["created_at"], reverse=True)
    return render_template(
        "admin_dashboard.html",
        active="admin",
        student_count=len(db["students"]),
        wallet_total=sum(student["balance"] for student in db["students"]),
        transaction_count=len(db["transactions"]),
        recent_transactions=[_transaction_view(db, item) for item in transactions[:6]],
        students=db["students"],
    )

@app.route("/admin/siswa")
@login_required("admin")
def admin_students():
    db = load_db()
    return render_template("admin_students.html", active="admin-siswa", students=db["students"])


@app.route("/admin/transaksi")
@login_required("admin")
def admin_transactions():
    db = load_db()
    transactions = sorted(db["transactions"], key=lambda item: item["created_at"], reverse=True)
    return render_template("admin_transactions.html", active="admin-transaksi", transactions=[_transaction_view(db, item) for item in transactions])


@app.route("/admin/topup")
@login_required("admin")
def admin_topup_requests():
    db = load_db()
    students = {student["id"]: student for student in db["students"]}
    requests = []
    for item in sorted(db.get("topup_requests", []), key=lambda row: row["created_at"], reverse=True):
        student = students.get(item["student_id"], {})
        requests.append({**item, "student_name": student.get("name", "Siswa dihapus"), "student_class": student.get("class", "-")})
    return render_template("admin_topups.html", active="admin-topups", topup_requests=requests)


@app.route("/admin/topup/<request_id>/<action>", methods=["POST"])
@login_required("admin")
def resolve_topup_request(request_id, action):
    if action not in ("approve", "reject"):
        abort(404)
    with _DB_LOCK:
        db = load_db()
        topup_request = next((item for item in db.get("topup_requests", []) if item["id"] == request_id), None)
        if not topup_request:
            abort(404)
        if topup_request.get("status") != "Menunggu Verifikasi":
            flash("Permintaan ini sudah diproses; saldo tidak diubah lagi.", "error")
            return redirect(url_for("admin_topup_requests"))
        student = _student(db, topup_request["student_id"])
        if not student:
            abort(409)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        actor = current_user()["display_name"]
        if action == "approve":
            amount = int(topup_request["amount"])
            if amount < 15000 or amount > 5000000:
                abort(409)
            student["balance"] += amount
            transaction = _new_transaction(student["id"], "topup", amount, "Verifikasi isi saldo", actor)
            transaction["created_at"] = now
            transaction["topup_request_id"] = topup_request["id"]
            db["transactions"].append(transaction)
            topup_request["transaction_id"] = transaction["id"]
            topup_request["status"] = "Disetujui"
            flash("Dana sudah diverifikasi; saldo siswa diperbarui dan transaksi tercatat.", "success")
        else:
            topup_request["status"] = "Ditolak"
            flash("Permintaan isi saldo ditolak; saldo tidak berubah.", "success")
        topup_request["resolved_at"] = now
        topup_request["resolved_by"] = actor
        save_db(db)
    return redirect(url_for("admin_topup_requests"))


def _nasabah_context():
    db = load_db()
    user = current_user()
    student = _student(db, user.get("student_id"))
    if not student:
        abort(404)
    transactions = sorted((item for item in db["transactions"] if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    bills = [item for item in db.get("bills", []) if item["student_id"] == student["id"]]
    announcement = next((item for item in reversed(db["announcements"]) if item.get("published")), None)
    return db, student, transactions, bills, announcement


def _render_nasabah_page(view, **extra):
    db, student, transactions, bills, announcement = _nasabah_context()
    context = {
        "view": view,
        "student": student,
        "transactions": transactions[:20],
        "bills": bills,
        "announcement": announcement,
        "unpaid_bill_count": sum(1 for bill in bills if bill["paid_amount"] < bill["amount"]),
        "unpaid_bill_total": sum(max(0, bill["amount"] - bill["paid_amount"]) for bill in bills),
        "topup_requests": sorted((item for item in db.get("topup_requests", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True),
        "payments": sorted((item for item in db.get("payments", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True),
    }
    context.update(extra)
    templates = {"topup": "student/topup.html", "bills": "student/bills.html"}
    return render_template(templates.get(view, "user_dashboard.html"), **context)


@app.route("/user")
@app.route("/nasabah")
@app.route("/siswa")
@app.route("/siswa/home")
@app.route("/siswa/dashboard")
@app.route("/siswa/dasboard")
@login_required("nasabah")
def student_dashboard():
    return _render_nasabah_page("home")


@app.route("/siswa/wallet")
@login_required("nasabah")
def student_wallet():
    db, student, transactions, bills, _ = _nasabah_context()
    tab = request.args.get("tab", "saldo")
    if tab not in ("saldo", "topup", "transaksi"):
        tab = "saldo"
    topups = [tx for tx in transactions if tx.get("type") in ("topup", "setor")]
    return _render_nasabah_page("wallet", transactions=transactions[:20], topups=topups[:20], tab=tab)


@app.route("/siswa/wallet/top_up", methods=["GET", "POST"])
@login_required("nasabah")
def student_top_up():
    if request.method == "POST":
        try:
            amount = int(request.form.get("amount", "0"))
        except ValueError:
            amount = 0
        if amount < 15000 or amount > 5000000:
            flash("Nominal top up harus antara Rp 15.000 sampai Rp 5.000.000.", "error")
            return redirect(url_for("student_top_up"))
        with _DB_LOCK:
            db, student, *_ = _nasabah_context()
            topup_request = {
                "id": "TOPUP-" + uuid.uuid4().hex[:10].upper(),
                "student_id": student["id"],
                "amount": amount,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "status": "Menunggu Verifikasi",
                "requested_by": current_user()["display_name"],
            }
            db.setdefault("topup_requests", []).append(topup_request)
            save_db(db)
        flash("Permintaan isi saldo tercatat dan menunggu verifikasi admin. Saldo belum berubah.", "success")
        return redirect(url_for("student_wallet", tab="topup"))
    _, student, *_ = _nasabah_context()
    return _render_nasabah_page("topup")


def _render_student_bill_list(category):
    db, student, _, bills, _ = _nasabah_context()
    visible_bills = [bill for bill in bills if bill["category"] == category]
    cart_ids = session.get("bill_cart", [])
    cart = [bill for bill in bills if bill["id"] in cart_ids and bill["paid_amount"] < bill["amount"]]
    return _render_nasabah_page("bills", bills=visible_bills, category=category, cart=cart, cart_total=sum(b["amount"]-b["paid_amount"] for b in cart), bill_count=len(visible_bills))


@app.route("/siswa/spp")
@login_required("nasabah")
def student_spp():
    return _render_student_bill_list("bulanan")


@app.route("/siswa/daftar-tagihan")
@login_required("nasabah")
def student_bills():
    category = request.args.get("jenis", "non-bulanan")
    if category not in ("non-bulanan", "bulanan"):
        category = "non-bulanan"
    return _render_student_bill_list(category)


@app.route("/siswa/cart/add/<bill_id>", methods=["POST"])
@login_required("nasabah")
def add_bill_to_cart(bill_id):
    db, _, _, bills, _ = _nasabah_context()
    bill = next((item for item in bills if item["id"] == bill_id and item["paid_amount"] < item["amount"]), None)
    if not bill:
        abort(404)
    cart = session.get("bill_cart", [])
    if bill_id not in cart:
        cart.append(bill_id)
    session["bill_cart"] = cart
    return redirect(url_for("student_bills", jenis=bill["category"]))


@app.route("/siswa/cart/remove/<bill_id>", methods=["POST"])
@login_required("nasabah")
def remove_bill_from_cart(bill_id):
    session["bill_cart"] = [item for item in session.get("bill_cart", []) if item != bill_id]
    return redirect(url_for("student_bills"))


@app.route("/siswa/checkout", methods=["POST"])
@login_required("nasabah")
def checkout_bills():
    with _DB_LOCK:
        db, student, *_ = _nasabah_context()
        cart_ids = session.get("bill_cart", [])
        bills = [bill for bill in db.get("bills", []) if bill["student_id"] == student["id"] and bill["id"] in cart_ids]
        total = sum(max(0, bill["amount"] - bill["paid_amount"]) for bill in bills)
        if not bills or total <= 0:
            flash("Pilih tagihan terlebih dahulu.", "error")
            return redirect(url_for("student_bills"))
        if student["balance"] < total:
            flash("Saldo dompet tidak cukup untuk membayar tagihan pilihan.", "error")
            return redirect(url_for("student_bills"))
        student["balance"] -= total
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        db.setdefault("payments", [])
        for bill in bills:
            amount = max(0, bill["amount"] - bill["paid_amount"])
            if amount == 0:
                continue
            bill["paid_amount"] += amount
            transaction = _new_transaction(student["id"], "tagihan", amount, f"Pembayaran {bill['title']}", current_user()["display_name"])
            transaction["created_at"] = now
            transaction["bill_id"] = bill["id"]
            db["transactions"].append(transaction)
            db["payments"].append({"id": transaction["id"], "student_id": student["id"], "bill_id": bill["id"], "title": bill["title"], "amount": amount, "created_at": now, "status": "Berhasil"})
        save_db(db)
    session["bill_cart"] = []
    flash("Pembayaran tagihan berhasil.", "success")
    return redirect(url_for("student_payment_history"))


@app.route("/siswa/riwayat-pembayaran")
@login_required("nasabah")
def student_payment_history():
    db, student, *_ = _nasabah_context()
    payments = sorted((item for item in db.get("payments", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    return _render_nasabah_page("payments", payments=payments)


@app.route("/siswa/angsuran", methods=["GET", "POST"])
@login_required("nasabah")
def student_installments():
    if request.method == "POST":
        bill_id = request.form.get("bill_id", "")
        try:
            amount = int(request.form.get("amount", "0"))
        except ValueError:
            amount = 0
        with _DB_LOCK:
            db, student, *_ = _nasabah_context()
            bill = next((item for item in db.get("bills", []) if item["id"] == bill_id and item["student_id"] == student["id"]), None)
            remaining = bill["amount"] - bill["paid_amount"] if bill else 0
            if not bill or not bill.get("installment_allowed") or amount < 1000 or amount > remaining:
                flash("Nominal angsuran tidak valid.", "error")
                return redirect(url_for("student_installments"))
            if student["balance"] < amount:
                flash("Saldo dompet tidak cukup.", "error")
                return redirect(url_for("student_installments"))
            student["balance"] -= amount
            bill["paid_amount"] += amount
            transaction = _new_transaction(student["id"], "angsuran", amount, f"Angsuran {bill['title']}", current_user()["display_name"])
            transaction["bill_id"] = bill["id"]
            db["transactions"].append(transaction)
            db.setdefault("payments", []).append({"id": transaction["id"], "student_id": student["id"], "bill_id": bill["id"], "title": transaction["description"], "amount": amount, "created_at": transaction["created_at"], "status": "Berhasil"})
            save_db(db)
        flash("Angsuran berhasil dibayar.", "success")
        return redirect(url_for("student_installments"))
    db, student, _, bills, _ = _nasabah_context()
    installments = [bill for bill in bills if bill.get("installment_allowed") and bill["paid_amount"] < bill["amount"]]
    return _render_nasabah_page("installments", bills=installments)


@app.route("/siswa/tabungan", methods=["GET", "POST"])
@login_required("nasabah")
def student_savings():
    if request.method == "POST":
        try:
            amount = int(request.form.get("amount", "0"))
        except ValueError:
            amount = 0
        action = request.form.get("action", "setor")
        with _DB_LOCK:
            db, student, *_ = _nasabah_context()
            if amount < 1000 or action not in ("setor", "tarik") or (action == "tarik" and student.get("savings_balance", 0) < amount):
                flash("Nominal transaksi tabungan tidak valid.", "error")
                return redirect(url_for("student_savings"))
            student["savings_balance"] = student.get("savings_balance", 0) + (amount if action == "setor" else -amount)
            db.setdefault("savings_transactions", []).append({"id": "SAV-"+uuid.uuid4().hex[:8].upper(), "student_id": student["id"], "type": action, "amount": amount, "description": "Setor tabungan" if action == "setor" else "Tarik tabungan", "created_at": datetime.now().astimezone().isoformat(timespec="seconds")})
            save_db(db)
        flash("Transaksi tabungan berhasil.", "success")
        return redirect(url_for("student_savings"))
    db, student, *_ = _nasabah_context()
    history = sorted((item for item in db.get("savings_transactions", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    return _render_nasabah_page("savings", history=history[:10])


@app.route("/siswa/infaq", methods=["GET", "POST"])
@login_required("nasabah")
def student_infaq():
    if request.method == "POST":
        try:
            amount = int(request.form.get("amount", "0"))
        except ValueError:
            amount = 0
        with _DB_LOCK:
            db, student, *_ = _nasabah_context()
            if amount < 1000 or amount > student["balance"]:
                flash("Nominal infaq tidak valid atau saldo tidak cukup.", "error")
                return redirect(url_for("student_infaq"))
            student["balance"] -= amount
            transaction = _new_transaction(student["id"], "infaq", amount, request.form.get("note", "Infaq siswa")[:100], current_user()["display_name"])
            db["transactions"].append(transaction)
            db.setdefault("infaq_transactions", []).append(transaction)
            save_db(db)
        flash("Terima kasih, infaq berhasil dicatat.", "success")
        return redirect(url_for("student_infaq"))
    db, student, *_ = _nasabah_context()
    history = sorted((item for item in db.get("infaq_transactions", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    return _render_nasabah_page("infaq", history=history[:10])


@app.route("/siswa/pendidikan")
@login_required("nasabah")
def student_education():
    _, student, *_ = _nasabah_context()
    return _render_nasabah_page("education")


@app.route("/siswa/profile", methods=["GET", "POST"])
@login_required("nasabah")
def student_profile():
    if request.method == "POST":
        with _DB_LOCK:
            db, student, *_ = _nasabah_context()
            student["email"] = request.form.get("email", student.get("email", ""))[:100]
            student["phone"] = request.form.get("phone", student.get("phone", ""))[:30]
            save_db(db)
        flash("Profil berhasil diperbarui.", "success")
        return redirect(url_for("student_profile"))
    _, student, *_ = _nasabah_context()
    return _render_nasabah_page("profile")


@app.route("/siswa/notifications")
@login_required("nasabah")
def student_notifications():
    db, student, *_ = _nasabah_context()
    announcements = [item for item in db["announcements"] if item.get("published")]
    return _render_nasabah_page("notifications", announcements=announcements)


@app.route("/dompet/cek-saldo")
@login_required("admin")
def cek_saldo():
    return render_template("cek_saldo.html", students=load_db()["students"], active="cek-saldo")


@app.route("/api/students")
@login_required("admin")
def search_students():
    query = request.args.get("q", "").strip().lower()
    students = load_db()["students"]
    results = [s for s in students if query in s["name"].lower() or query in s["id"].lower() or query in s["class"].lower()]
    return jsonify(results[:10])


@app.route("/api/students/<student_id>")
@login_required("admin")
def student_detail(student_id):
    student = _student(load_db(), student_id)
    if not student:
        return jsonify({"error": "Siswa tidak ditemukan"}), 404
    return jsonify(student)


@app.route("/api/admin/transactions", methods=["POST"])
@login_required("admin")
def create_transaction():
    payload = request.get_json(silent=True) or request.form
    student_id = str(payload.get("student_id", "")).strip()
    transaction_type = str(payload.get("type", "")).strip().lower()
    description = str(payload.get("description", "")).strip()[:120]
    try:
        amount = int(payload.get("amount", 0))
    except (TypeError, ValueError):
        return jsonify(error="Jumlah harus berupa angka bulat."), 400
    if transaction_type not in ("setor", "tarik"):
        return jsonify(error="Jenis transaksi tidak valid."), 400
    if amount < 1000 or amount > 10000000:
        return jsonify(error="Jumlah transaksi harus antara Rp 1.000 dan Rp 10.000.000."), 400

    with _DB_LOCK:
        db = load_db()
        student = _student(db, student_id)
        if not student:
            return jsonify(error="Siswa tidak ditemukan."), 404
        if transaction_type == "tarik" and amount > student["balance"]:
            return jsonify(error="Saldo siswa tidak mencukupi."), 400
        student["balance"] += amount if transaction_type == "setor" else -amount
        if transaction_type == "tarik":
            student["daily_spent"] += amount
            student["weekly_spent"] += amount
        transaction = {
            "id": "TRX-" + uuid.uuid4().hex[:10].upper(),
            "student_id": student_id,
            "type": transaction_type,
            "amount": amount,
            "description": description or ("Setor tunai" if transaction_type == "setor" else "Penarikan tunai"),
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "actor": current_user()["display_name"],
            "status": "Berhasil",
        }
        db["transactions"].append(transaction)
        try:
            save_db(db)
        except OSError:
            return jsonify(error="Penyimpanan JSON tidak dapat ditulis. Gunakan database persisten untuk deployment produksi."), 503
    return jsonify(ok=True, student=student, transaction=_transaction_view(db, transaction)), 201


@app.route("/api/user/transactions")
@login_required("nasabah")
def user_transactions():
    db = load_db()
    student_id = current_user().get("student_id")
    transactions = sorted((item for item in db["transactions"] if item["student_id"] == student_id), key=lambda item: item["created_at"], reverse=True)
    return jsonify(transactions)


@app.route("/<path:page>")
def missing_page(page):
    abort(404)


def _relational_api_error(message, status):
    return jsonify(error=message), status


def _relational_identity(*, require_school=True):
    user_id = session.get("relational_user_id")
    school_id = session.get("relational_school_id")
    if not user_id:
        return None, None, _relational_api_error("Authentication required", 401)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        user = sql_session.execute(select(User).where(User.id == user_id, User.status == "active")).scalar_one_or_none()
        if user is None or session.get("relational_session_version") != user.session_version:
            session.clear()
            return None, None, _relational_api_error("Session is no longer valid", 401)
    if require_school:
        try:
            verified_school_id = resolve_active_school(user_id, school_id)
        except TenantSelectionRequired:
            return None, None, _relational_api_error("School selection is required", 409)
        except UnauthorizedTenant:
            session.clear()
            return None, None, _relational_api_error("No active access to this school", 403)
        return user, verified_school_id, None
    return user, school_id, None


def _relational_student_link(user_id, school_id, requested_student_id=None):
    statement = select(StudentAccount, Student, Wallet).join(
        Student,
        (Student.id == StudentAccount.student_id) & (Student.school_id == StudentAccount.school_id),
    ).join(
        Wallet,
        (Wallet.student_id == Student.id) & (Wallet.school_id == Student.school_id),
    ).where(
        StudentAccount.user_id == user_id,
        StudentAccount.school_id == school_id,
        StudentAccount.status == "active",
        Student.status == "active",
        Wallet.status == "active",
    )
    if requested_student_id:
        statement = statement.where(StudentAccount.student_id == requested_student_id)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        matches = sql_session.execute(statement).all()
    if not matches:
        return None, None, None, _relational_api_error("No active linked student wallet found", 404)
    if len(matches) != 1:
        return None, None, None, _relational_api_error("Specify one linked student account", 409)
    return (*matches[0], None)


@app.route("/api/v1/session", methods=["GET", "POST", "DELETE"])
def relational_session_api():
    if request.method == "DELETE":
        user_id = session.get("relational_user_id")
        if user_id:
            with Session(db.engine, expire_on_commit=False) as sql_session:
                user = sql_session.get(User, user_id)
                if user is not None:
                    user.session_version += 1
                    sql_session.commit()
        session.clear()
        return jsonify(authenticated=False), 200
    if request.method == "GET":
        user, school_id, error = _relational_identity()
        if error:
            return jsonify(authenticated=False, csrf_token=_csrf_token())
        return jsonify(authenticated=True, user_id=user.id, full_name=user.full_name, school_id=school_id, csrf_token=_csrf_token())

    payload = request.get_json(silent=True) or {}
    email = payload.get("email", "")
    password = payload.get("password", "")
    if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
        return _relational_api_error("Email and password are required", 400)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        user = sql_session.execute(select(User).where(User.email == email.strip().lower(), User.status == "active")).scalar_one_or_none()
        if user is None or not check_password_hash(user.password_hash, password):
            return _relational_api_error("Invalid credentials", 401)
        user_id, session_version = user.id, user.session_version
    requested_school_id = payload.get("school_id")
    if requested_school_id is not None and not isinstance(requested_school_id, str):
        return _relational_api_error("Invalid school selection", 400)
    try:
        school_id = resolve_active_school(user_id, requested_school_id)
    except TenantSelectionRequired:
        allowed_ids = accessible_school_ids(user_id)
        with Session(db.engine, expire_on_commit=False) as sql_session:
            schools = sql_session.execute(select(School.id, School.name).where(School.id.in_(allowed_ids)).order_by(School.name)).all()
        return jsonify(error="Select one of your authorized schools", schools=[{"id": school_id, "name": name} for school_id, name in schools]), 409
    except UnauthorizedTenant:
        return _relational_api_error("No active access to this school", 403)
    session.clear()
    session.permanent = True
    session["relational_user_id"] = user_id
    session["relational_school_id"] = school_id
    session["relational_session_version"] = session_version
    return jsonify(authenticated=True, user_id=user_id, school_id=school_id, csrf_token=_csrf_token()), 200


@app.route("/api/v1/wallet", methods=["GET"])
def relational_wallet_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "wallet.read"):
        return _relational_api_error("Permission denied", 403)
    requested_student_id = request.args.get("student_id")
    account, student, wallet, error = _relational_student_link(user.id, school_id, requested_student_id)
    if error:
        return error
    with Session(db.engine, expire_on_commit=False) as sql_session:
        rows = sql_session.execute(select(WalletTransaction).where(
            WalletTransaction.school_id == school_id,
            WalletTransaction.wallet_id == wallet.id,
            WalletTransaction.status == "posted",
        ).order_by(WalletTransaction.created_at.desc()).limit(50)).scalars().all()
        transactions = [{
            "reference": row.reference,
            "kind": row.kind,
            "amount_minor": row.amount_minor,
            "balance_before_minor": row.balance_before_minor,
            "balance_after_minor": row.balance_after_minor,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row in rows]
    return jsonify(
        school_id=school_id,
        student={"id": student.id, "student_number": student.student_number, "full_name": student.full_name},
        wallet={
            "currency": wallet.currency,
            "balance_minor": wallet.balance_minor,
            "status": wallet.status,
            "daily_limit_minor": wallet.daily_limit_minor,
            "weekly_limit_minor": wallet.weekly_limit_minor,
            "per_transaction_limit_minor": wallet.per_transaction_limit_minor,
        },
        transactions=transactions,
    )


@app.route("/api/v1/wallet/topups", methods=["POST"])
def relational_wallet_topup_create_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "wallet.topup.request"):
        return _relational_api_error("Permission denied", 403)
    payload = request.get_json(silent=True) or {}
    student_id = payload.get("student_id")
    amount_minor = payload.get("amount_minor")
    if not isinstance(student_id, str) or not student_id:
        account, student, _wallet, link_error = _relational_student_link(user.id, school_id)
        if link_error:
            return link_error
        student_id = student.id
    else:
        account, student, _wallet, link_error = _relational_student_link(user.id, school_id, student_id)
        if link_error:
            return link_error
    try:
        record = create_topup_request(
            school_id=school_id,
            student_id=student_id,
            amount_minor=amount_minor,
            requested_by=user.id,
            idempotency_key=request.headers.get("Idempotency-Key", ""),
        )
    except WalletInvalidAmount as exc:
        return _relational_api_error(str(exc), 400)
    except WalletForbidden:
        return _relational_api_error("Permission denied", 403)
    except WalletNotFound:
        return _relational_api_error("Student wallet not found", 404)
    except WalletConflict as exc:
        return _relational_api_error(str(exc), 409)
    return jsonify(id=record.id, reference=record.reference, status=record.status, amount_minor=record.amount_minor), 201


@app.route("/api/v1/admin/topups", methods=["GET"])
def relational_admin_topups_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "wallet.read"):
        return _relational_api_error("Permission denied", 403)
    status = request.args.get("status", "pending")
    if status not in {"pending", "approved", "rejected"}:
        return _relational_api_error("Invalid status filter", 400)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        rows = sql_session.execute(select(TopUpRequest, Student).join(
            Student,
            (Student.id == TopUpRequest.student_id) & (Student.school_id == TopUpRequest.school_id),
        ).where(TopUpRequest.school_id == school_id, TopUpRequest.status == status)
         .order_by(TopUpRequest.created_at.desc()).limit(100)).all()
    return jsonify(topups=[{
        "id": item.id,
        "reference": item.reference,
        "student_id": student.id,
        "student_name": student.full_name,
        "student_number": student.student_number,
        "amount_minor": item.amount_minor,
        "status": item.status,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item, student in rows])


@app.route("/api/v1/admin/topups/<request_id>/<action>", methods=["POST"])
def relational_admin_topup_resolve_api(request_id, action):
    user, school_id, error = _relational_identity()
    if error:
        return error
    if action not in {"approve", "reject"}:
        return _relational_api_error("Invalid action", 400)
    if not has_permission(user.id, school_id, "wallet.topup.approve"):
        return _relational_api_error("Permission denied", 403)
    try:
        record = resolve_relational_topup_request(
            school_id=school_id,
            request_id=request_id,
            resolved_by=user.id,
            approve=action == "approve",
        )
    except WalletForbidden:
        return _relational_api_error("Permission denied", 403)
    except WalletNotFound:
        return _relational_api_error("Top-up request not found", 404)
    except WalletConflict as exc:
        return _relational_api_error(str(exc), 409)
    except LedgerConfigurationError:
        return _relational_api_error("School ledger is not configured", 503)
    except WalletWorkflowError:
        return _relational_api_error("Unable to process top-up request", 400)
    return jsonify(id=record.id, reference=record.reference, status=record.status), 200


@app.route("/bumm")
def bumm_client():
    return render_template("bumm.html")


def _bumm_error_response(exc):
    if isinstance(exc, BUMMForbidden):
        return _relational_api_error(str(exc), 403)
    if isinstance(exc, BUMMNotFound):
        return _relational_api_error(str(exc), 404)
    if isinstance(exc, BUMMConflict):
        return _relational_api_error(str(exc), 409)
    if isinstance(exc, BUMMInvalid):
        return _relational_api_error(str(exc), 400)
    if isinstance(exc, BUMMLedgerError):
        return _relational_api_error(str(exc), 503)
    return _relational_api_error("BUMM request could not be processed", 400)


def _bumm_unit_access(user_id, school_id, unit_id, *, roles=None):
    with Session(db.engine, expire_on_commit=False) as sql_session:
        unit = sql_session.execute(select(BusinessUnit).where(
            BusinessUnit.id == unit_id,
            BusinessUnit.school_id == school_id,
            BusinessUnit.status == "active",
        )).scalar_one_or_none()
        if unit is None:
            return None, None
        membership = sql_session.execute(select(BusinessUnitMembership).where(
            BusinessUnitMembership.school_id == school_id,
            BusinessUnitMembership.business_unit_id == unit_id,
            BusinessUnitMembership.user_id == user_id,
            BusinessUnitMembership.status == "active",
        )).scalar_one_or_none()
        if membership:
            return unit, membership.role
        if has_permission(user_id, school_id, "business_units.read"):
            return unit, "foundation"
        return None, None


@app.route("/api/v1/bumm/overview", methods=["GET"])
def bumm_overview_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "business_units.read"):
        return _relational_api_error("Permission denied", 403)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        units = sql_session.execute(select(BusinessUnit).where(
            BusinessUnit.school_id == school_id,
            BusinessUnit.status == "active",
        ).order_by(BusinessUnit.name)).scalars().all()
        unit_ids = [unit.id for unit in units]
        rows = sql_session.execute(select(SalesTransaction).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id.in_(unit_ids or ["__none__"]),
            SalesTransaction.status == "posted",
        ).order_by(SalesTransaction.created_at.desc()).limit(150)).scalars().all()
        member_rows = sql_session.execute(select(BusinessUnitMembership).where(
            BusinessUnitMembership.school_id == school_id,
            BusinessUnitMembership.business_unit_id.in_(unit_ids or ["__none__"]),
            BusinessUnitMembership.status == "active",
        )).scalars().all()
        products = sql_session.execute(select(Product).where(
            Product.school_id == school_id,
            Product.business_unit_id.in_(unit_ids or ["__none__"]),
            Product.status == "active",
        )).scalars().all()
        school = sql_session.get(School, school_id)
        organization_id = school.organization_id if school else None
        manager_ids = {m.user_id for m in member_rows}
        member_users = {u.id: u for u in sql_session.execute(select(User).where(User.id.in_(manager_ids or ["__none__"]))).scalars()}
        try:
            school_zone = ZoneInfo(school.timezone if school else "UTC")
        except (ZoneInfoNotFoundError, ValueError):
            school_zone = timezone.utc
        local_today = datetime.now(school_zone).date()
        start_local = datetime.combine(local_today, datetime.min.time(), tzinfo=school_zone)
        end_local = datetime.combine(local_today + timedelta(days=1), datetime.min.time(), tzinfo=school_zone)
        totals = dict(sql_session.execute(select(SalesTransaction.business_unit_id, func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id.in_(unit_ids or ["__none__"]),
            SalesTransaction.status == "posted",
        ).group_by(SalesTransaction.business_unit_id)).all())
        daily_units = dict(sql_session.execute(select(SalesTransaction.business_unit_id, func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id.in_(unit_ids or ["__none__"]),
            SalesTransaction.status == "posted",
            SalesTransaction.created_at >= start_local.astimezone(timezone.utc),
            SalesTransaction.created_at < end_local.astimezone(timezone.utc),
        ).group_by(SalesTransaction.business_unit_id)).all())
    return jsonify(
        school={"id": school_id, "organization_id": organization_id},
        can_manage=has_permission(user.id, school_id, "business_units.manage"),
        can_manage_users=has_permission(user.id, school_id, "business_units.users.manage"),
        can_review_settlements=has_permission(user.id, school_id, "business_units.settlement.approve"),
        can_pay_settlements=has_permission(user.id, school_id, "business_units.settlement.pay"),
        can_manage_limits=has_permission(user.id, school_id, "wallet.limits.manage"),
        units=[{
            "id": unit.id, "name": unit.name, "slug": unit.slug, "category": unit.category,
            "pos_mode": unit.pos_mode, "status": unit.status,
            "today_sales_minor": int(daily_units.get(unit.id, 0)),
            "sales_minor": int(totals.get(unit.id, 0)),
            "product_count": sum(1 for p in products if p.business_unit_id == unit.id),
            "member_count": sum(1 for m in member_rows if m.business_unit_id == unit.id),
            "current_role": next((m.role for m in member_rows if m.business_unit_id == unit.id and m.user_id == user.id), None),
            "members": [{"id": m.id, "email": member_users[m.user_id].email, "name": member_users[m.user_id].full_name, "role": m.role} for m in member_rows if m.business_unit_id == unit.id and m.user_id in member_users],
        } for unit in units],
        recent_sales=[{
            "reference": tx.reference, "business_unit_id": tx.business_unit_id,
            "amount_minor": tx.amount_minor, "status": tx.status,
            "created_at": tx.created_at.isoformat() if tx.created_at else None,
        } for tx in rows[:30]],
    )


@app.route("/api/v1/bumm/units", methods=["POST"])
def bumm_create_unit_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    with Session(db.engine, expire_on_commit=False) as sql_session:
        school = sql_session.get(School, school_id)
        organization_id = school.organization_id if school else None
    if not organization_id:
        return _relational_api_error("Sekolah belum terhubung ke yayasan", 409)
    try:
        unit = create_business_unit(
            organization_id=organization_id, school_id=school_id,
            name=payload.get("name"), category=payload.get("category"),
            pos_mode=payload.get("pos_mode"), created_by=user.id,
            manager_email=payload.get("manager_email") or None,
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    except IntegrityError:
        return _relational_api_error("Nama unit sudah digunakan di sekolah ini", 409)
    return jsonify(id=unit.id, name=unit.name, slug=unit.slug), 201


@app.route("/api/v1/bumm/units/<unit_id>/members", methods=["POST"])
def bumm_add_member_api(unit_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    try:
        member = add_business_unit_member(
            school_id=school_id, business_unit_id=unit_id, actor_user_id=user.id,
            email=payload.get("email", ""), role=payload.get("role", "cashier"),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    except IntegrityError:
        return _relational_api_error("Keanggotaan unit berubah pada saat yang sama; muat ulang", 409)
    return jsonify(id=member.id, user_id=member.user_id, role=member.role, status=member.status), 201


@app.route("/api/v1/bumm/units/<unit_id>/products", methods=["GET", "POST"])
def bumm_products_api(unit_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    unit, _role = _bumm_unit_access(user.id, school_id, unit_id)
    if unit is None:
        return _relational_api_error("Unit usaha tidak ditemukan atau tidak dapat diakses", 404)
    if request.method == "GET":
        if not has_permission(user.id, school_id, "products.read") and _role not in {"admin", "manager", "inventory_staff", "foundation"}:
            return _relational_api_error("Permission denied", 403)
        with Session(db.engine, expire_on_commit=False) as sql_session:
            rows = sql_session.execute(select(Product).where(
                Product.school_id == school_id,
                Product.business_unit_id == unit_id,
            ).order_by(Product.name)).scalars().all()
        return jsonify(products=[{
            "id": p.id, "sku": p.sku, "barcode": p.barcode, "name": p.name,
            "unit_price_minor": p.unit_price_minor, "stock_quantity": p.stock_quantity,
            "status": p.status,
        } for p in rows])
    payload = request.get_json(silent=True) or {}
    try:
        product = create_product(
            school_id=school_id, business_unit_id=unit_id, actor_user_id=user.id,
            sku=payload.get("sku"), barcode=payload.get("barcode"), name=payload.get("name"),
            unit_price_minor=payload.get("unit_price_minor"), stock_quantity=payload.get("stock_quantity", 0),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    except IntegrityError:
        return _relational_api_error("SKU atau barcode sudah digunakan di unit ini", 409)
    return jsonify(id=product.id, name=product.name), 201


@app.route("/api/v1/bumm/units/<unit_id>/products/<product_id>/restock", methods=["POST"])
def bumm_restock_api(unit_id, product_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    try:
        product = restock_product(
            school_id=school_id, business_unit_id=unit_id, product_id=product_id,
            actor_user_id=user.id, quantity=payload.get("quantity"),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    return jsonify(id=product.id, stock_quantity=product.stock_quantity)


@app.route("/api/v1/bumm/units/<unit_id>/settlements", methods=["GET", "POST"])
def bumm_settlements_api(unit_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    unit, _role = _bumm_unit_access(user.id, school_id, unit_id)
    if unit is None:
        return _relational_api_error("Unit usaha tidak ditemukan atau tidak dapat diakses", 404)
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        try:
            item = submit_settlement(
                school_id=school_id, business_unit_id=unit_id, actor_user_id=user.id,
                amount_minor=payload.get("amount_minor"),
                idempotency_key=request.headers.get("Idempotency-Key", ""),
            )
        except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
            return _bumm_error_response(exc)
        return jsonify(id=item.id, reference=item.reference, status=item.status, amount_minor=item.amount_minor), 201
    if not has_permission(user.id, school_id, "business_units.read") and _role not in {"admin", "manager", "foundation"}:
        return _relational_api_error("Permission denied", 403)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        items = sql_session.execute(select(SettlementRequest).where(
            SettlementRequest.school_id == school_id,
            SettlementRequest.business_unit_id == unit_id,
        ).order_by(SettlementRequest.created_at.desc()).limit(100)).scalars().all()
        available = available_settlement_minor(school_id=school_id, business_unit_id=unit_id, session=sql_session)
    return jsonify(available_minor=available, settlements=[{
        "id": item.id, "reference": item.reference, "amount_minor": item.amount_minor,
        "status": item.status, "decision_note": item.decision_note,
        "payment_reference": item.payment_reference,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item in items])


@app.route("/api/v1/bumm/settlements/<request_id>/<action>", methods=["POST"])
def bumm_settlement_action_api(request_id, action):
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    with Session(db.engine, expire_on_commit=False) as sql_session:
        school = sql_session.get(School, school_id)
        organization_id = school.organization_id if school else None
        item = sql_session.execute(select(SettlementRequest).where(
            SettlementRequest.school_id == school_id,
            SettlementRequest.id == request_id,
        )).scalar_one_or_none()
    if not organization_id or item is None:
        return _relational_api_error("Settlement tidak ditemukan", 404)
    try:
        if action in {"approve", "reject"}:
            result = resolve_settlement(
                organization_id=organization_id, school_id=school_id,
                request_id=request_id, actor_user_id=user.id,
                approve=action == "approve", note=payload.get("note", ""),
            )
        elif action == "pay":
            result = mark_settlement_paid(
                organization_id=organization_id, school_id=school_id,
                request_id=request_id, actor_user_id=user.id,
                payment_reference=payload.get("payment_reference", ""),
            )
        else:
            return _relational_api_error("Action tidak valid", 400)
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid, BUMMLedgerError) as exc:
        return _bumm_error_response(exc)
    return jsonify(id=result.id, reference=result.reference, status=result.status)


@app.route("/api/v1/bumm/wallet-limits", methods=["GET", "POST"])
def bumm_wallet_limits_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if request.method == "GET":
        student_number = request.args.get("student_number", "")
        if not student_number.strip():
            return _relational_api_error("Nomor siswa wajib diisi", 400)
        try:
            return jsonify(get_wallet_limits(school_id=school_id, student_number=student_number, actor_user_id=user.id))
        except (BUMMForbidden, BUMMNotFound, BUMMInvalid) as exc:
            return _bumm_error_response(exc)
    payload = request.get_json(silent=True) or {}
    try:
        result = update_wallet_limits(
            school_id=school_id, student_number=payload.get("student_number", ""), actor_user_id=user.id,
            daily_limit_minor=payload.get("daily_limit_minor"),
            weekly_limit_minor=payload.get("weekly_limit_minor"),
            per_transaction_limit_minor=payload.get("per_transaction_limit_minor"),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    return jsonify(result)


@app.route("/api/v1/pos/business-units", methods=["GET"])
def relational_pos_business_units_api():
    if not app.config.get("POS_SIMULATOR_ENABLED", False):
        return jsonify(error="POS simulator is disabled; no RFID hardware connection is configured", simulator_enabled=False), 503
    user, school_id, error = _relational_identity()
    if error:
        return error
    with Session(db.engine, expire_on_commit=False) as sql_session:
        rows = sql_session.execute(select(BusinessUnit, BusinessUnitMembership.role).join(
            BusinessUnitMembership,
            (BusinessUnitMembership.school_id == BusinessUnit.school_id)
            & (BusinessUnitMembership.business_unit_id == BusinessUnit.id),
        ).where(
            BusinessUnit.school_id == school_id,
            BusinessUnitMembership.user_id == user.id,
            BusinessUnitMembership.status == "active",
            BusinessUnit.status == "active",
        ).order_by(BusinessUnit.name)).all()
    return jsonify(simulator=True, business_units=[{
        "id": unit.id,
        "name": unit.name,
        "category": unit.category,
        "pos_mode": unit.pos_mode,
        "role": role,
        "payment_device": "simulator-not-hardware",
    } for unit, role in rows])


@app.route("/api/v1/pos/purchases", methods=["POST"])
def relational_pos_purchase_api():
    if not app.config.get("POS_SIMULATOR_ENABLED", False):
        return jsonify(error="POS simulator is disabled; no RFID hardware connection is configured", simulator_enabled=False), 503
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    business_unit_id = payload.get("business_unit_id")
    student_id = payload.get("student_id")
    if not isinstance(business_unit_id, str) or not isinstance(student_id, str):
        return _relational_api_error("Business unit and student identifiers are required", 400)
    try:
        attempt = create_purchase(
            school_id=school_id,
            business_unit_id=business_unit_id,
            student_id=student_id,
            cashier_user_id=user.id,
            idempotency_key=request.headers.get("Idempotency-Key", ""),
            amount_minor=payload.get("amount_minor"),
            items=payload.get("items"),
            device_reference="simulator",
        )
    except POSInvalidRequest as exc:
        return _relational_api_error(str(exc), 400)
    except POSForbidden:
        return _relational_api_error("Cashier is not authorized for this business unit", 403)
    except POSNotFound as exc:
        return _relational_api_error(str(exc), 404)
    except POSConflict as exc:
        return _relational_api_error(str(exc), 409)
    return jsonify(
        simulator=True,
        payment_status="success" if attempt.status == "authorized" else "rejected",
        attempt_id=attempt.id,
        sales_transaction_id=attempt.sales_transaction_id,
        amount_minor=attempt.amount_minor,
        rejection_reason=attempt.rejection_reason,
    ), 200


@app.route("/api/v1/pos/rejections", methods=["GET"])
def relational_pos_rejections_api():
    if not app.config.get("POS_SIMULATOR_ENABLED", False):
        return jsonify(error="POS simulator is disabled; no RFID hardware connection is configured", simulator_enabled=False), 503
    user, school_id, error = _relational_identity()
    if error:
        return error
    unit_id = request.args.get("business_unit_id")
    try:
        limit = max(1, min(int(request.args.get("limit", "50")), 100))
    except ValueError:
        return _relational_api_error("Invalid page size", 400)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        allowed_units = select(BusinessUnitMembership.business_unit_id).where(
            BusinessUnitMembership.school_id == school_id,
            BusinessUnitMembership.user_id == user.id,
            BusinessUnitMembership.status == "active",
            BusinessUnitMembership.role.in_(["admin", "manager"]),
        )
        statement = select(PurchaseAttempt).where(
            PurchaseAttempt.school_id == school_id,
            PurchaseAttempt.business_unit_id.in_(allowed_units),
            PurchaseAttempt.status == "rejected",
        )
        if unit_id:
            statement = statement.where(PurchaseAttempt.business_unit_id == unit_id)
        rows = sql_session.execute(statement.order_by(PurchaseAttempt.created_at.desc()).limit(limit)).scalars().all()
    return jsonify(rejections=[{
        "attempt_id": item.id,
        "business_unit_id": item.business_unit_id,
        "pos_mode": item.pos_mode,
        "amount_minor": item.amount_minor,
        "reason": item.rejection_reason,
        "wallet_balance_minor": item.wallet_balance_minor,
        "daily_remaining_minor": item.daily_remaining_minor,
        "cashier_user_id": item.cashier_user_id,
        "device_reference": item.device_reference,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item in rows])


@app.cli.command("seed-rbac")
def seed_rbac_command():
    """Idempotently populate baseline role and permission definitions."""
    from rbac import initialize_rbac_catalog

    initialize_rbac_catalog()
    print("FyyApik baseline role and permission catalog is ready.")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
