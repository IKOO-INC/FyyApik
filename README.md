# FyyApik

A Flask/Jinja school and wallet prototype with separate Nasabah and Admin login routes. The root path is the nasabah login; `/admin` is the admin login/dashboard.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000. Flask binds to `0.0.0.0:5000`.

## Login routes and demo accounts

- `/` is the nasabah login form. The page also has Siswa and Guru account tabs.
  - Nasabah: `wali01` / `wali123`
  - Siswa: `siswa01` / `siswa123`
  - Guru: `guru01` / `guru123`
- `/admin` is the separate admin login and dashboard.
  - Admin: `admin` / `admin123`

These are prototype credentials, not for a live school system.

## Prototype features

- `/admin`: student count, combined wallet balance, recent transactions.
- `/admin/siswa`: sample student directory and deposit/withdraw form. Withdrawals reject insufficient balances; successful transactions adjust the wallet balance and append a transaction record.
- `/admin/transaksi`: transaction history.
- `/nasabah`: logged-in nasabah wallet balance, daily/weekly usage limits, announcement, and transaction history.
- `/siswa`: logged-in student's wallet, usage limits, and transaction history.
- `/guru`: class summary and student list for the logged-in teacher.
- `/dompet/cek-saldo`: admin-only student balance lookup.
- `GET /api/students?q=...`, `GET /api/students/<student_id>` (admin session required), and `POST /api/admin/transactions` (admin session required).

## JSON data store and deployment caveat

`data/db.json` is the initial JSON data file, organized as arrays for `users`, `students`, `transactions`, and `announcements`. Locally, changes are written back to this file (or to `FYYAPIK_DATA_FILE` if set). The seed data contains demonstration records only.

Vercel serverless filesystems are not durable. On Vercel, the prototype copies the seed data to `/tmp/fyyapik-db.json`, which is temporary and can reset or diverge between function instances. It is for preview/demo only—not a persistent database. Before storing real student, authentication, or financial data, connect a persistent store (such as Supabase/Postgres), set a strong `SECRET_KEY`, and replace the demo accounts with real authentication/authorization. The JSON file contains demonstration profile fields; remove or replace all sample records before production use.
