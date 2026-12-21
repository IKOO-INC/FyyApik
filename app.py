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
                if target_role in ("nasabah", "user", "siswa", "guru"):
                    return redirect(url_for("portal_home", next=request.path))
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
        # Only redirect a genuine root visit. Vercel can invoke this view as a
        # fallback while the WSGI rewrite still reports /api/index; redirecting
        # that fallback back to the rewritten path can create a redirect loop.
        authenticated = current_user()
        if authenticated:
            destination = "admin_dashboard" if authenticated["role"] == "admin" else "student_dashboard"
            return redirect(url_for(destination))
    if request.method == "POST":
        db = load_db()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = next((item for item in db["users"] if item["username"] == username and item["role"] == "nasabah"), None)
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            next_path = request.form.get("next", "")
            if next_path.startswith("/") and not next_path.startswith("//"):
                return redirect(next_path)
            return redirect(url_for("student_dashboard"))
        flash("Username atau password nasabah tidak sesuai.", "error")
    return render_template("student/login.html", next_path=request.values.get("next", ""))


@app.route("/api/index", methods=["GET", "POST"])
def api_index_fallback():
    # If a platform rewrite loses its original path marker, do not send an
    # authenticated request through the root redirect again. Render the proper
    # role dashboard directly; unauthenticated visitors get the student login.
    user = current_user()
    if user and request.method == "GET":
        if user["role"] == "admin":
            return admin_dashboard()
        if user["role"] == "nasabah":
            return student_dashboard()
    return portal_home()


@app.route("/login", methods=["GET", "POST"])
def login():
    role = request.values.get("role", "nasabah")
    if role == "admin":
        return redirect(url_for("admin_dashboard", next=request.values.get("next", "")))
    if role == "user":
        role = "nasabah"
    if role in ("nasabah", "siswa", "guru"):
        return redirect(url_for("portal_home", role=role, next=request.values.get("next", "")))
    return redirect(url_for("portal_home"))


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


@app.route("/user")
@app.route("/nasabah")
@app.route("/siswa")
@app.route("/siswa/home")
@login_required("nasabah")
def student_dashboard():
    db, student, transactions, bills, announcement = _nasabah_context()
    return render_template("student/home.html", student=student, transactions=transactions[:5], bills=bills, announcement=announcement, hide_bottom_nav=False)


@app.route("/siswa/wallet")
@login_required("nasabah")
def student_wallet():
    db, student, transactions, bills, _ = _nasabah_context()
    tab = request.args.get("tab", "saldo")
    if tab not in ("saldo", "topup", "transaksi"):
        tab = "saldo"
    topups = [tx for tx in transactions if tx.get("type") in ("topup", "setor")]
    return render_template("student/wallet.html", student=student, transactions=transactions[:5], topups=topups[:20], tab=tab)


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
            student["balance"] += amount
            transaction = _new_transaction(student["id"], "topup", amount, "Top up dompet", current_user()["display_name"])
            db["transactions"].append(transaction)
            save_db(db)
        flash("Top up demo berhasil ditambahkan ke saldo.", "success")
        return redirect(url_for("student_wallet", tab="saldo"))
    _, student, *_ = _nasabah_context()
    return render_template("student/top_up.html", student=student)


@app.route("/siswa/daftar-tagihan")
@login_required("nasabah")
def student_bills():
    db, student, _, bills, _ = _nasabah_context()
    category = request.args.get("jenis", "non-bulanan")
    if category not in ("non-bulanan", "bulanan"):
        category = "non-bulanan"
    visible_bills = [bill for bill in bills if bill["category"] == category]
    cart_ids = session.get("bill_cart", [])
    cart = [bill for bill in bills if bill["id"] in cart_ids and bill["paid_amount"] < bill["amount"]]
    return render_template("student/bills.html", student=student, bills=visible_bills, category=category, cart=cart, cart_total=sum(b["amount"]-b["paid_amount"] for b in cart))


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
    return render_template("student/payments.html", student=student, payments=payments)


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
    return render_template("student/installments.html", student=student, bills=installments)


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
    return render_template("student/savings.html", student=student, history=history[:10])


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
    return render_template("student/infaq.html", student=student, history=history[:10])


@app.route("/siswa/pendidikan")
@login_required("nasabah")
def student_education():
    _, student, *_ = _nasabah_context()
    return render_template("student/education.html", student=student)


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
    return render_template("student/profile.html", student=student)


@app.route("/siswa/notifications")
@login_required("nasabah")
def student_notifications():
    db, student, *_ = _nasabah_context()
    announcements = [item for item in db["announcements"] if item.get("published")]
    return render_template("student/notifications.html", student=student, announcements=announcements)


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
def placeholder(page):
    title = page.strip("/").replace("-", " ").replace("/", " · ").title()
    return render_template("placeholder.html", page_title=title, active=page)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
