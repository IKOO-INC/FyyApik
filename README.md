# FyyApik

Starter web app for a school academic and finance information system, built with Python Flask. The interface is inspired by the provided FyyApik screenshots and uses demo records to showcase the admin dashboard and student wallet balance lookup.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000. For development preview the Flask app binds to `0.0.0.0:5000`.

## Included

- Responsive school admin dashboard with transaction, attendance, and quick-action summaries.
- Student wallet balance search by name, student ID, or class, and student detail/transaction-limit views.
- Demo API endpoints: `GET /api/students?q=...` and `GET /api/students/<student_id>`.
- Navigation placeholders for future school, academic, attendance, and finance modules.

All records are sample data held in `app.py`; connect a database and authentication before using with real student or financial information.
