# FyyApik

A Flask/Jinja school and wallet prototype with two separate portals: Admin and User/Wali. The landing page at `/` lets visitors choose a portal.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000. Flask binds to `0.0.0.0:5000`.

## Demo accounts

- Admin: `admin` / `admin123`
- User/wali: `wali01` / `wali123` (linked to the first sample student)

The login page displays these prototype credentials. Do not reuse them for a live school system.

## Prototype features

- `/admin`: student count, combined wallet balance, recent transactions.
- `/admin/siswa`: sample student directory and deposit/withdraw form. Withdrawals reject insufficient balances; successful transactions adjust the wallet balance and append a transaction record.
- `/admin/transaksi`: transaction history.
- `/user`: linked student's wallet balance, daily/weekly usage limits, announcement, and transaction history.
- `/dompet/cek-saldo`: admin-only student balance lookup.
- `GET /api/students?q=...`, `GET /api/students/<student_id>` (admin session required), and `POST /api/admin/transactions` (admin session required).

## JSON data store and deployment caveat

`data/db.json` is the initial JSON data file, organized as arrays for `users`, `students`, `transactions`, and `announcements`. Locally, changes are written back to this file (or to `FYYAPIK_DATA_FILE` if set). The seed data contains demonstration records only.

Vercel serverless filesystems are not durable. On Vercel, the prototype copies the seed data to `/tmp/fyyapik-db.json`, which is temporary and can reset or diverge between function instances. It is for preview/demo only—not a persistent database. Before storing real student, authentication, or financial data, connect a persistent store (such as Supabase/Postgres), set a strong `SECRET_KEY`, and replace the demo accounts with real authentication/authorization. The JSON file currently contains sample profile fields; remove or replace all demo records before production use.
