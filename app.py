from datetime import datetime
from functools import wraps
import json
import os
from pathlib import Path
import threading
import uuid

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

app = Flask(__name__, static_folder="public/static", static_url_path="/static")
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-this-secret")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("VERCEL"))
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

SEED_FILE = Path(__file__).parent / "data" / "db.json"
# Vercel functions are ephemeral/read-only; /tmp permits a demo write during a warm instance.
# For a persistent live database, replace this JSON prototype with Postgres/Supabase.
DATA_FILE = Path(os.environ.get("FYYAPIK_DATA_FILE", "/tmp/fyyapik-db.json" if os.environ.get("VERCEL") else str(SEED_FILE)))
_DB_LOCK = threading.RLock()


def _read_json(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_db():
    with _DB_LOCK:
        if not DATA_FILE.exists():
            DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
            seed = _read_json(SEED_FILE)
            if DATA_FILE != SEED_FILE:
                DATA_FILE.write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return seed
        try:
            return _read_json(DATA_FILE)
        except (OSError, json.JSONDecodeError):
            return _read_json(SEED_FILE)


def save_db(db):
    with _DB_LOCK:
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = DATA_FILE.with_suffix(DATA_FILE.suffix + ".tmp")
        temporary.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(DATA_FILE)


def current_user():
    user_id = session.get("user_id")
    return next((user for user in load_db()["users"] if user["id"] == user_id), None)


def login_required(role=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                target_role = role or request.args.get("role", "admin")
                if target_role == "admin":
                    return redirect(url_for("admin_dashboard", next=request.path))
                if target_role in ("siswa", "guru"):
                    return redirect(url_for("portal_home", role=target_role, next=request.path))
                return redirect(url_for("login", role=target_role, next=request.path))
            if role and user["role"] != role:
                flash("Akun ini tidak memiliki akses ke halaman tersebut.", "error")
                return redirect(url_for("portal_home"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.template_filter("rupiah")
def rupiah(value):
    return f"Rp {int(value):,}".replace(",", ".")


@app.context_processor
def inject_user():
    return {"current_user": current_user(), "active": request.endpoint or ""}


def _student(db, student_id):
    return next((student for student in db["students"] if student["id"] == student_id), None)


def _transaction_view(db, transaction):
    student = _student(db, transaction["student_id"])
    return {**transaction, "student_name": student["name"] if student else "Siswa dihapus", "student_class": student["class"] if student else "-"}


@app.route("/", methods=["GET", "POST"])
def portal_home():
    role = request.values.get("role", "siswa")
    if role not in ("siswa", "guru"):
        role = "siswa"
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = next((item for item in db["users"] if item["username"] == username and item["role"] == role), None)
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            next_path = request.form.get("next", "")
            if next_path.startswith("/") and not next_path.startswith("//"):
                return redirect(next_path)
            return redirect(url_for("student_dashboard" if role == "siswa" else "teacher_dashboard"))
        flash("Username atau password tidak sesuai.", "error")
    return render_template("entry_login.html", role=role, next_path=request.values.get("next", ""))


@app.route("/login", methods=["GET", "POST"])
def login():
    role = request.values.get("role", "user")
    if role == "admin":
        return redirect(url_for("admin_dashboard", next=request.values.get("next", "")))
    if role in ("siswa", "guru"):
        return redirect(url_for("portal_home", role=role, next=request.values.get("next", "")))
    role = "user"
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = next((item for item in db["users"] if item["username"] == username and item["role"] == role), None)
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            next_path = request.form.get("next", "")
            if next_path.startswith("/") and not next_path.startswith("//"):
                return redirect(next_path)
            return redirect(url_for("user_dashboard"))
        flash("Username atau password tidak sesuai.", "error")
    return render_template("login.html", role=role, next_path=request.values.get("next", ""))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("portal_home"))


@app.route("/admin", methods=["GET", "POST"])
def admin_dashboard():
    user = current_user()
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        admin = next((item for item in db["users"] if item["username"] == username and item["role"] == "admin"), None)
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["user_id"] = admin["id"]
            next_path = request.form.get("next", "")
            if next_path.startswith("/") and not next_path.startswith("//") and next_path != "/admin":
                return redirect(next_path)
            return redirect(url_for("admin_dashboard"))
        flash("Username atau password admin tidak sesuai.", "error")
    user = current_user()
    if not user or user["role"] != "admin":
        return render_template("login.html", role="admin", next_path=request.values.get("next", ""))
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


@app.route("/siswa")
@login_required("siswa")
def student_dashboard():
    db = load_db()
    student = _student(db, current_user().get("student_id"))
    if not student:
        abort(404)
    transactions = sorted((item for item in db["transactions"] if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    return render_template("role_dashboard.html", active="siswa", portal_role="siswa", student=student, students=[], transactions=transactions[:10])


@app.route("/guru")
@login_required("guru")
def teacher_dashboard():
    db = load_db()
    teacher_class = current_user().get("class", "")
    students = [item for item in db["students"] if item["class"] == teacher_class]
    return render_template("role_dashboard.html", active="guru", portal_role="guru", student=None, students=students, transactions=[])


@app.route("/user")
@login_required("user")
def user_dashboard():
    db = load_db()
    user = current_user()
    student = _student(db, user.get("student_id"))
    if not student:
        abort(404)
    transactions = sorted((item for item in db["transactions"] if item["student_id"] == student["id"]), key=lambda item: item["created_at"], reverse=True)
    announcement = next((item for item in reversed(db["announcements"]) if item.get("published")), None)
    return render_template("user_dashboard.html", active="user", student=student, transactions=transactions[:10], announcement=announcement)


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
@login_required("user")
def user_transactions():
    db = load_db()
    student_id = current_user().get("student_id")
    transactions = sorted((item for item in db["transactions"] if item["student_id"] == student_id), key=lambda item: item["created_at"], reverse=True)
    return jsonify(transactions)


@app.route("/<path:page>")
def placeholder(page):
    title = page.strip("/").replace("-", " ").replace("/", " · ").title()
    return render_template("placeholder.html", page_title=title, active=page)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
