# FyyApik

A Flask/Jinja school and wallet prototype with a student/nasabah portal and a separate Admin portal. **Siswa and Nasabah are the same account identity**: `/` is the default Siswa/Nasabah login, while `/admin` remains a separate admin login/dashboard.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000. Flask binds to `0.0.0.0:5000`.

## Login routes and demo accounts

- `/` is the Siswa/Nasabah login form.
  - Siswa/Nasabah: `siswa01` / `siswa123`
- `/admin` is the separate admin login and dashboard.
  - Admin: `admin` / `admin123`

These are prototype credentials, not for a live school system.

## Student/Nasabah portal

After login, `/siswa` (also `/siswa/home`, `/nasabah`, and `/user`) opens the same student/nasabah home dashboard. It includes a wallet summary, notification entry, financial services, academic entry, and mobile bottom navigation.

- `/siswa/wallet`: current balance, spending limits, top-up and transaction history.
- `/siswa/wallet/top_up`: preset/custom top up, validated from Rp 15.000 to Rp 5.000.000. In this demo, confirming immediately adds funds; no payment gateway is connected.
- `/siswa/daftar-tagihan`: monthly/non-monthly bill lists, session cart, and wallet checkout; insufficient balance is rejected.
- `/siswa/riwayat-pembayaran`: completed bill payments and installments.
- `/siswa/angsuran`: pay an eligible bill in partial amounts.
- `/siswa/tabungan`: demo savings deposit/withdrawal and history.
- `/siswa/infaq`: demo infaq deducted from wallet balance.
- `/siswa/profile`: student contact details and parent/guardian details.
- `/siswa/pendidikan`, `/siswa/notifications`: education summary and published notices.

## Admin portal

- `/admin`: student count, combined wallet balance, recent transactions.
- `/admin/siswa`: student directory and deposit/withdraw form. Withdrawals reject insufficient balances.
- `/admin/transaksi`: transaction history.
- `/dompet/cek-saldo`: admin-only student balance lookup.
- `GET /api/students?q=...`, `GET /api/students/<student_id>` (admin session required), and `POST /api/admin/transactions` (admin session required).

## JSON data store and deployment caveat

`data/db.json` is the prototype data source. It includes `users`, `students`, `transactions`, `announcements`, `bills`, `payments`, `savings_transactions`, and `infaq_transactions`. Locally, changes are written back to this file (or to `FYYAPIK_DATA_FILE` if set).

Vercel serverless filesystems are not durable. On Vercel, the prototype copies seed data to `/tmp/fyyapik-db.json`, which is temporary and can reset or diverge between function instances. It is for preview/demo only—not persistent storage. Top-up, bills, savings and infaq are simulations and must not be used to process real funds. Before storing real student, authentication, or financial data, connect a persistent store (such as Supabase/Postgres), set a strong `SECRET_KEY`, and replace the demo accounts with real authentication/authorization. Remove or replace sample records before production use.
