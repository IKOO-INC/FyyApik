from datetime import datetime, timedelta, timezone
from functools import wraps
import click
import csv
import hmac
import io
import json
import os
import re
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import threading
import uuid

from flask import Flask, abort, flash, g, has_request_context, jsonify, make_response, redirect, render_template, request, send_from_directory, session, url_for
from flask_migrate import Migrate
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from werkzeug.security import check_password_hash, generate_password_hash

from database import BusinessUnit, BusinessUnitMembership, InventoryMovement, JournalEntry, LedgerAccount, Organization, OrganizationApplication, OrganizationApplicationEvent, OrganizationMembership, PlatformRoleAssignment, Product, PurchaseAttempt, RFIDCard, RFIDCardEvent, SaleRefund, SalesItem, SalesTransaction, School, SettlementRequest, Student, StudentAccount, TopUpRequest, User, Wallet, WalletTransaction, db
from admin_suite import AdminFeatureError, apply_admin_operation
from cloudinary_storage import CloudinaryStorageError, is_cloudinary_delivery_url, upload_image as upload_cloudinary_image
from bumm_service import (
    BUMMConflict, BUMMForbidden, BUMMInvalid, BUMMLedgerError, BUMMNotFound,
    add_business_unit_member, available_settlement_minor, create_business_unit,
    create_product, create_relational_student, get_wallet_limits, mark_settlement_paid, refund_sale, resolve_settlement,
    restock_product, submit_settlement, update_wallet_limits,
)
from rbac import TenantSelectionRequired, UnauthorizedTenant, accessible_school_ids, has_permission, initialize_rbac_catalog, resolve_active_school
from mongo_store import MongoStateStore, MongoStoreError, MongoWriteConflict
from pos_service import (
    POSConflict,
    POSForbidden,
    POSInvalidRequest,
    POSNotFound,
    create_purchase,
)
from rfid_service import (
    RFIDConflict, RFIDError, RFIDInvalid, RFIDLocked, RFIDNotFound,
    authenticate_card, create_card, update_card_status,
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
_mongodb_uri = os.environ.get("MONGODB_URI", "").strip()
if _is_vercel and not _mongodb_uri:
    raise RuntimeError("MONGODB_URI must be configured in Vercel; serverless JSON/SQLite fallbacks are disabled.")
_database_url = os.environ.get("DATABASE_URL")
if not _database_url:
    if _is_vercel:
        # SQL models are kept for the local, feature-gated relational prototype only.
        # Never create a persistent SQLite database on Vercel as a silent fallback.
        _database_url = "sqlite:///:memory:"
    else:
        _sqlite_path = Path(app.instance_path) / "fyyapik-development.db"
        _sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        _database_url = "sqlite:///" + _sqlite_path.as_posix()
if _database_url.startswith("postgres://"):
    _database_url = "postgresql+psycopg://" + _database_url[len("postgres://"):]
elif _database_url.startswith("postgresql://") and "+" not in _database_url.split(":", 1)[0]:
    _database_url = "postgresql+psycopg://" + _database_url[len("postgresql://"):]
app.config["SQLALCHEMY_DATABASE_URI"] = _database_url
app.config["MONGODB_URI"] = _mongodb_uri
app.config["MONGODB_DATABASE"] = os.environ.get("MONGODB_DATABASE", "fyyapik").strip()
# SQL-backed experimental APIs remain available only in local tests/development;
# production requests must use MongoDB-backed repositories before these are enabled.
app.config["RELATIONAL_API_ENABLED"] = (
    not _is_vercel and os.environ.get("FYYAPIK_RELATIONAL_API_ENABLED", "").lower() in {"1", "true", "yes"}
)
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
BOOTSTRAP_ADMIN_ID = "bootstrap-admin"
BOOTSTRAP_ADMIN_USERNAME = "admin"
BOOTSTRAP_ADMIN_PASSWORD = "FYY"
EMPTY_STATE_VERSION = 4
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
    if request.path == "/develop/db-schema":
        response.headers["Cache-Control"] = "no-store, private, max-age=0"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    has_authenticated_session = bool(session.get("user_id") or session.get("relational_user_id") or session.get("bumm_client_id") or session.get("platform_user_id"))
    is_logout = request.endpoint in {"logout", "bumm_logout", "platform_logout"} or (request.endpoint == "relational_session_api" and request.method == "DELETE")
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


def _empty_application_state():
    """A clean release state: every business-data feature starts empty."""
    return {
        "schema_version": EMPTY_STATE_VERSION,
        "users": [],
        "students": [],
        "transactions": [],
        "announcements": [],
        "bills": [],
        "payments": [],
        "topup_requests": [],
        "savings_transactions": [],
        "infaq_transactions": [],
        "bumm_clients": [],
        "bumm_transactions": [],
        "school_config": {},
        "academic_years": [],
        "school_classes": [],
        "subjects": [],
        "schedules": [],
        "lesson_records": [],
        "library_books": [],
        "library_loans": [],
        "grades": [],
        "attendance_records": [],
        "attendance_shifts": [],
        "activities": [],
        "activity_sessions": [],
        "staff": [],
        "wallet_limit_audit": [],
        "admin_audit_log": [],
        "gallery": [],
        "bumm_units": [],
        "bumm_cashiers": [],
        "cash_sessions": [],
        "financial_accounts": [],
        "financial_transactions": [],
        "financial_reconciliations": [],
    }


def _migrate_db(state):
    """Add newly introduced fields without replacing existing business records."""
    clean = dict(state)
    for key, value in _empty_application_state().items():
        clean.setdefault(key, value)
    clean["schema_version"] = EMPTY_STATE_VERSION
    return clean


def _migrate_mongo_state(state):
    """Upgrade application-state fields without deleting existing Atlas data."""
    return _migrate_db(state)


def load_db():
    mongo_store = _mongo_state_store()
    if mongo_store is not None:
        if has_request_context() and hasattr(g, "_fyyapik_mongo_state"):
            return g._fyyapik_mongo_state
        seed = _migrate_db(_read_json(SEED_FILE))
        state, revision = mongo_store.load_or_initialize(seed, _migrate_mongo_state)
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
            if original_version < EMPTY_STATE_VERSION:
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
    if user_id == BOOTSTRAP_ADMIN_ID and session.get("_bootstrap_admin") is True:
        return {
            "id": BOOTSTRAP_ADMIN_ID,
            "username": BOOTSTRAP_ADMIN_USERNAME,
            "display_name": "Administrator",
            "role": "admin",
            "student_id": None,
            "session_version": 0,
            "active": True,
        }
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


def current_bumm_client():
    client_id = session.get("bumm_client_id")
    if not client_id:
        return None
    state = load_db()
    client = next((item for item in state.get("bumm_clients", []) if item.get("id") == client_id), None)
    if not client or client.get("status") != "active":
        session.clear()
        return None
    return client


def bumm_client_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_bumm_client() is None:
            return redirect(url_for("bumm_login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def current_platform_user():
    user_id = session.get("platform_user_id")
    if not user_id:
        return None
    try:
        with Session(db.engine, expire_on_commit=False) as sql_session:
            user = sql_session.execute(select(User).where(
                User.id == user_id,
                User.status == "active",
                User.session_version == session.get("platform_session_version"),
            )).scalar_one_or_none()
            assignment = sql_session.execute(select(PlatformRoleAssignment.id).where(
                PlatformRoleAssignment.user_id == user_id,
                PlatformRoleAssignment.role_key == "platform_super_admin",
                PlatformRoleAssignment.status == "active",
            )).first()
    except SQLAlchemyError:
        session.clear()
        return None
    if user is None or assignment is None:
        session.clear()
        return None
    return {"id": user.id, "email": user.email, "display_name": user.full_name}


def platform_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_platform_user() is None:
            return redirect(url_for("platform_login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def _platform_database_ready():
    # Vercel's JSON/Mongo runtime is not the normalized tenant database. Refuse
    # to accept onboarding records there until PostgreSQL is configured.
    return not _is_vercel or bool(os.environ.get("DATABASE_URL", "").strip())


@app.template_filter("rupiah")
def rupiah(value):
    return f"Rp {int(value):,}".replace(",", ".")


@app.context_processor
def inject_user():
    return {"current_user": current_user(), "platform_user": current_platform_user(), "active": request.endpoint or "", "csrf_token": _csrf_token()}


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


def _append_admin_audit(state, actor, action, entity_type, entity_id, details=None):
    state.setdefault("admin_audit_log", []).append({
        "id": "AUD-" + uuid.uuid4().hex[:12].upper(),
        "actor": actor, "action": action, "entity_type": entity_type,
        "entity_id": str(entity_id), "details": details or {},
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })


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
        user = next((item for item in db["users"] if item["username"] == username and item["role"] == "nasabah" and item.get("active", True) is not False), None)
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
    public_state = load_db()
    public_gallery = [item for item in public_state.get("gallery", []) if item.get("status") == "active" and item.get("album") == "slider"]
    return render_template("entry_login.html", next_path=request.values.get("next", ""), school_config=public_state.get("school_config", {}), gallery_slides=public_gallery)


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
        bootstrap_login = (
            admin is None
            and username == BOOTSTRAP_ADMIN_USERNAME
            and hmac.compare_digest(password.encode("utf-8"), BOOTSTRAP_ADMIN_PASSWORD.encode("utf-8"))
        )
        if bootstrap_login or (admin and check_password_hash(admin["password_hash"], password)):
            session.clear()
            session.permanent = True
            session["user_id"] = BOOTSTRAP_ADMIN_ID if bootstrap_login else admin["id"]
            session["_session_version"] = 0 if bootstrap_login else admin.get("session_version", 0)
            if bootstrap_login:
                session["_bootstrap_admin"] = True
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
    state = load_db()
    store_label = "MongoDB Atlas" if app.config.get("MONGODB_URI") else ("JSON sementara Vercel (tidak persisten)" if _is_vercel else "penyimpanan JSON lokal")
    users_by_student = {item.get("student_id"): item for item in state.get("users", []) if item.get("role") == "nasabah"}
    search = request.args.get("q", "").strip().casefold()
    class_name = request.args.get("class", "").strip()
    status = request.args.get("status", "").strip()
    academic_year = request.args.get("academic_year", "").strip()
    students = [s for s in state.get("students", [])
                if (not search or search in str(s.get("name", "")).casefold() or search in str(s.get("id", "")).casefold())
                and (not class_name or s.get("class") == class_name)
                and (not status or s.get("status", "Aktif") == status)
                and (not academic_year or academic_year == state.get("school_config", {}).get("academic_year") or any(h.get("academic_year") == academic_year for h in s.get("class_history", [])))]
    classes = sorted({str(s.get("class", "")).strip() for s in state.get("students", []) if str(s.get("class", "")).strip()})
    years = sorted({y.get("label", "") for y in state.get("academic_years", []) if y.get("label")} | ({state.get("school_config", {}).get("academic_year")} if state.get("school_config", {}).get("academic_year") else set()), reverse=True)
    return render_template("admin_students.html", active="admin_students", students=students, store_label=store_label,
                           users_by_student=users_by_student, classes=classes, years=years, search=search,
                           selected_class=class_name, selected_status=status, selected_year=academic_year)


@app.route("/admin/siswa/export.csv")
@login_required("admin")
def admin_students_export():
    state = load_db()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["ID siswa", "Nama", "Kelas", "Status", "Saldo dompet"])
    search = request.args.get("q", "").strip().casefold()
    class_name = request.args.get("class", "").strip()
    status = request.args.get("status", "").strip()
    academic_year = request.args.get("academic_year", "").strip()
    def safe_cell(value):
        text = str(value or "")
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
    for student in state.get("students", []):
        if search and search not in str(student.get("name", "")).casefold() and search not in str(student.get("id", "")).casefold():
            continue
        if class_name and student.get("class") != class_name:
            continue
        if status and student.get("status", "Aktif") != status:
            continue
        if academic_year and academic_year != state.get("school_config", {}).get("academic_year") and not any(h.get("academic_year") == academic_year for h in student.get("class_history", [])):
            continue
        writer.writerow([safe_cell(student.get("id")), safe_cell(student.get("name")), safe_cell(student.get("class")), safe_cell(student.get("status", "Aktif")), int(student.get("balance", 0))])
    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=daftar-siswa.csv"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/admin/siswa/tambah")
@login_required("admin")
def admin_student_create_page():
    store_label = "MongoDB Atlas" if app.config.get("MONGODB_URI") else ("JSON sementara Vercel (tidak persisten)" if _is_vercel else "penyimpanan JSON lokal")
    return render_template(
        "admin_student_create.html",
        active="admin_student_create",
        store_label=store_label,
        can_create_students=bool(app.config.get("MONGODB_URI")) or not _is_vercel,
    )


@app.route("/admin/transaksi-dompet")
@login_required("admin")
def admin_wallet_transaction_page():
    state = load_db()
    students = sorted(state.get("students", []), key=lambda item: (item.get("name", "").lower(), item.get("id", "")))
    return render_template("admin_wallet_transactions.html", active="admin_wallet_transactions", students=students)


@app.route("/api/admin/students", methods=["POST"])
@login_required("admin")
def create_legacy_student():
    if _is_vercel and not app.config.get("MONGODB_URI"):
        return jsonify(error="Penyimpanan persisten belum dikonfigurasi; akun siswa tidak dibuat."), 503
    payload = request.get_json(silent=True) or request.form
    name = str(payload.get("name", "")).strip()
    student_class = str(payload.get("class", "")).strip()
    username = str(payload.get("username", "")).strip().lower()
    password = payload.get("password", "")
    requested_id = str(payload.get("student_id", "")).strip()
    email = str(payload.get("email", "")).strip()[:100]
    phone = str(payload.get("phone", "")).strip()[:30]
    if not name or len(name) > 100:
        return jsonify(error="Nama wajib diisi dan maksimal 100 karakter."), 400
    if not student_class or len(student_class) > 80:
        return jsonify(error="Kelas wajib diisi dan maksimal 80 karakter."), 400
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", username):
        return jsonify(error="Username 3–32 karakter: huruf kecil, angka, titik, garis bawah, atau tanda hubung."), 400
    if not isinstance(password, str) or len(password) < 12 or len(password) > 128:
        return jsonify(error="Kata sandi awal harus terdiri dari 12–128 karakter."), 400
    student_id = requested_id or "S" + uuid.uuid4().hex[:10].upper()
    if len(student_id) > 32 or not re.fullmatch(r"[A-Za-z0-9_-]+", student_id):
        return jsonify(error="ID siswa hanya boleh berisi huruf, angka, garis bawah, atau tanda hubung (maksimal 32 karakter)."), 400
    with _DB_LOCK:
        state = load_db()
        if any(str(item.get("id", "")).lower() == student_id.lower() for item in state.get("students", [])):
            return jsonify(error="ID siswa sudah digunakan."), 409
        if any(str(item.get("username", "")).lower() == username for item in state.get("users", [])):
            return jsonify(error="Username sudah digunakan."), 409
        student = {
            "id": student_id,
            "name": name,
            "class": student_class,
            "balance": 0,
            "daily_limit": 15000,
            "daily_spent": 0,
            "weekly_limit": 85000,
            "weekly_spent": 0,
            "status": "Aktif",
            "email": email,
            "phone": phone,
            "classes": [student_class],
            "display_class": student_class,
            "savings_balance": 0,
        }
        user = {
            "id": "usr-" + uuid.uuid4().hex[:12],
            "username": username,
            "display_name": name,
            "role": "nasabah",
            "student_id": student_id,
            "password_hash": generate_password_hash(password),
            "session_version": 0,
        }
        state.setdefault("students", []).append(student)
        state.setdefault("users", []).append(user)
        try:
            save_db(state)
        except OSError:
            return jsonify(error="Penyimpanan tidak tersedia; data siswa belum disimpan."), 503
    return jsonify(ok=True, student={key: value for key, value in student.items() if key not in {"password", "password_hash"}}, username=username), 201


@app.route("/admin/transaksi")
@login_required("admin")
def admin_transactions():
    db = load_db()
    transactions = sorted(db["transactions"], key=lambda item: item["created_at"], reverse=True)
    return render_template("admin_transactions.html", active="admin_transactions", transactions=[_transaction_view(db, item) for item in transactions])


@app.route("/admin/topup")
@login_required("admin")
def admin_topup_requests():
    db = load_db()
    students = {student["id"]: student for student in db["students"]}
    requests = []
    for item in sorted(db.get("topup_requests", []), key=lambda row: row["created_at"], reverse=True):
        student = students.get(item["student_id"], {})
        requests.append({**item, "student_name": student.get("name", "Siswa dihapus"), "student_class": student.get("class", "-")})
    return render_template("admin_topups.html", active="admin_topup_requests", topup_requests=requests)


@app.route("/admin/keuangan", methods=["GET"])
@login_required("admin")
def admin_finance():
    state = load_db()
    students = sorted(state.get("students", []), key=lambda row: (row.get("class", "").lower(), row.get("name", "").lower()))
    students_by_id = {row.get("id"): row for row in students}
    bills = []
    today = datetime.now().date().isoformat()
    for bill in sorted(state.get("bills", []), key=lambda row: (row.get("due_date", "9999-12-31"), row.get("created_at", "")), reverse=False):
        outstanding = max(0, int(bill.get("amount", 0)) - int(bill.get("paid_amount", 0)))
        bill_status = "paid" if outstanding == 0 else "overdue" if bill.get("due_date") and bill["due_date"] < today else "partial" if bill.get("paid_amount", 0) else "unpaid"
        student = students_by_id.get(bill.get("student_id"), {})
        bills.append({**bill, "outstanding": outstanding, "finance_status": bill_status,
                      "student_name": student.get("name", "Siswa tidak ditemukan"),
                      "student_class": student.get("class", "-"), "payment_nonce": uuid.uuid4().hex})
    payments = []
    for payment in sorted(state.get("payments", []), key=lambda row: row.get("created_at", ""), reverse=True):
        student = students_by_id.get(payment.get("student_id"), {})
        payments.append({**payment, "student_name": student.get("name", "Siswa tidak ditemukan"),
                         "student_class": student.get("class", "-")})
    classes = sorted({row.get("class", "").strip() for row in students if row.get("class", "").strip()})
    return render_template(
        "admin_finance.html", active="admin_finance", students=students, classes=classes,
        bills=bills, payments=payments, outstanding_total=sum(row["outstanding"] for row in bills),
        collected_total=sum(int(row.get("amount", 0)) for row in state.get("payments", [])),
        pending_topups=sum(1 for row in state.get("topup_requests", []) if row.get("status") == "Menunggu Verifikasi"),
        bill_nonce=uuid.uuid4().hex,
    )


@app.route("/admin/keuangan/tagihan", methods=["POST"])
@login_required("admin")
def admin_create_bills():
    target_class = request.form.get("target_class", "").strip()[:80]
    student_id = request.form.get("student_id", "").strip()
    category = request.form.get("category", "").strip()
    title = request.form.get("title", "").strip()[:140]
    period = request.form.get("period", "").strip()
    due_date = request.form.get("due_date", "").strip()
    idempotency_key = request.form.get("idempotency_key", "").strip()
    try:
        amount = int(request.form.get("amount", "0"))
        discount_amount = int(request.form.get("discount_amount", "0") or 0)
        fine_amount = int(request.form.get("fine_amount", "0") or 0)
    except (TypeError, ValueError):
        amount, discount_amount, fine_amount = 0, 0, 0
    discount_reason = request.form.get("discount_reason", "").strip()[:120]
    fine_reason = request.form.get("fine_reason", "").strip()[:120]
    payable_amount = amount - discount_amount + fine_amount
    installment_allowed = request.form.get("installment_allowed") == "on"
    if category not in {"bulanan", "non-bulanan"} or not title or not re.fullmatch(r"[a-f0-9]{32}", idempotency_key) or amount < 1000 or amount > 100_000_000 or discount_amount < 0 or fine_amount < 0 or discount_amount > amount or payable_amount < 1000 or payable_amount > 100_000_000:
        flash("Isi nominal tagihan, potongan dan denda dengan rentang yang valid; nilai akhir minimal Rp 1.000.", "error")
        return redirect(url_for("admin_finance"))
    if due_date:
        try:
            datetime.strptime(due_date, "%Y-%m-%d")
        except ValueError:
            flash("Tanggal jatuh tempo tidak valid.", "error")
            return redirect(url_for("admin_finance"))
    if category == "bulanan" and not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        flash("Tagihan SPP bulanan wajib memiliki periode YYYY-MM.", "error")
        return redirect(url_for("admin_finance"))
    if category == "non-bulanan" and period and not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        flash("Periode tagihan harus berformat YYYY-MM.", "error")
        return redirect(url_for("admin_finance"))

    with _DB_LOCK:
        state = load_db()
        if any(row.get("creation_idempotency_key") == idempotency_key for row in state.get("bills", [])):
            flash("Tagihan dalam permintaan ini sudah diterbitkan; tidak ada duplikat baru.", "success")
            return redirect(url_for("admin_finance"))
        if target_class:
            recipients = [row for row in state.get("students", []) if row.get("class", "").strip().lower() == target_class.lower()]
        else:
            target = _student(state, student_id)
            recipients = [target] if target else []
        if not recipients:
            flash("Pilih siswa aktif atau kelas yang memiliki siswa.", "error")
            return redirect(url_for("admin_finance"))
        duplicates = []
        created = 0
        for student in recipients:
            if category == "bulanan" and any(
                row.get("student_id") == student["id"] and row.get("category") == "bulanan" and row.get("period") == period
                for row in state.get("bills", [])
            ):
                duplicates.append(student.get("name", student["id"]))
                continue
            bill = {
                "id": "BILL-" + uuid.uuid4().hex[:12].upper(),
                "creation_idempotency_key": idempotency_key,
                "student_id": student["id"],
                "category": category,
                "title": title,
                "amount": payable_amount,
                "base_amount": amount,
                "discount_amount": discount_amount,
                "discount_reason": discount_reason,
                "fine_amount": fine_amount,
                "fine_reason": fine_reason,
                "paid_amount": 0,
                "school_year": period[:4] if period else str(datetime.now().year),
                "period": period,
                "due_date": due_date,
                "installment_allowed": installment_allowed,
                "status": "issued",
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "created_by": current_user()["id"],
            }
            state.setdefault("bills", []).append(bill)
            created += 1
        if not created:
            flash(f"Tagihan tidak dibuat: SPP periode {period} sudah pernah diterbitkan untuk siswa yang dipilih.", "error")
            return redirect(url_for("admin_finance"))
        _append_admin_audit(state, current_user()["display_name"], "fee.bills.issued", "fee_bill", idempotency_key, {"count": created, "category": category, "period": period, "base_amount": amount, "payable_amount": payable_amount})
        try:
            save_db(state)
        except OSError:
            return "Penyimpanan keuangan tidak tersedia; tagihan belum tersimpan.", 503
    message = f"{created} tagihan berhasil diterbitkan."
    if duplicates:
        message += f" {len(duplicates)} siswa dilewati karena SPP periode tersebut sudah ada."
    flash(message, "success")
    return redirect(url_for("admin_finance"))


@app.route("/admin/keuangan/tagihan/<bill_id>/pembayaran", methods=["POST"])
@login_required("admin")
def admin_record_fee_payment(bill_id):
    try:
        amount = int(request.form.get("amount", "0"))
    except (TypeError, ValueError):
        amount = 0
    method = request.form.get("method", "").strip()
    external_reference = request.form.get("external_reference", "").strip()[:120]
    idempotency_key = request.form.get("idempotency_key", "").strip()
    allowed_methods = {"tunai", "transfer_bank", "lainnya"}
    if method not in allowed_methods or amount < 1 or not re.fullmatch(r"[a-f0-9]{32}", idempotency_key):
        flash("Metode, nominal, atau kunci idempotensi pembayaran tidak valid.", "error")
        return redirect(url_for("admin_finance"))
    if method != "tunai" and not external_reference:
        flash("Referensi bukti transaksi wajib dicatat untuk pembayaran non-tunai.", "error")
        return redirect(url_for("admin_finance"))
    with _DB_LOCK:
        state = load_db()
        prior_payment = next((row for row in state.get("payments", []) if row.get("idempotency_key") == idempotency_key), None)
        if prior_payment:
            same_request = prior_payment.get("bill_id") == bill_id and int(prior_payment.get("amount", 0)) == amount and prior_payment.get("method") == method and prior_payment.get("external_reference", "") == external_reference
            if same_request:
                flash("Pembayaran dengan kunci ini sudah tercatat; tidak ada debit ganda.", "success")
                return redirect(url_for("admin_finance"))
            return "Kunci pembayaran sudah digunakan untuk transaksi berbeda.", 409
        bill = next((row for row in state.get("bills", []) if row.get("id") == bill_id), None)
        if bill is None:
            abort(404)
        outstanding = max(0, int(bill.get("amount", 0)) - int(bill.get("paid_amount", 0)))
        if amount > outstanding:
            flash("Pembayaran melebihi sisa tagihan.", "error")
            return redirect(url_for("admin_finance"))
        if external_reference and any(
            row.get("external_reference", "").strip().casefold() == external_reference.casefold()
            for row in state.get("payments", []) if row.get("external_reference")
        ):
            flash("Referensi bukti pembayaran tersebut sudah pernah digunakan.", "error")
            return redirect(url_for("admin_finance"))
        student = _student(state, bill.get("student_id"))
        if student is None:
            flash("Data siswa untuk tagihan ini tidak ditemukan.", "error")
            return redirect(url_for("admin_finance"))
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payment = {
            "id": "PAY-" + uuid.uuid4().hex[:12].upper(),
            "idempotency_key": idempotency_key,
            "external_reference": external_reference,
            "student_id": student["id"],
            "bill_id": bill["id"],
            "title": bill["title"],
            "amount": amount,
            "method": method,
            "received_by": current_user()["id"],
            "created_at": now,
            "status": "Berhasil",
        }
        bill["paid_amount"] = int(bill.get("paid_amount", 0)) + amount
        state.setdefault("payments", []).append(payment)
        _append_admin_audit(state, current_user()["display_name"], "fee.payment.recorded", "fee_payment", payment["id"], {"bill_id": bill["id"], "amount": amount, "method": method, "external_reference": external_reference})
        try:
            save_db(state)
        except OSError:
            return "Pembayaran belum dicatat karena penyimpanan keuangan tidak tersedia.", 503
    flash("Pembayaran berhasil dicatat.", "success")
    return redirect(url_for("admin_finance"))


@app.route("/admin/keuangan/kuitansi/<payment_id>")
@login_required("admin")
def admin_fee_receipt(payment_id):
    state = load_db()
    payment = next((row for row in state.get("payments", []) if row.get("id") == payment_id), None)
    if payment is None:
        abort(404)
    student = _student(state, payment.get("student_id"))
    bill = next((row for row in state.get("bills", []) if row.get("id") == payment.get("bill_id")), {})
    return render_template("admin_fee_receipt.html", payment=payment, student=student or {}, bill=bill)


@app.route("/admin/fitur")
@login_required("admin")
def admin_feature_suite():
    if request.args.get("module") == "bumm":
        return redirect(url_for("bumm_operations_page"))
    state = load_db()
    safe_students = [{**{key: row.get(key) for key in ("id", "name", "class", "status")}, "balance": int(row.get("balance", 0) or 0), "savings_balance": int(row.get("savings_balance", 0) or 0), "daily_limit": int(row.get("daily_limit", 0) or 0), "weekly_limit": int(row.get("weekly_limit", 0) or 0), "per_transaction_limit": int(row.get("per_transaction_limit", 0) or 0)} for row in state.get("students", [])]
    safe_users = [{key: row.get(key) for key in ("id", "username", "display_name", "role", "student_id", "active")} for row in state.get("users", [])]
    return render_template(
        "admin_suite.html", active="admin_feature_suite",
        module=request.args.get("module", "overview"),
        school_config=state.get("school_config", {}), students=safe_students,
        users=safe_users, staff=state.get("staff", []),
        academic_years=state.get("academic_years", []), classes=state.get("school_classes", []),
        subjects=state.get("subjects", []), schedules=state.get("schedules", []), lesson_records=sorted(state.get("lesson_records", []), key=lambda x: x.get("date", ""), reverse=True),
        library_books=state.get("library_books", []), library_loans=sorted(state.get("library_loans", []), key=lambda x: x.get("borrowed_at", ""), reverse=True), grades=state.get("grades", []), bills=state.get("bills", []),
        attendance_records=sorted(state.get("attendance_records", []), key=lambda x: x.get("created_at", ""), reverse=True),
        attendance_shifts=state.get("attendance_shifts", []), activities=state.get("activities", []),
        activity_sessions=state.get("activity_sessions", []),
        wallet_transactions=[_transaction_view(state, tx) for tx in sorted(state.get("transactions", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100]],
        wallet_limit_audit=sorted(state.get("wallet_limit_audit", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100],
        savings_transactions=sorted(state.get("savings_transactions", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100],
        gallery=state.get("gallery", []), bumm_units=state.get("bumm_units", []), bumm_cashiers=state.get("bumm_cashiers", []),
        cash_sessions=sorted(state.get("cash_sessions", []), key=lambda x: x.get("opened_at", ""), reverse=True)[:50],
        financial_accounts=state.get("financial_accounts", []),
        financial_transactions=sorted(state.get("financial_transactions", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100],
        financial_reconciliations=sorted(state.get("financial_reconciliations", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100],
        audit_log=sorted(state.get("admin_audit_log", []), key=lambda x: x.get("created_at", ""), reverse=True)[:100],
        cloudinary_configured=bool(os.environ.get("CLOUDINARY_URL", "").strip()),
        image_upload_available=bool(os.environ.get("CLOUDINARY_URL", "").strip()) or not _is_vercel,
    )


@app.route("/api/admin/fitur/<module>/<action>", methods=["POST"])
@login_required("admin")
def admin_feature_action(module, action):
    payload = request.get_json(silent=True) or {}
    try:
        with _DB_LOCK:
            state = load_db()
            result = apply_admin_operation(state, actor=current_user().get("display_name", "Admin"), module=module, action=action, payload=payload)
            save_db(state)
    except AdminFeatureError as exc:
        return jsonify(error=str(exc)), exc.status
    except OSError:
        return jsonify(error="Penyimpanan tidak tersedia; perubahan belum disimpan."), 503
    return jsonify(ok=True, **result), 200


@app.route("/admin/gallery/upload", methods=["POST"])
@login_required("admin")
def admin_gallery_upload():
    upload = request.files.get("image")
    if not upload or not upload.filename:
        return jsonify(error="Pilih gambar untuk diunggah"), 400
    content = upload.stream.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        return jsonify(error="Ukuran file maksimal 5 MB"), 413
    signatures = {
        "jpg": content.startswith(b"\xff\xd8\xff"),
        "png": content.startswith(b"\x89PNG\r\n\x1a\n"),
        "gif": content.startswith((b"GIF87a", b"GIF89a")),
        "webp": len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP",
    }
    extension = next((ext for ext, valid in signatures.items() if valid), None)
    if not extension:
        return jsonify(error="Format gambar harus JPEG, PNG, GIF, atau WebP yang valid"), 400
    asset_id = uuid.uuid4().hex
    if os.environ.get("CLOUDINARY_URL", "").strip():
        try:
            image_path = upload_cloudinary_image(content, extension, public_id=asset_id)
        except CloudinaryStorageError as exc:
            return jsonify(error=str(exc)), 503
        return jsonify(ok=True, image_path=image_path, storage="cloudinary"), 201
    if _is_vercel:
        return jsonify(error="Unggah gambar production memerlukan environment CLOUDINARY_URL."), 503
    filename = asset_id + "." + extension
    upload_dir = Path(app.instance_path) / "uploads" / "admin-gallery"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / filename
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(target)
    return jsonify(ok=True, image_path=url_for("public_gallery_image", filename=filename), storage="local-dev"), 201


@app.route("/gallery/image/<filename>")
def public_gallery_image(filename):
    if not re.fullmatch(r"[a-f0-9]{32}\.(?:jpg|png|gif|webp)", filename):
        abort(404)
    image_path = f"/gallery/image/{filename}"
    state = load_db()
    referenced = state.get("school_config", {}).get("logo_path") == image_path or any(
        row.get("status") == "active" and row.get("image_path") == image_path for row in state.get("gallery", [])
    )
    if not referenced:
        abort(404)
    response = send_from_directory(Path(app.instance_path) / "uploads" / "admin-gallery", filename, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.route("/admin/gallery/image/<filename>")
@login_required("admin")
def admin_gallery_image(filename):
    if not re.fullmatch(r"[a-f0-9]{32}\.(?:jpg|png|gif|webp)", filename):
        abort(404)
    response = send_from_directory(Path(app.instance_path) / "uploads" / "admin-gallery", filename, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, max-age=300"
    return response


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
        _append_admin_audit(db, actor, f"wallet.topup.{action}", "topup_request", request_id, {"student_id": student["id"], "amount": int(topup_request.get("amount", 0))})
        save_db(db)
    return redirect(url_for("admin_topup_requests"))


@app.route("/yayasan/ajukan", methods=["GET", "POST"])
def organization_apply():
    error = None
    submitted = request.args.get("submitted") == "1"
    if request.method == "POST":
        if not _platform_database_ready():
            error = "Pendaftaran belum dapat disimpan karena database PostgreSQL belum dikonfigurasi. Data tidak disimpan."
            return render_template("organization_apply.html", error=error, submitted=False, persistence_ready=False), 503
        organization_name = request.form.get("organization_name", "").strip()
        contact_name = request.form.get("contact_name", "").strip()
        contact_email = request.form.get("contact_email", "").strip().lower()
        contact_phone = request.form.get("contact_phone", "").strip()
        message = request.form.get("message", "").strip()
        if not organization_name or len(organization_name) > 180:
            error = "Nama yayasan wajib diisi (maksimal 180 karakter)."
        elif not contact_name or len(contact_name) > 180:
            error = "Nama narahubung wajib diisi (maksimal 180 karakter)."
        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact_email) or len(contact_email) > 254:
            error = "Alamat email narahubung tidak valid."
        elif len(contact_phone) > 40 or len(message) > 2000:
            error = "Nomor telepon atau keterangan terlalu panjang."
        if error:
            return render_template("organization_apply.html", error=error, submitted=False, persistence_ready=True), 400
        try:
            with Session(db.engine, expire_on_commit=False) as sql_session, sql_session.begin():
                application = OrganizationApplication(
                    organization_name=organization_name,
                    contact_name=contact_name,
                    contact_email=contact_email,
                    contact_phone=contact_phone,
                    message=message,
                    status="submitted",
                    training_status="not_started",
                    data_received=False,
                )
                sql_session.add(application)
                sql_session.flush()
                sql_session.add(OrganizationApplicationEvent(
                    application_id=application.id,
                    action="application_submitted",
                    to_status="submitted",
                    to_training_status="not_started",
                    to_data_received=False,
                    note="Pengajuan kerja sama diterima.",
                ))
        except SQLAlchemyError:
            error = "Pendaftaran belum bisa disimpan. Database belum siap atau sedang tidak tersedia; coba lagi nanti."
            return render_template("organization_apply.html", error=error, submitted=False, persistence_ready=True), 503
        return redirect(url_for("organization_apply", submitted=1))
    return render_template("organization_apply.html", error=error, submitted=submitted, persistence_ready=_platform_database_ready())


def _platform_unavailable_response():
    return render_template(
        "platform_login.html",
        error="Database PostgreSQL tenant belum dikonfigurasi atau migrasinya belum dijalankan.",
    ), 503


@app.route("/platform/login", methods=["GET", "POST"])
def platform_login():
    if not _platform_database_ready():
        return _platform_unavailable_response()
    if current_platform_user():
        return redirect(url_for("platform_applications"))
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        try:
            with Session(db.engine, expire_on_commit=False) as sql_session:
                user = sql_session.execute(select(User).where(User.email == email, User.status == "active")).scalar_one_or_none()
                assignment = None if user is None else sql_session.execute(select(PlatformRoleAssignment).where(
                    PlatformRoleAssignment.user_id == user.id,
                    PlatformRoleAssignment.role_key == "platform_super_admin",
                    PlatformRoleAssignment.status == "active",
                )).scalar_one_or_none()
                valid = user is not None and assignment is not None and check_password_hash(user.password_hash, password)
                if valid:
                    user_id, version = user.id, user.session_version
            if valid:
                session.clear()
                session.permanent = True
                session["platform_user_id"] = user_id
                session["platform_session_version"] = version
                return redirect(url_for("platform_applications"))
            error = "Email atau kata sandi Super Admin FyyApik tidak sesuai."
        except SQLAlchemyError:
            return _platform_unavailable_response()
    return render_template("platform_login.html", error=error)


@app.route("/platform/logout", methods=["POST"])
@platform_required
def platform_logout():
    user_id = session.get("platform_user_id")
    with Session(db.engine, expire_on_commit=False) as sql_session:
        user = sql_session.get(User, user_id)
        if user is not None:
            user.session_version += 1
            sql_session.commit()
    session.clear()
    return redirect(url_for("platform_login"))


@app.route("/platform/applications")
@platform_required
def platform_applications():
    if not _platform_database_ready():
        return _platform_unavailable_response()
    status_filter = request.args.get("status", "all")
    query = request.args.get("q", "").strip()
    try:
        with Session(db.engine, expire_on_commit=False) as sql_session:
            statement = select(OrganizationApplication).options(selectinload(OrganizationApplication.events)).order_by(OrganizationApplication.created_at.desc())
            if status_filter in {"submitted", "contacted", "training", "data_received", "approved", "rejected"}:
                statement = statement.where(OrganizationApplication.status == status_filter)
            if query:
                term = f"%{query}%"
                statement = statement.where(
                    OrganizationApplication.organization_name.ilike(term)
                    | OrganizationApplication.contact_name.ilike(term)
                    | OrganizationApplication.contact_email.ilike(term)
                )
            applications = sql_session.execute(statement.limit(300)).scalars().all()
            totals = dict(sql_session.execute(select(
                OrganizationApplication.status, func.count(OrganizationApplication.id),
            ).group_by(OrganizationApplication.status)).all())
    except SQLAlchemyError:
        return _platform_unavailable_response()
    return render_template(
        "platform_applications.html", applications=applications,
        totals=totals, status_filter=status_filter, search_query=query,
    )


@app.route("/platform/applications/<application_id>/update", methods=["POST"])
@platform_required
def platform_update_application(application_id):
    desired_status = request.form.get("status", "").strip()
    desired_training = request.form.get("training_status", "").strip()
    desired_data_received = request.form.get("data_received") == "true"
    note = request.form.get("review_notes", "").strip()[:2000]
    allowed_statuses = {"submitted", "contacted", "training", "data_received", "rejected"}
    allowed_training = {"not_started", "scheduled", "completed"}
    if desired_status not in allowed_statuses or desired_training not in allowed_training:
        abort(400)
    try:
        with Session(db.engine, expire_on_commit=False) as sql_session, sql_session.begin():
            application = sql_session.get(OrganizationApplication, application_id)
            if application is None:
                abort(404)
            transition_map = {
                "submitted": {"submitted", "contacted", "rejected"},
                "contacted": {"contacted", "training", "rejected"},
                "training": {"training", "data_received", "rejected"},
                "data_received": {"data_received", "rejected"},
                "rejected": {"rejected"},
                "approved": {"approved"},
            }
            if desired_status not in transition_map.get(application.status, set()):
                flash("Tahapan pengajuan tidak dapat dilompati atau dibuka kembali.", "error")
                return redirect(url_for("platform_applications"))
            if desired_status == "data_received" and (desired_training != "completed" or not desired_data_received):
                flash("Tandai pelatihan selesai dan data awal diterima sebelum tahap verifikasi data.", "error")
                return redirect(url_for("platform_applications"))
            previous = application.status
            previous_training = application.training_status
            previous_data_received = application.data_received
            application.status = desired_status
            application.training_status = desired_training
            application.data_received = desired_data_received
            application.review_notes = note
            application.reviewed_by_user_id = session["platform_user_id"]
            application.reviewed_at = datetime.now(timezone.utc)
            sql_session.add(OrganizationApplicationEvent(
                application_id=application.id,
                actor_user_id=session["platform_user_id"],
                action="application_review_updated",
                from_status=previous,
                to_status=desired_status,
                from_training_status=previous_training,
                to_training_status=desired_training,
                from_data_received=previous_data_received,
                to_data_received=desired_data_received,
                note=note,
            ))
    except SQLAlchemyError:
        flash("Perubahan belum tersimpan. Periksa koneksi database lalu coba lagi.", "error")
    else:
        flash("Status onboarding diperbarui dan dicatat pada riwayat audit.", "success")
    return redirect(url_for("platform_applications"))


@app.route("/platform/applications/<application_id>/activate", methods=["POST"])
@platform_required
def platform_activate_organization(application_id):
    owner_password = request.form.get("owner_password", "")
    actor_id = session["platform_user_id"]
    try:
        with Session(db.engine, expire_on_commit=False) as sql_session, sql_session.begin():
            application = sql_session.get(OrganizationApplication, application_id)
            if application is None:
                abort(404)
            if application.status != "data_received" or not application.data_received or application.training_status != "completed":
                flash("Aktivasi mensyaratkan pelatihan selesai dan data awal sudah diterima.", "error")
                return redirect(url_for("platform_applications"))
            existing_user = sql_session.execute(select(User.id).where(User.email == application.contact_email)).first()
            if existing_user:
                flash("Email narahubung sudah memiliki akun. Verifikasi identitas dan gunakan email khusus pemilik yayasan.", "error")
                return redirect(url_for("platform_applications"))
            if not 12 <= len(owner_password) <= 128:
                flash("Kata sandi awal pemilik yayasan harus 12–128 karakter.", "error")
                return redirect(url_for("platform_applications"))
            organization_name = application.organization_name.strip()
            slug_base = re.sub(r"[^a-z0-9]+", "-", organization_name.lower()).strip("-")[:65].strip("-") or "yayasan"
            slug = slug_base
            if sql_session.execute(select(Organization.id).where(Organization.slug == slug)).first():
                slug = f"{slug_base}-{application.id[:8].lower()}"
            organization = Organization(name=organization_name, slug=slug, status="active")
            sql_session.add(organization)
            sql_session.flush()
            user = User(
                email=application.contact_email,
                full_name=application.contact_name,
                password_hash=generate_password_hash(owner_password),
                status="active",
            )
            sql_session.add(user)
            sql_session.flush()
            sql_session.add(OrganizationMembership(
                organization_id=organization.id,
                user_id=user.id,
                role_key="foundation_owner",
                status="active",
            ))
            application.status = "approved"
            application.organization_id = organization.id
            application.reviewed_by_user_id = actor_id
            application.reviewed_at = datetime.now(timezone.utc)
            sql_session.add(OrganizationApplicationEvent(
                application_id=application.id,
                actor_user_id=actor_id,
                action="organization_activated",
                from_status="data_received",
                to_status="approved",
                from_training_status=application.training_status,
                to_training_status=application.training_status,
                from_data_received=True,
                to_data_received=True,
                note=f"Organisasi {organization.slug} dibuat dan akun foundation_owner diaktifkan.",
            ))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("platform_applications"))
    except IntegrityError:
        flash("Aktivasi bentrok dengan perubahan lain atau email sudah digunakan. Muat ulang dan tinjau kembali.", "error")
        return redirect(url_for("platform_applications"))
    except SQLAlchemyError:
        flash("Aktivasi gagal. Tidak ada organisasi yang diaktifkan; periksa database lalu coba lagi.", "error")
        return redirect(url_for("platform_applications"))
    flash("Yayasan dan akun pemilik berhasil diaktifkan. Sampaikan kredensial awal melalui jalur aman.", "success")
    return redirect(url_for("platform_applications"))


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
        "announcements": [item for item in db.get("announcements", []) if item.get("published")],
        "unpaid_bill_count": sum(1 for bill in bills if bill["paid_amount"] < bill["amount"]),
        "unpaid_bill_total": sum(max(0, bill["amount"] - bill["paid_amount"]) for bill in bills),
        "topup_requests": sorted((item for item in db.get("topup_requests", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True),
        "payments": sorted((item for item in db.get("payments", []) if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True),
    }
    context.update(extra)
    templates = {
        "topup": "student/topup.html",
        "bills": "student/bills.html",
        "wallet": "student/wallet.html",
        "payments": "student/payments.html",
        "installments": "student/installments.html",
        "savings": "student/savings.html",
        "infaq": "student/infaq.html",
        "education": "student/education.html",
        "profile": "student/profile.html",
        "notifications": "student/notifications.html",
    }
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
    state, student, *_ = _nasabah_context()
    grades = sorted((row for row in state.get("grades", []) if row.get("student_id") == student["id"] and row.get("status") == "published"), key=lambda row: (row.get("term", ""), row.get("subject", "")))
    return _render_nasabah_page("education", grades=grades)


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
        _append_admin_audit(db, current_user()["display_name"], "wallet.cash_transaction", "wallet_transaction", transaction["id"], {"student_id": student_id, "kind": transaction_type, "amount": amount})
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
    if _is_vercel and not app.config.get("RELATIONAL_API_ENABLED", False):
        return None, None, _relational_api_error("MongoDB repository for this relational feature is not enabled", 404)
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
@bumm_client_required
def bumm_client():
    client = current_bumm_client()
    state = load_db()
    transactions = sorted(
        (item for item in state.get("bumm_transactions", []) if item.get("client_id") == client["id"]),
        key=lambda item: item.get("created_at", ""),
        reverse=True,
    )
    balance = sum(int(item.get("amount_rupiah", 0)) for item in transactions)
    return render_template("bumm_client.html", client=client, transactions=transactions, balance=balance)


@app.route("/bumm/login", methods=["GET", "POST"])
def bumm_login():
    if current_bumm_client():
        return redirect(url_for("bumm_client"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        state = load_db()
        client = next((item for item in state.get("bumm_clients", []) if item.get("username", "").lower() == username), None)
        if client and client.get("status") == "active" and check_password_hash(client.get("password_hash", ""), password):
            session.clear()
            session.permanent = True
            session["bumm_client_id"] = client["id"]
            client["login_count"] = int(client.get("login_count", 0)) + 1
            client["last_login_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            save_db(state)
            return redirect(url_for("bumm_client"))
        error = "Username atau kata sandi BUMM Client tidak sesuai."
    return render_template("bumm_login.html", error=error)


@app.route("/bumm/logout", methods=["POST"])
@bumm_client_required
def bumm_logout():
    session.clear()
    return redirect(url_for("bumm_login"))


@app.route("/bumm/sales", methods=["POST"])
@bumm_client_required
def bumm_record_sale():
    description = request.form.get("description", "").strip()
    raw_amount = request.form.get("amount_rupiah", "").strip()
    try:
        amount = int(raw_amount)
    except (TypeError, ValueError):
        amount = 0
    if amount < 1 or amount > 10_000_000_000 or not description or len(description) > 180:
        flash("Isi keterangan dan jumlah penjualan yang valid.", "error")
        return redirect(url_for("bumm_client"))
    client = current_bumm_client()
    state = load_db()
    state.setdefault("bumm_transactions", []).append({
        "id": "BUMM-" + uuid.uuid4().hex[:12].upper(),
        "client_id": client["id"],
        "type": "sale",
        "amount_rupiah": amount,
        "description": description,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actor": client["id"],
    })
    save_db(state)
    flash("Penjualan berhasil dicatat.", "success")
    return redirect(url_for("bumm_client"))


@app.route("/bumm/admin", methods=["GET"])
@login_required(role="admin")
def bumm_admin_page():
    state = load_db()
    clients = sorted(state.get("bumm_clients", []), key=lambda item: item.get("created_at", ""), reverse=True)
    transactions = sorted(state.get("bumm_transactions", []), key=lambda item: item.get("created_at", ""), reverse=True)
    totals = {}
    for transaction in transactions:
        client_id = transaction.get("client_id")
        totals[client_id] = totals.get(client_id, 0) + int(transaction.get("amount_rupiah", 0))
    return render_template("bumm_admin.html", clients=clients, transactions=transactions[:100], balances=totals)


@app.route("/bumm/admin/clients", methods=["POST"])
@login_required(role="admin")
def bumm_admin_create_client():
    username = request.form.get("username", "").strip().lower()
    display_name = request.form.get("display_name", "").strip()
    password = request.form.get("password", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,39}", username):
        flash("Username 3–40 karakter: huruf kecil, angka, titik, garis bawah, atau tanda hubung.", "error")
        return redirect(url_for("bumm_admin_page"))
    if not display_name or len(display_name) > 120 or len(password) < 12 or len(password) > 128:
        flash("Nama wajib diisi dan kata sandi awal harus 12–128 karakter.", "error")
        return redirect(url_for("bumm_admin_page"))
    state = load_db()
    if any(item.get("username", "").lower() == username for item in state.get("bumm_clients", [])):
        flash("Username BUMM Client sudah digunakan.", "error")
        return redirect(url_for("bumm_admin_page"))
    state.setdefault("bumm_clients", []).append({
        "id": "BCL-" + uuid.uuid4().hex[:12].upper(),
        "username": username,
        "display_name": display_name,
        "password_hash": generate_password_hash(password),
        "status": "active",
        "login_count": 0,
        "last_login_at": None,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "created_by": current_user()["id"],
    })
    save_db(state)
    flash(f"Akun BUMM Client {username} berhasil dibuat.", "success")
    return redirect(url_for("bumm_admin_page"))


@app.route("/bumm/admin/clients/<client_id>/withdraw", methods=["POST"])
@login_required(role="admin")
def bumm_admin_withdraw(client_id):
    state = load_db()
    client = next((item for item in state.get("bumm_clients", []) if item.get("id") == client_id), None)
    if client is None:
        abort(404)
    balance = sum(int(item.get("amount_rupiah", 0)) for item in state.get("bumm_transactions", []) if item.get("client_id") == client_id)
    if balance <= 0:
        flash("Tidak ada saldo penjualan yang dapat dicairkan.", "error")
        return redirect(url_for("bumm_admin_page"))
    state.setdefault("bumm_transactions", []).append({
        "id": "BUMM-" + uuid.uuid4().hex[:12].upper(),
        "client_id": client_id,
        "type": "withdrawal",
        "amount_rupiah": -balance,
        "description": "Pencairan saldo penjualan",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actor": current_user()["id"],
    })
    save_db(state)
    flash(f"Saldo {client['display_name']} sebesar Rp {balance:,} dicatat telah dicairkan.".replace(",", "."), "success")
    return redirect(url_for("bumm_admin_page"))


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
        gross_totals = dict(sql_session.execute(select(SalesTransaction.business_unit_id, func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id.in_(unit_ids or ["__none__"]),
            SalesTransaction.status == "posted",
        ).group_by(SalesTransaction.business_unit_id)).all())
        refund_totals = dict(sql_session.execute(select(SaleRefund.business_unit_id, func.coalesce(func.sum(SaleRefund.amount_minor), 0)).where(
            SaleRefund.school_id == school_id,
            SaleRefund.business_unit_id.in_(unit_ids or ["__none__"]),
        ).group_by(SaleRefund.business_unit_id)).all())
        recent_refunds = sql_session.execute(select(SaleRefund).where(
            SaleRefund.school_id == school_id,
            SaleRefund.sales_transaction_id.in_([row.id for row in rows] or ["__none__"]),
        )).scalars().all()
        refund_by_sale = {item.sales_transaction_id: item for item in recent_refunds}
        daily_units = dict(sql_session.execute(select(SalesTransaction.business_unit_id, func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id.in_(unit_ids or ["__none__"]),
            SalesTransaction.status == "posted",
            SalesTransaction.created_at >= start_local.astimezone(timezone.utc),
            SalesTransaction.created_at < end_local.astimezone(timezone.utc),
        ).group_by(SalesTransaction.business_unit_id)).all())
        daily_refunds = dict(sql_session.execute(select(SaleRefund.business_unit_id, func.coalesce(func.sum(SaleRefund.amount_minor), 0)).where(
            SaleRefund.school_id == school_id,
            SaleRefund.business_unit_id.in_(unit_ids or ["__none__"]),
            SaleRefund.created_at >= start_local.astimezone(timezone.utc),
            SaleRefund.created_at < end_local.astimezone(timezone.utc),
        ).group_by(SaleRefund.business_unit_id)).all())
    totals = {unit_id: max(0, int(gross_totals.get(unit_id, 0)) - int(refund_totals.get(unit_id, 0))) for unit_id in unit_ids}
    net_daily = {unit_id: max(0, int(daily_units.get(unit_id, 0)) - int(daily_refunds.get(unit_id, 0))) for unit_id in unit_ids}
    can_refund = has_permission(user.id, school_id, "pos.refund.process")
    return jsonify(
        school={"id": school_id, "organization_id": organization_id},
        can_manage=has_permission(user.id, school_id, "business_units.manage"),
        can_manage_users=has_permission(user.id, school_id, "business_units.users.manage"),
        can_review_settlements=has_permission(user.id, school_id, "business_units.settlement.approve"),
        can_pay_settlements=has_permission(user.id, school_id, "business_units.settlement.pay"),
        can_manage_limits=has_permission(user.id, school_id, "wallet.limits.manage"),
        can_read_students=has_permission(user.id, school_id, "students.read"),
        can_manage_students=has_permission(user.id, school_id, "students.manage"),
        can_refund=can_refund,
        can_view_foundation_analytics=has_permission(user.id, school_id, "organization.finance.read"),
        units=[{
            "id": unit.id, "name": unit.name, "slug": unit.slug, "category": unit.category,
            "pos_mode": unit.pos_mode, "status": unit.status,
            "today_sales_minor": int(net_daily.get(unit.id, 0)),
            "sales_minor": int(totals.get(unit.id, 0)),
            "product_count": sum(1 for p in products if p.business_unit_id == unit.id),
            "member_count": sum(1 for m in member_rows if m.business_unit_id == unit.id),
            "current_role": next((m.role for m in member_rows if m.business_unit_id == unit.id and m.user_id == user.id), None),
            "members": [{"id": m.id, "email": member_users[m.user_id].email, "name": member_users[m.user_id].full_name, "role": m.role} for m in member_rows if m.business_unit_id == unit.id and m.user_id in member_users],
        } for unit in units],
        recent_sales=[{
            "id": tx.id, "reference": tx.reference, "business_unit_id": tx.business_unit_id,
            "amount_minor": tx.amount_minor, "status": "refunded" if tx.id in refund_by_sale else tx.status,
            "refund_reference": refund_by_sale[tx.id].reference if tx.id in refund_by_sale else None,
            "created_at": tx.created_at.isoformat() if tx.created_at else None,
        } for tx in rows[:30]],
    )


@app.route("/bumm/operations")
@login_required("admin")
def bumm_operations_page():
    # BUMM is an admin-console feature; do not send administrators through a
    # second, unrelated email/password prompt on the operations screen.
    return render_template(
        "bumm_relational.html",
        admin_user=current_user(),
        relational_api_enabled=bool(app.config.get("RELATIONAL_API_ENABLED", False)),
    )


@app.route("/bumm/receipt/<sale_id>")
def bumm_receipt(sale_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    with Session(db.engine, expire_on_commit=False) as sql_session:
        result = sql_session.execute(select(SalesTransaction, BusinessUnit, Student).join(
            BusinessUnit,
            (BusinessUnit.school_id == SalesTransaction.school_id) & (BusinessUnit.id == SalesTransaction.business_unit_id),
        ).join(
            Wallet,
            (Wallet.school_id == SalesTransaction.school_id) & (Wallet.id == SalesTransaction.wallet_id),
        ).join(
            Student,
            (Student.school_id == Wallet.school_id) & (Student.id == Wallet.student_id),
        ).where(SalesTransaction.school_id == school_id, SalesTransaction.id == sale_id)).first()
        if result is None:
            return _relational_api_error("Transaksi penjualan tidak ditemukan", 404)
        sale, unit, student = result
        lines = sql_session.execute(select(SalesItem, Product).join(
            Product,
            (Product.school_id == SalesItem.school_id) & (Product.business_unit_id == SalesItem.business_unit_id) & (Product.id == SalesItem.product_id),
        ).where(SalesItem.school_id == school_id, SalesItem.sales_transaction_id == sale_id)).all()
        refund = sql_session.execute(select(SaleRefund).where(SaleRefund.school_id == school_id, SaleRefund.sales_transaction_id == sale_id)).scalar_one_or_none()
        school = sql_session.get(School, school_id)
    _allowed_unit, role = _bumm_unit_access(user.id, school_id, unit.id)
    if role not in {"admin", "manager", "cashier", "foundation"}:
        return _relational_api_error("Permission denied", 403)
    return render_template("bumm_receipt.html", sale=sale, unit=unit, student=student,
                           school=school, lines=lines, refund=refund)


@app.route("/api/v1/bumm/foundation/overview", methods=["GET"])
def bumm_foundation_overview_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "organization.finance.read"):
        return _relational_api_error("Permission denied", 403)
    with Session(db.engine, expire_on_commit=False) as sql_session:
        school = sql_session.execute(select(School).where(School.id == school_id, School.status == "active")).scalar_one_or_none()
        if school is None or not school.organization_id:
            return _relational_api_error("Sekolah tidak terhubung ke yayasan", 404)
        organization = sql_session.execute(select(Organization).where(Organization.id == school.organization_id, Organization.status == "active")).scalar_one_or_none()
        membership = sql_session.execute(select(OrganizationMembership.id).where(
            OrganizationMembership.organization_id == school.organization_id,
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.status == "active",
        )).scalar_one_or_none()
        if organization is None or membership is None:
            return _relational_api_error("Akses yayasan tidak ditemukan", 403)
        schools = sql_session.execute(select(School.id, School.name).where(
            School.organization_id == organization.id, School.status == "active",
        ).order_by(School.name)).all()
        school_ids = [row.id for row in schools]
        gross = dict(sql_session.execute(select(SalesTransaction.school_id, func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id.in_(school_ids or ["__none__"]), SalesTransaction.status == "posted",
        ).group_by(SalesTransaction.school_id)).all())
        refunds = dict(sql_session.execute(select(SaleRefund.school_id, func.coalesce(func.sum(SaleRefund.amount_minor), 0)).where(
            SaleRefund.school_id.in_(school_ids or ["__none__"]),
        ).group_by(SaleRefund.school_id)).all())
        units = dict(sql_session.execute(select(BusinessUnit.school_id, func.count(BusinessUnit.id)).where(
            BusinessUnit.school_id.in_(school_ids or ["__none__"]), BusinessUnit.status == "active",
        ).group_by(BusinessUnit.school_id)).all())
        paid = dict(sql_session.execute(select(SettlementRequest.school_id, func.coalesce(func.sum(SettlementRequest.amount_minor), 0)).where(
            SettlementRequest.school_id.in_(school_ids or ["__none__"]), SettlementRequest.status == "paid",
        ).group_by(SettlementRequest.school_id)).all())
    return jsonify(organization={"id": organization.id, "name": organization.name}, schools=[{
        "id": row.id, "name": row.name, "active_units": int(units.get(row.id, 0)),
        "net_sales_minor": max(0, int(gross.get(row.id, 0)) - int(refunds.get(row.id, 0))),
        "refunds_minor": int(refunds.get(row.id, 0)),
        "settlements_paid_minor": int(paid.get(row.id, 0)),
    } for row in schools])


@app.route("/api/v1/admin/students", methods=["GET", "POST"])
def relational_admin_students_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if request.method == "GET":
        if not has_permission(user.id, school_id, "students.read"):
            return _relational_api_error("Permission denied", 403)
        with Session(db.engine, expire_on_commit=False) as sql_session:
            rows = sql_session.execute(select(Student).where(Student.school_id == school_id).order_by(Student.created_at.desc()).limit(100)).scalars().all()
        return jsonify(students=[{"id": row.id, "student_number": row.student_number, "full_name": row.full_name,
                                  "class_name": row.class_name, "status": row.status} for row in rows])
    payload = request.get_json(silent=True) or {}
    try:
        student, account = create_relational_student(
            school_id=school_id, actor_user_id=user.id,
            student_number=payload.get("student_number", ""),
            full_name=payload.get("full_name", ""), class_name=payload.get("class_name", ""),
            email=payload.get("email", ""), password=payload.get("password", ""),
            daily_limit_minor=payload.get("daily_limit_minor", 15000),
            weekly_limit_minor=payload.get("weekly_limit_minor", 85000),
            per_transaction_limit_minor=payload.get("per_transaction_limit_minor", 15000),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid) as exc:
        return _bumm_error_response(exc)
    except IntegrityError:
        return _relational_api_error("Nomor siswa atau email sudah digunakan; tidak ada data yang berubah", 409)
    return jsonify(ok=True, student={"id": student.id, "student_number": student.student_number,
                                     "full_name": student.full_name, "class_name": student.class_name,
                                     "status": student.status, "wallet_balance_minor": 0},
                   login_email=account.email), 201


def _rfid_uid_hmac_key():
    key = app.config.get("RFID_UID_HMAC_KEY") or os.environ.get("RFID_UID_HMAC_KEY", "")
    return key if isinstance(key, str) and len(key) >= 32 else ""


@app.route("/api/v1/admin/rfid-cards", methods=["GET", "POST"])
def relational_admin_rfid_cards_api():
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "students.manage"):
        return _relational_api_error("Permission denied", 403)
    if request.method == "POST":
        key = _rfid_uid_hmac_key()
        if not key:
            return _relational_api_error("RFID UID HMAC key is not configured; card enrollment is disabled", 503)
        payload = request.get_json(silent=True) or {}
        try:
            card = create_card(
                school_id=school_id, student_id=payload.get("student_id"),
                uid=payload.get("uid"), pin=payload.get("pin"),
                actor_user_id=user.id, secret=key, label=payload.get("label", ""),
            )
        except RFIDNotFound as exc:
            return _relational_api_error(str(exc), 404)
        except RFIDConflict as exc:
            return _relational_api_error(str(exc), 409)
        except RFIDInvalid as exc:
            return _relational_api_error(str(exc), 400)
        except RFIDError as exc:
            return _relational_api_error(str(exc), 500)
        return jsonify(ok=True, card={"id": card.id, "student_id": card.student_id,
                                      "label": card.label, "status": card.status,
                                      "created_at": card.created_at.isoformat() if card.created_at else None}), 201
    with Session(db.engine, expire_on_commit=False) as sql_session:
        rows = sql_session.execute(select(RFIDCard, Student).join(
            Student, (Student.school_id == RFIDCard.school_id) & (Student.id == RFIDCard.student_id),
        ).where(RFIDCard.school_id == school_id).order_by(RFIDCard.created_at.desc()).limit(200)).all()
    return jsonify(cards=[{"id": card.id, "student_id": student.id,
                           "student_number": student.student_number, "student_name": student.full_name,
                           "label": card.label, "status": card.status,
                           "last_used_at": card.last_used_at.isoformat() if card.last_used_at else None,
                           "created_at": card.created_at.isoformat() if card.created_at else None}
                          for card, student in rows])


@app.route("/api/v1/admin/rfid-cards/<card_id>/status", methods=["POST"])
def relational_admin_rfid_card_status_api(card_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    if not has_permission(user.id, school_id, "students.manage"):
        return _relational_api_error("Permission denied", 403)
    payload = request.get_json(silent=True) or {}
    try:
        status = update_card_status(
            school_id=school_id, card_id=card_id, actor_user_id=user.id,
            action=payload.get("action"), note=payload.get("note", ""),
        )
    except RFIDNotFound as exc:
        return _relational_api_error(str(exc), 404)
    except RFIDConflict as exc:
        return _relational_api_error(str(exc), 409)
    except RFIDInvalid as exc:
        return _relational_api_error(str(exc), 400)
    return jsonify(ok=True, status=status)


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


@app.route("/api/v1/bumm/sales/<sale_id>/refund", methods=["POST"])
def bumm_refund_sale_api(sale_id):
    user, school_id, error = _relational_identity()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    with Session(db.engine, expire_on_commit=False) as sql_session:
        sale = sql_session.execute(select(SalesTransaction).where(
            SalesTransaction.school_id == school_id, SalesTransaction.id == sale_id,
        )).scalar_one_or_none()
    if sale is None:
        return _relational_api_error("Transaksi penjualan tidak ditemukan", 404)
    try:
        refund = refund_sale(
            school_id=school_id, business_unit_id=sale.business_unit_id, sale_id=sale.id,
            actor_user_id=user.id, idempotency_key=request.headers.get("Idempotency-Key", ""),
            reason=payload.get("reason", ""),
        )
    except (BUMMForbidden, BUMMNotFound, BUMMConflict, BUMMInvalid, BUMMLedgerError) as exc:
        return _bumm_error_response(exc)
    return jsonify(id=refund.id, reference=refund.reference, amount_minor=refund.amount_minor, status="refunded"), 201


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
    supplied_uid = payload.get("rfid_uid")
    supplied_pin = payload.get("rfid_pin")
    rfid_card_id = None
    if supplied_uid is not None or supplied_pin is not None:
        key = _rfid_uid_hmac_key()
        if not key:
            return _relational_api_error("RFID UID HMAC key is not configured; RFID payments are disabled", 503)
        if supplied_uid is None or supplied_pin is None:
            return _relational_api_error("RFID card UID and PIN are both required", 400)
        try:
            rfid_card_id, student_id = authenticate_card(
                school_id=school_id, uid=supplied_uid, pin=supplied_pin,
                actor_user_id=user.id, secret=key,
            )
        except RFIDLocked as exc:
            return _relational_api_error(str(exc), 429)
        except RFIDInvalid as exc:
            return _relational_api_error(str(exc), 401)
        except RFIDError as exc:
            return _relational_api_error(str(exc), 500)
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
            device_reference="simulator-rfid" if rfid_card_id else "simulator",
            rfid_card_id=rfid_card_id,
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
        "weekly_remaining_minor": item.weekly_remaining_minor,
        "cashier_user_id": item.cashier_user_id,
        "device_reference": item.device_reference,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item in rows])



@app.route("/develop/db-schema", methods=["GET", "POST"])
def develop_db_schema():
    """Preview/create initial Mongo collections and indexes for the current domain schema."""
    from mongo_schema import ensure_schema, plan_collections

    database_name = app.config.get("MONGODB_DATABASE", "fyyapik")
    store = _mongo_state_store()
    if store is None:
        return render_template("develop_db_schema.html", connected=False, error="MONGODB_URI belum dikonfigurasi di environment deployment.",
                               database_name=database_name, plans=[], existing=[], result=None, csrf_token=_csrf_token()), 503
    try:
        store.ping()
        database = store.client[database_name]
        existing = sorted(database.list_collection_names())
    except Exception:
        return render_template("develop_db_schema.html", connected=False, error="Koneksi Atlas gagal. Periksa konfigurasi Vercel/Atlas.",
                               database_name=database_name, plans=[], existing=[], result=None, csrf_token=_csrf_token()), 503

    plans = plan_collections(db.metadata)
    result = None
    if request.method == "POST":
        try:
            result = ensure_schema(database, db.metadata)
        except Exception:
            return render_template("develop_db_schema.html", connected=True, error="Pembuatan skema gagal. Koleksi/data yang sudah ada tidak dihapus.",
                                   database_name=database_name, plans=plans, existing=existing,
                                   result=None, csrf_token=_csrf_token()), 503
        existing = sorted(database.list_collection_names())
    return render_template("develop_db_schema.html", connected=True, error=None, database_name=database_name,
                           plans=plans, existing=existing, result=result, csrf_token=_csrf_token())



@app.cli.command("mongo-snapshot")
@click.option("--write", "write_snapshot", is_flag=True, help="Write a new, verified snapshot to the configured MongoDB database.")
@click.option("--database", "target_database", default=None, help="MongoDB destination database (defaults to MONGODB_MIGRATION_DATABASE).")
@click.option("--legacy-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None, help="Explicit JSON source file to include; the repository demo seed is never copied implicitly.")
def mongo_snapshot_command(write_snapshot, target_database, legacy_file):
    """Preview or stage-copy all SQL tables and legacy state to MongoDB.

    The command is non-destructive and does not switch application runtime to Mongo.
    """
    from mongo_migration import preview_sql_snapshot, snapshot_to_mongodb
    if target_database is None:
        target_database = os.environ.get("MONGODB_MIGRATION_DATABASE", "fyyapik_migration_snapshot").strip()
    plan = preview_sql_snapshot(db.engine)
    if not write_snapshot:
        click.echo(json.dumps({"mode": "preview_only", "sql_dialect": db.engine.dialect.name, "tables": plan}, ensure_ascii=False, indent=2))
        click.echo("No records were written. Add --write after setting MONGODB_URI to create a verified snapshot.")
        return
    uri = app.config.get("MONGODB_URI", "").strip()
    if not uri:
        raise click.ClickException("MONGODB_URI is not configured. Add it as a Sensitive environment variable; do not paste it into this command or chat.")
    if not target_database:
        raise click.ClickException("MongoDB destination database is empty.")
    try:
        if legacy_file is not None:
            legacy_state = _read_json(legacy_file)
        elif uri:
            from pymongo import MongoClient
            from mongo_store import STATE_DOCUMENT_ID
            source_client = MongoClient(uri, appname="FyyApik-Migration-Source", serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
            try:
                source_client.admin.command("ping")
                existing = source_client[app.config["MONGODB_DATABASE"]]["application_state"].find_one({"_id": STATE_DOCUMENT_ID})
            finally:
                source_client.close()
            if existing is not None:
                legacy_state = existing.get("data")
            elif DATA_FILE.exists() and DATA_FILE != SEED_FILE:
                legacy_state = _read_json(DATA_FILE)
            else:
                raise click.ClickException("No non-demo JSON state was found. Pass --legacy-file with an explicit source; the repository demo seed is not copied implicitly.")
        elif DATA_FILE.exists() and DATA_FILE != SEED_FILE:
            legacy_state = _read_json(DATA_FILE)
        else:
            raise click.ClickException("No non-demo JSON source selected. Use --legacy-file to specify a reviewed JSON export.")
        result = snapshot_to_mongodb(
            engine=db.engine, mongo_uri=uri,
            source_database=db.engine.dialect.name,
            target_database=target_database,
            legacy_state=legacy_state,
        )
    except click.ClickException:
        raise
    except Exception:
        raise click.ClickException("Snapshot export failed or could not be verified. Source data was not modified; check Atlas access and retry after reviewing the run manifest.") from None
    click.echo(json.dumps({
        "state": result["state"], "run_id": result["run_id"],
        "sql_tables": len(result["tables"]),
        "sql_rows": sum(table["rows"] for table in result["tables"]),
        "legacy_state_verified": result["legacy_state_verified"],
        "destination_database": target_database,
    }, ensure_ascii=False, indent=2))
    click.echo("This is a verified snapshot only. Application traffic still uses the configured SQL/legacy store until a separate cutover is designed and validated.")


@app.cli.command("create-platform-admin")
def create_platform_admin_command():
    """Create a separate FyyApik platform super administrator interactively."""
    email = click.prompt("Super Admin email").strip().lower()
    full_name = click.prompt("Nama lengkap").strip()
    password = click.prompt("Kata sandi (min. 12 karakter)", hide_input=True, confirmation_prompt=True)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        raise click.ClickException("Alamat email tidak valid.")
    if not full_name or len(full_name) > 180:
        raise click.ClickException("Nama wajib diisi (maksimal 180 karakter).")
    if not 12 <= len(password) <= 128:
        raise click.ClickException("Kata sandi harus 12–128 karakter.")
    try:
        initialize_rbac_catalog()
        with Session(db.engine, expire_on_commit=False) as sql_session, sql_session.begin():
            exists = sql_session.execute(select(User.id).where(User.email == email)).first()
            if exists:
                raise click.ClickException("Email sudah terdaftar. Gunakan akun khusus platform atau tinjau identitas yang ada.")
            user = User(email=email, full_name=full_name, password_hash=generate_password_hash(password), status="active")
            sql_session.add(user)
            sql_session.flush()
            sql_session.add(PlatformRoleAssignment(user_id=user.id, role_key="platform_super_admin", status="active"))
    except click.ClickException:
        raise
    except SQLAlchemyError:
        raise click.ClickException("Akun tidak dibuat. Pastikan migrasi database sudah dijalankan dan email belum terdaftar.") from None
    click.echo(f"Platform Super Admin {email} berhasil dibuat.")


@app.cli.command("seed-rbac")
def seed_rbac_command():
    """Idempotently populate baseline role and permission definitions."""
    from rbac import initialize_rbac_catalog

    initialize_rbac_catalog()
    print("FyyApik baseline role and permission catalog is ready.")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
