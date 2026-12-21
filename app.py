from datetime import date, timedelta
from flask import Flask, render_template, request, jsonify, redirect

app = Flask(__name__, static_folder="public/static", static_url_path="/static")

# Sample school data for the starter interface. Replace with a database/API in production.
STUDENTS = [
    {"id": "2351389023", "name": "M. FARHAN MUNIFUDIN", "class": "0 - SANTRI MUKIM PUTRA", "balance": 244, "daily_limit": 15000, "daily_spent": 2000, "weekly_limit": 85000, "weekly_spent": 2000, "status": "Aktif", "email": "faafyy@proton.me", "phone": "085165081922", "birth": "KEBUMEN, 0000-00-00", "address": "KARANGSAMBUNG", "mother": "Nasiroh", "mother_job": "BURUH TANI/PERKEBUNAN", "mother_phone": "6287883753344", "classes": ["SMK Teknologi Informasi · XII ANI ANIMASI (2025/2026)", "Yayasan Roudlatul Ulum · 0 SANTRI MUKIM PUTRA (2026/2027)"]},
    {"id": "2410320433", "name": "FARHAN MUALIF", "class": "7 7B", "balance": 125000, "daily_limit": 25000, "daily_spent": 8000, "weekly_limit": 125000, "weekly_spent": 18000, "status": "Aktif", "email": "farhan@example.com", "phone": "081234567890", "birth": "KEBUMEN, 12-04-2012", "address": "KEBUMEN", "mother": "Siti", "mother_job": "WIRASWASTA", "mother_phone": "081234567890", "classes": ["SMP Roudlatul Ulum · VII B (2026/2027)"]},
    {"id": "S01250074", "name": "Muhammad Farhan najib", "class": "8 8B", "balance": 78000, "daily_limit": 20000, "daily_spent": 5000, "weekly_limit": 100000, "weekly_spent": 15000, "status": "Aktif", "email": "najib@example.com", "phone": "081234567891", "birth": "KEBUMEN, 03-06-2011", "address": "PETANAHAN", "mother": "Aminah", "mother_job": "PEDAGANG", "mother_phone": "081234567891", "classes": ["SMP Roudlatul Ulum · VIII B (2026/2027)"]},
    {"id": "212221", "name": "MUHAMMAD FARHAN SAIFULL0H", "class": "7 7B", "balance": 54000, "daily_limit": 15000, "daily_spent": 0, "weekly_limit": 85000, "weekly_spent": 0, "status": "Aktif", "email": "saiful@example.com", "phone": "081234567892", "birth": "KEBUMEN, 22-01-2013", "address": "ADIMULYO", "mother": "Maryam", "mother_job": "IBU RUMAH TANGGA", "mother_phone": "081234567892", "classes": ["SMP Roudlatul Ulum · VII B (2026/2027)"]},
    {"id": "S01260031", "name": "Farhan Saputra", "class": "7 Calon Santri Putra SMP", "balance": 32000, "daily_limit": 15000, "daily_spent": 1500, "weekly_limit": 85000, "weekly_spent": 4500, "status": "Aktif", "email": "saputra@example.com", "phone": "081234567893", "birth": "KEBUMEN, 11-08-2013", "address": "GOMBONG", "mother": "Dewi", "mother_job": "WIRASWASTA", "mother_phone": "081234567893", "classes": ["SMP Roudlatul Ulum · VII (2026/2027)"]},
    {"id": "2410320469", "name": "M FARHAN HUSAENI", "class": "0 SANTRI MUKIM PUTRA", "balance": 91000, "daily_limit": 15000, "daily_spent": 4000, "weekly_limit": 85000, "weekly_spent": 12000, "status": "Aktif", "email": "husaeni@example.com", "phone": "081234567894", "birth": "KEBUMEN, 05-05-2012", "address": "KARANGSAMBUNG", "mother": "Khodijah", "mother_job": "PETANI", "mother_phone": "081234567894", "classes": ["Yayasan Roudlatul Ulum · 0 SANTRI MUKIM PUTRA (2026/2027)"]},
]

@app.template_filter("rupiah")
def rupiah(value):
    return f"Rp. {int(value):,}".replace(",", ".")

@app.route("/")
def dashboard():
    labels = [(date.today() - timedelta(days=i)).strftime("%d %b") for i in range(13, -1, -1)]
    today = date.today()
    months = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
    today_label = f"{today.day} {months[today.month - 1]} {today.year}"
    return render_template("dashboard.html", students=STUDENTS, chart_labels=labels, today_label=today_label, active="dashboard")

@app.route("/api/index")
def vercel_entrypoint_alias():
    # Direct visits to Vercel's internal function path should go to the real app root.
    return redirect("/", code=302)

@app.route("/dompet/cek-saldo")
def cek_saldo():
    return render_template("cek_saldo.html", students=STUDENTS, active="cek-saldo")

@app.route("/api/students")
def search_students():
    query = request.args.get("q", "").strip().lower()
    results = [s for s in STUDENTS if query in s["name"].lower() or query in s["id"].lower() or query in s["class"].lower()]
    return jsonify(results[:10])

@app.route("/api/students/<student_id>")
def student_detail(student_id):
    student = next((s for s in STUDENTS if s["id"] == student_id), None)
    if not student:
        return jsonify({"error": "Siswa tidak ditemukan"}), 404
    return jsonify(student)

@app.route("/<path:page>")
def placeholder(page):
    title = page.strip("/").replace("-", " ").replace("/", " · ").title()
    return render_template("placeholder.html", page_title=title, active=page)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
