"""Admin workflows for the current single-school JSON demo store.

Mutations validate fully before editing the request's state and produce audit
records. This is intentionally kept out of the relational production API until
its tenant-scoped schema/migrations exist; it must not be described as a live
multi-tenant accounting or attendance system.
"""
from __future__ import annotations

from datetime import datetime, date, timedelta, timezone
import re
import uuid

from cloudinary_storage import is_cloudinary_delivery_url


class AdminFeatureError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _id(prefix):
    return prefix + "-" + uuid.uuid4().hex[:12].upper()


def _text(value, name, maximum, required=True):
    if not isinstance(value, str):
        value = ""
    value = value.strip()
    if (required and not value) or len(value) > maximum:
        raise AdminFeatureError(f"{name} wajib diisi dan maksimal {maximum} karakter")
    return value


def _amount(value, *, minimum=1, maximum=100_000_000, name="Nominal"):
    if isinstance(value, bool):
        raise AdminFeatureError(f"{name} harus berupa bilangan bulat")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        amount = int(value)
    except (TypeError, ValueError, OverflowError):
        raise AdminFeatureError(f"{name} harus berupa bilangan bulat") from None
    if not minimum <= amount <= maximum:
        raise AdminFeatureError(f"{name} harus antara {minimum:,} dan {maximum:,}".replace(",", "."))
    return amount


def _record(state, collection, record):
    state.setdefault(collection, []).append(record)
    return record


def _student(state, student_id):
    student = next((s for s in state.get("students", []) if s.get("id") == student_id), None)
    if not student:
        raise AdminFeatureError("Siswa tidak ditemukan", 404)
    return student


def _audit(state, actor, action, entity_type, entity_id, details=None):
    _record(state, "admin_audit_log", {
        "id": _id("AUD"), "actor": actor, "action": action,
        "entity_type": entity_type, "entity_id": entity_id,
        "details": details or {}, "created_at": _now(),
    })


def apply_admin_operation(state: dict, *, actor: str, module: str, action: str, payload: dict) -> dict:
    """Apply one admin action to the supplied state; caller commits atomically."""
    if not isinstance(payload, dict):
        raise AdminFeatureError("Isi permintaan tidak valid")
    actor = _text(actor, "Aktor", 120)
    created_at = _now()

    if module == "configuration" and action == "save":
        fields = {
            "institution_code": ("Kode instansi", 40), "institution_name": ("Nama instansi", 180),
            "leader_name": ("Kepala sekolah / pimpinan", 180), "address": ("Alamat instansi", 1000),
            "academic_year": ("Tahun ajaran aktif", 9), "whatsapp_number": ("Nomor WhatsApp", 32),
            "logo_path": ("Logo instansi", 500),
        }
        values = {}
        for key, (label, maximum) in fields.items():
            values[key] = _text(payload.get(key, ""), label, maximum, required=key not in {"leader_name", "address", "whatsapp_number", "logo_path"})
        if values["academic_year"] and not re.fullmatch(r"20\d{2}/20\d{2}", values["academic_year"]):
            raise AdminFeatureError("Tahun ajaran harus berformat YYYY/YYYY")
        if values["whatsapp_number"] and not re.fullmatch(r"\+?[0-9 -]{8,20}", values["whatsapp_number"]):
            raise AdminFeatureError("Nomor WhatsApp tidak valid")
        if values["logo_path"] and not values["logo_path"].startswith(("/static/", "/admin/gallery/image/", "/gallery/image/")) and not is_cloudinary_delivery_url(values["logo_path"]):
            raise AdminFeatureError("Logo harus berasal dari gambar yang sudah diunggah ke penyimpanan yang diizinkan")
        before = state.get("school_config", {})
        state["school_config"] = {**before, **values, "updated_at": created_at, "updated_by": actor}
        _audit(state, actor, "configuration.updated", "school_config", "school", {"fields": list(values)})
        return {"message": "Profil instansi diperbarui", "config": state["school_config"]}

    if module == "academic" and action in {"year", "class", "subject", "schedule", "grade", "publish_grade", "promotion", "graduate"}:
        if action == "year":
            label = _text(payload.get("label"), "Tahun ajaran", 9)
            if not re.fullmatch(r"20\d{2}/20\d{2}", label):
                raise AdminFeatureError("Tahun ajaran harus berformat YYYY/YYYY")
            if any(x.get("label") == label for x in state.get("academic_years", [])):
                raise AdminFeatureError("Tahun ajaran sudah terdaftar", 409)
            row = {"id": _id("AY"), "label": label, "status": "active" if payload.get("active") else "planned", "created_at": created_at, "created_by": actor}
            if row["status"] == "active":
                for old in state.setdefault("academic_years", []):
                    old["status"] = "archived"
                state["school_config"] = {**state.get("school_config", {}), "academic_year": label, "updated_at": created_at}
            _record(state, "academic_years", row)
            _audit(state, actor, "academic_year.created", "academic_year", row["id"], {"label": label})
            return {"message": "Tahun ajaran disimpan", "record": row}
        if action == "class":
            name = _text(payload.get("name"), "Nama kelas/rombel", 80)
            year = _text(payload.get("academic_year"), "Tahun ajaran", 9)
            if not re.fullmatch(r"20\d{2}/20\d{2}", year):
                raise AdminFeatureError("Tahun ajaran harus berformat YYYY/YYYY")
            if any(x.get("name", "").casefold() == name.casefold() and x.get("academic_year") == year for x in state.get("school_classes", [])):
                raise AdminFeatureError("Kelas tersebut sudah terdaftar pada tahun ajaran ini", 409)
            row = {"id": _id("CLS"), "name": name, "level": _text(payload.get("level", ""), "Tingkat", 32, False), "academic_year": year, "homeroom_teacher": _text(payload.get("homeroom_teacher", ""), "Wali kelas", 120, False), "status": "active", "created_at": created_at, "created_by": actor}
            _record(state, "school_classes", row)
            _audit(state, actor, "class.created", "class", row["id"], {"name": name, "academic_year": year})
            return {"message": "Kelas/rombel dibuat", "record": row}
        if action == "subject":
            name = _text(payload.get("name"), "Nama mata pelajaran", 120)
            code = _text(payload.get("code", ""), "Kode mata pelajaran", 24, False).upper()
            year = _text(payload.get("academic_year"), "Tahun ajaran", 9)
            if not re.fullmatch(r"20\d{2}/20\d{2}", year):
                raise AdminFeatureError("Tahun ajaran harus berformat YYYY/YYYY")
            if any(x.get("name", "").casefold() == name.casefold() and x.get("academic_year") == year for x in state.get("subjects", [])):
                raise AdminFeatureError("Mata pelajaran tersebut sudah terdaftar pada tahun ajaran ini", 409)
            row = {"id": _id("SUB"), "name": name, "code": code, "academic_year": year, "status": "active", "created_at": created_at, "created_by": actor}
            _record(state, "subjects", row)
            _audit(state, actor, "subject.created", "subject", row["id"], {"name": name})
            return {"message": "Mata pelajaran dibuat", "record": row}
        if action == "schedule":
            class_name = _text(payload.get("class_name"), "Kelas", 80)
            subject = _text(payload.get("subject"), "Mata pelajaran", 120)
            teacher = _text(payload.get("teacher"), "Guru", 120)
            day = _text(payload.get("day"), "Hari", 12)
            start = _text(payload.get("start_time"), "Waktu mulai", 5)
            end = _text(payload.get("end_time"), "Waktu selesai", 5)
            if day not in {"Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"} or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or end <= start:
                raise AdminFeatureError("Hari atau rentang waktu jadwal tidak valid")
            year = _text(payload.get("academic_year"), "Tahun ajaran", 9)
            if not re.fullmatch(r"20\d{2}/20\d{2}", year):
                raise AdminFeatureError("Tahun ajaran harus berformat YYYY/YYYY")
            room = _text(payload.get("room", ""), "Ruang", 80, False)
            conflict = next((existing for existing in state.get("schedules", [])
                             if existing.get("academic_year") == year and existing.get("day") == day
                             and start < existing.get("end_time", "") and end > existing.get("start_time", "")
                             and (existing.get("class_name", "").casefold() == class_name.casefold()
                                  or existing.get("teacher", "").casefold() == teacher.casefold()
                                  or (room and existing.get("room", "").casefold() == room.casefold()))), None)
            if conflict:
                raise AdminFeatureError("Jadwal bentrok untuk kelas, guru, atau ruang yang sama", 409)
            row = {"id": _id("SCH"), "class_name": class_name, "subject": subject, "teacher": teacher, "day": day, "start_time": start, "end_time": end, "room": room, "academic_year": year, "created_at": created_at, "created_by": actor}
            _record(state, "schedules", row)
            _audit(state, actor, "schedule.created", "schedule", row["id"], {"class_name": class_name, "subject": subject})
            return {"message": "Jadwal pelajaran disimpan", "record": row}
        if action == "publish_grade":
            grade_id = _text(payload.get("grade_id"), "Nilai", 36)
            row = next((item for item in state.get("grades", []) if item.get("id") == grade_id), None)
            if not row:
                raise AdminFeatureError("Nilai tidak ditemukan", 404)
            if row.get("status") == "published":
                raise AdminFeatureError("Nilai sudah dipublikasikan", 409)
            row.update({"status": "published", "published_at": created_at, "published_by": actor})
            _audit(state, actor, "grade.published", "grade", grade_id, {"student_id": row.get("student_id")})
            return {"message": "Nilai dipublikasikan ke rekam akademik siswa"}
        if action == "grade":
            student = _student(state, payload.get("student_id"))
            subject = _text(payload.get("subject"), "Mata pelajaran", 120)
            term = _text(payload.get("term"), "Semester", 20)
            try:
                score = float(payload.get("score"))
            except (TypeError, ValueError):
                raise AdminFeatureError("Nilai harus berupa angka 0–100") from None
            if not 0 <= score <= 100:
                raise AdminFeatureError("Nilai harus berada pada rentang 0–100")
            if any(g.get("student_id") == student["id"] and g.get("subject", "").casefold() == subject.casefold() and g.get("term") == term for g in state.get("grades", [])):
                raise AdminFeatureError("Nilai untuk siswa, mapel, dan semester ini sudah ada", 409)
            row = {"id": _id("GRD"), "student_id": student["id"], "student_name": student.get("name", ""), "class_name": student.get("class", ""), "subject": subject, "term": term, "score": score, "note": _text(payload.get("note", ""), "Catatan", 300, False), "status": "draft", "created_at": created_at, "created_by": actor}
            _record(state, "grades", row)
            _audit(state, actor, "grade.recorded", "grade", row["id"], {"student_id": student["id"], "subject": subject})
            return {"message": "Nilai disimpan sebagai draf", "record": row}
        student_id = payload.get("student_id")
        target_class = _text(payload.get("target_class", ""), "Kelas tujuan", 80, False)
        current_class = _text(payload.get("current_class", ""), "Kelas saat ini", 80, False)
        if student_id:
            students = [s for s in state.get("students", []) if s.get("id") == student_id and s.get("status", "Aktif") == "Aktif"]
        elif current_class:
            students = [s for s in state.get("students", []) if s.get("class") == current_class and s.get("status", "Aktif") == "Aktif"]
        else:
            students = []
        if not students:
            raise AdminFeatureError("Pilih siswa aktif atau kelas yang memiliki siswa")
        if action == "promotion":
            to_class = target_class
            if not to_class:
                raise AdminFeatureError("Kelas tujuan wajib dipilih")
            for student in students:
                history = student.setdefault("class_history", [])
                history.append({"from": student.get("class", ""), "to": to_class, "academic_year": payload.get("academic_year", ""), "changed_at": created_at, "changed_by": actor})
                student["class"] = to_class
                student["display_class"] = to_class
                if to_class not in student.setdefault("classes", []):
                    student["classes"].append(to_class)
            action_name = "students.promoted"
        else:
            for student in students:
                student["status"] = "Lulus"
                student["graduated_at"] = created_at
                student["graduated_by"] = actor
            action_name = "students.graduated"
        _audit(state, actor, action_name, "student", ",".join(s["id"] for s in students), {"count": len(students), "target_class": target_class})
        return {"message": f"{len(students)} siswa berhasil diproses", "count": len(students)}

    if module == "library" and action in {"book", "loan", "return"}:
        if action == "book":
            title = _text(payload.get("title"), "Judul buku", 180)
            isbn = _text(payload.get("isbn", ""), "ISBN/kode buku", 40, False)
            copies = _amount(payload.get("copies", 1), minimum=1, maximum=100_000, name="Jumlah eksemplar")
            code = isbn.casefold() if isbn else title.casefold()
            if any((b.get("isbn") or b.get("title", "")).casefold() == code for b in state.get("library_books", [])):
                raise AdminFeatureError("ISBN atau judul buku tersebut sudah terdaftar", 409)
            row = {"id": _id("BOOK"), "title": title, "author": _text(payload.get("author", ""), "Penulis", 120, False), "isbn": isbn, "copies": copies, "available": copies, "status": "active", "created_at": created_at, "created_by": actor}
            _record(state, "library_books", row)
            _audit(state, actor, "library.book.created", "book", row["id"], {"title": title, "copies": copies})
            return {"message": "Buku ditambahkan ke katalog", "record": row}
        if action == "loan":
            book_id = _text(payload.get("book_id"), "Buku", 36)
            book = next((b for b in state.get("library_books", []) if b.get("id") == book_id and b.get("status") == "active"), None)
            if not book:
                raise AdminFeatureError("Buku tidak ditemukan", 404)
            if int(book.get("available", 0)) < 1:
                raise AdminFeatureError("Tidak ada eksemplar buku yang tersedia", 409)
            student = _student(state, payload.get("student_id"))
            due_date = _text(payload.get("due_date"), "Tanggal pengembalian", 10)
            try:
                date.fromisoformat(due_date)
            except ValueError:
                raise AdminFeatureError("Tanggal pengembalian tidak valid") from None
            if any(l.get("book_id") == book_id and l.get("student_id") == student["id"] and l.get("status") == "borrowed" for l in state.get("library_loans", [])):
                raise AdminFeatureError("Siswa tersebut masih meminjam salinan buku ini", 409)
            book["available"] -= 1
            row = {"id": _id("LOAN"), "book_id": book_id, "book_title": book["title"], "student_id": student["id"], "student_name": student.get("name", ""), "due_date": due_date, "status": "borrowed", "borrowed_at": created_at, "issued_by": actor}
            _record(state, "library_loans", row)
            _audit(state, actor, "library.book.loaned", "loan", row["id"], {"book_id": book_id, "student_id": student["id"]})
            return {"message": "Peminjaman buku dicatat", "record": row}
        loan_id = _text(payload.get("loan_id"), "Peminjaman", 36)
        loan = next((l for l in state.get("library_loans", []) if l.get("id") == loan_id), None)
        if not loan:
            raise AdminFeatureError("Peminjaman tidak ditemukan", 404)
        if loan.get("status") != "borrowed":
            raise AdminFeatureError("Peminjaman sudah dikembalikan", 409)
        book = next((b for b in state.get("library_books", []) if b.get("id") == loan.get("book_id")), None)
        if not book:
            raise AdminFeatureError("Data buku untuk peminjaman ini tidak ditemukan", 409)
        loan.update({"status": "returned", "returned_at": created_at, "received_by": actor})
        book["available"] = min(int(book.get("copies", 0)), int(book.get("available", 0)) + 1)
        _audit(state, actor, "library.book.returned", "loan", loan_id, {"book_id": book["id"]})
        return {"message": "Pengembalian buku dicatat"}

    if module == "kbm" and action == "record":
        class_name = _text(payload.get("class_name"), "Kelas", 80)
        subject = _text(payload.get("subject"), "Mata pelajaran", 120)
        teacher = _text(payload.get("teacher"), "Guru", 120)
        lesson_date = _text(payload.get("date"), "Tanggal", 10)
        try:
            date.fromisoformat(lesson_date)
        except ValueError:
            raise AdminFeatureError("Tanggal KBM tidak valid") from None
        row = {"id": _id("KBM"), "class_name": class_name, "subject": subject, "teacher": teacher,
               "date": lesson_date, "topic": _text(payload.get("topic"), "Materi", 300),
               "notes": _text(payload.get("notes", ""), "Catatan", 1000, False),
               "created_at": created_at, "created_by": actor}
        _record(state, "lesson_records", row)
        _audit(state, actor, "kbm.recorded", "lesson", row["id"], {"class_name": class_name, "subject": subject, "date": lesson_date})
        return {"message": "Jurnal kegiatan belajar mengajar dicatat", "record": row}

    if module == "attendance" and action in {"record", "shift", "activity", "session"}:
        if action == "record":
            student = _student(state, payload.get("student_id"))
            day = _text(payload.get("date", date.today().isoformat()), "Tanggal", 10)
            try:
                date.fromisoformat(day)
            except ValueError:
                raise AdminFeatureError("Tanggal presensi tidak valid") from None
            kind = payload.get("kind", "hadir")
            if kind not in {"hadir", "izin", "sakit", "alpa"}:
                raise AdminFeatureError("Status presensi tidak valid")
            activity_id = payload.get("activity_id", "")
            key = (student["id"], day, activity_id)
            existing = next((r for r in state.get("attendance_records", []) if (r.get("student_id"), r.get("date"), r.get("activity_id", "")) == key), None)
            if existing:
                raise AdminFeatureError("Presensi siswa pada tanggal/kegiatan tersebut sudah tercatat", 409)
            check_in = _text(payload.get("check_in", ""), "Jam masuk", 5, False)
            check_out = _text(payload.get("check_out", ""), "Jam pulang", 5, False)
            if any(value and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) for value in (check_in, check_out)) or (check_in and check_out and check_out <= check_in):
                raise AdminFeatureError("Jam presensi tidak valid")
            row = {"id": _id("ATT"), "student_id": student["id"], "student_name": student.get("name", ""), "class_name": student.get("class", ""), "date": day, "kind": kind, "check_in": check_in, "check_out": check_out, "source": "manual", "activity_id": activity_id, "note": _text(payload.get("note", ""), "Catatan", 300, False), "recorded_by": actor, "created_at": created_at}
            _record(state, "attendance_records", row)
            _audit(state, actor, "attendance.recorded", "attendance", row["id"], {"student_id": student["id"], "date": day, "kind": kind})
            return {"message": "Presensi manual tercatat", "record": row}
        collection, label = {"shift": ("attendance_shifts", "shift"), "activity": ("activities", "activity"), "session": ("activity_sessions", "session")}[action]
        title = _text(payload.get("name"), "Nama", 120)
        row = {"id": _id(label.upper()), "name": title, "status": "active", "created_at": created_at, "created_by": actor}
        if action == "shift":
            start, end = _text(payload.get("start_time"), "Waktu mulai", 5), _text(payload.get("end_time"), "Waktu selesai", 5)
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or end <= start:
                raise AdminFeatureError("Rentang waktu shift tidak valid")
            row.update({"start_time": start, "end_time": end, "target": payload.get("target", "siswa")})
        if action == "session":
            activity_id = _text(payload.get("activity_id"), "Kegiatan", 36)
            if not any(a.get("id") == activity_id for a in state.get("activities", [])):
                raise AdminFeatureError("Master kegiatan tidak ditemukan", 404)
            row["activity_id"] = activity_id
            session_date = _text(payload.get("date"), "Tanggal", 10)
            try:
                date.fromisoformat(session_date)
            except ValueError:
                raise AdminFeatureError("Tanggal sesi kegiatan tidak valid") from None
            row["date"] = session_date
        _record(state, collection, row)
        _audit(state, actor, f"attendance.{action}.created", action, row["id"], {"name": title})
        return {"message": f"{title} disimpan", "record": row}

    if module == "wallet" and action in {"transaction", "bulk", "limit", "savings"}:
        if action in {"transaction", "bulk"}:
            kind = payload.get("kind")
            if kind not in {"setor", "tarik"}:
                raise AdminFeatureError("Pilih jenis setoran atau penarikan")
            amount = _amount(payload.get("amount"), minimum=1000, maximum=10_000_000)
            idem = _text(payload.get("idempotency_key", ""), "Kunci idempotensi", 100)
            if any(t.get("idempotency_key") == idem for t in state.get("transactions", [])):
                return {"message": "Permintaan ini sudah diproses sebelumnya", "duplicate": True}
            if action == "transaction":
                students = [_student(state, payload.get("student_id"))]
            else:
                target_class = _text(payload.get("class_name", ""), "Kelas", 80)
                students = [s for s in state.get("students", []) if s.get("class") == target_class and s.get("status", "Aktif") == "Aktif"]
                if not students:
                    raise AdminFeatureError("Tidak ada siswa aktif di kelas tersebut")
                if len(students) > 500:
                    raise AdminFeatureError("Transaksi massal dibatasi 500 siswa per batch")
            if kind == "tarik" and any(int(s.get("balance", 0)) < amount for s in students):
                raise AdminFeatureError("Transaksi dibatalkan: saldo satu atau lebih siswa tidak cukup", 409)
            if kind == "tarik":
                today = date.today().isoformat()
                monday = (date.today() - timedelta(days=date.today().weekday())).isoformat()
                spent_today, spent_week = {}, {}
                for tx in state.get("transactions", []):
                    if tx.get("type") not in {"tarik", "belanja", "angsuran", "infaq"}:
                        continue
                    stamp = str(tx.get("created_at", ""))[:10]
                    if stamp == today:
                        spent_today[tx.get("student_id")] = spent_today.get(tx.get("student_id"), 0) + int(tx.get("amount", 0))
                    if stamp >= monday and stamp <= today:
                        spent_week[tx.get("student_id")] = spent_week.get(tx.get("student_id"), 0) + int(tx.get("amount", 0))
                for s in students:
                    per_tx_limit = int(s.get("per_transaction_limit", 0) or 0)
                    if per_tx_limit and amount > per_tx_limit:
                        raise AdminFeatureError("Transaksi dibatalkan: penarikan melebihi limit per transaksi", 409)
                    if int(s.get("daily_limit", 0)) and spent_today.get(s["id"], 0) + amount > int(s["daily_limit"]):
                        raise AdminFeatureError("Transaksi dibatalkan: limit harian terlampaui", 409)
                    if int(s.get("weekly_limit", 0)) and spent_week.get(s["id"], 0) + amount > int(s["weekly_limit"]):
                        raise AdminFeatureError("Transaksi dibatalkan: limit mingguan terlampaui", 409)
            description = _text(payload.get("description", ""), "Catatan", 120, False)
            if not description:
                description = "Setor massal" if action == "bulk" and kind == "setor" else "Tarik massal" if action == "bulk" else "Setor tunai" if kind == "setor" else "Penarikan tunai"
            transactions = []
            for index, student in enumerate(students):
                delta = amount if kind == "setor" else -amount
                student["balance"] = int(student.get("balance", 0)) + delta
                if kind == "tarik":
                    student["daily_spent"] = int(student.get("daily_spent", 0)) + amount
                    student["weekly_spent"] = int(student.get("weekly_spent", 0)) + amount
                row = {"id": _id("TRX"), "student_id": student["id"], "type": kind, "amount": amount, "description": description, "created_at": created_at, "actor": actor, "status": "Berhasil", "idempotency_key": idem if index == 0 else f"{idem}:{index}"}
                _record(state, "transactions", row)
                transactions.append(row)
            _audit(state, actor, "wallet.bulk_transaction" if action == "bulk" else "wallet.transaction", "wallet", ",".join(s["id"] for s in students), {"kind": kind, "amount": amount, "count": len(students), "idempotency_key": idem})
            return {"message": f"{len(students)} transaksi dompet berhasil dicatat", "count": len(students), "transactions": transactions}
        if action == "limit":
            student = _student(state, payload.get("student_id"))
            daily = _amount(payload.get("daily_limit"), minimum=0, maximum=100_000_000, name="Limit harian")
            weekly = _amount(payload.get("weekly_limit"), minimum=0, maximum=500_000_000, name="Limit mingguan")
            per_tx = _amount(payload.get("per_transaction_limit"), minimum=0, maximum=100_000_000, name="Limit per transaksi")
            previous = {k: int(student.get(k, 0)) for k in ("daily_limit", "weekly_limit", "per_transaction_limit")}
            student.update({"daily_limit": daily, "weekly_limit": weekly, "per_transaction_limit": per_tx})
            row = {"id": _id("LIM"), "student_id": student["id"], "before": previous, "after": {"daily_limit": daily, "weekly_limit": weekly, "per_transaction_limit": per_tx}, "actor": actor, "created_at": created_at}
            _record(state, "wallet_limit_audit", row)
            _audit(state, actor, "wallet.limit.updated", "student", student["id"], row["after"])
            return {"message": "Limit dompet diperbarui", "record": row}
        student = _student(state, payload.get("student_id"))
        kind = payload.get("kind")
        if kind not in {"setor", "tarik"}:
            raise AdminFeatureError("Pilih setoran atau penarikan tabungan")
        amount = _amount(payload.get("amount"), minimum=1000, maximum=10_000_000)
        idem = _text(payload.get("idempotency_key", ""), "Kunci idempotensi", 100)
        if any(tx.get("idempotency_key") == idem for tx in state.get("savings_transactions", [])):
            return {"message": "Permintaan tabungan sudah diproses sebelumnya", "duplicate": True}
        if kind == "tarik" and int(student.get("savings_balance", 0)) < amount:
            raise AdminFeatureError("Saldo tabungan tidak cukup", 409)
        description = _text(payload.get("description", ""), "Catatan", 120, False) or ("Setor tabungan" if kind == "setor" else "Tarik tabungan")
        student["savings_balance"] = int(student.get("savings_balance", 0)) + (amount if kind == "setor" else -amount)
        row = {"id": _id("SAV"), "student_id": student["id"], "type": kind, "amount": amount, "description": description, "idempotency_key": idem, "actor": actor, "created_at": created_at}
        _record(state, "savings_transactions", row)
        _audit(state, actor, "savings.transaction", "student", student["id"], {"kind": kind, "amount": amount})
        return {"message": "Transaksi tabungan admin berhasil dicatat", "record": row}

    if module == "student" and action == "update":
        student = _student(state, payload.get("student_id"))
        name = _text(payload.get("name"), "Nama siswa", 100)
        student_class = _text(payload.get("class_name"), "Kelas", 80)
        status = payload.get("status")
        if status not in {"Aktif", "Nonaktif", "Lulus", "Pindah", "Cuti"}:
            raise AdminFeatureError("Status siswa tidak valid")
        email = _text(payload.get("email", student.get("email", "")), "Email", 100, False)
        phone = _text(payload.get("phone", student.get("phone", "")), "Telepon", 30, False)
        if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise AdminFeatureError("Email siswa tidak valid")
        previous_class = student.get("class", "")
        student.update({"name": name, "class": student_class, "display_class": student_class, "status": status,
                        "email": email, "phone": phone})
        if previous_class != student_class:
            student.setdefault("class_history", []).append({"from": previous_class, "to": student_class,
                "academic_year": state.get("school_config", {}).get("academic_year", ""), "changed_at": created_at, "changed_by": actor})
            if student_class not in student.setdefault("classes", []):
                student["classes"].append(student_class)
        linked_user = next((u for u in state.get("users", []) if u.get("student_id") == student["id"]), None)
        if linked_user:
            linked_user["display_name"] = name
            linked_user["active"] = status == "Aktif"
            linked_user["session_version"] = int(linked_user.get("session_version", 0)) + 1
        _audit(state, actor, "student.updated", "student", student["id"], {"status": status, "class": student_class})
        return {"message": "Data siswa diperbarui; sesi portal dicabut bila status berubah"}

    if module == "users" and action in {"status", "reset_password"}:
        user_id = _text(payload.get("user_id"), "Akun", 80)
        user = next((row for row in state.get("users", []) if row.get("id") == user_id), None)
        if not user:
            raise AdminFeatureError("Akun tidak ditemukan", 404)
        if user.get("role") == "admin":
            raise AdminFeatureError("Perubahan akun admin harus dilakukan melalui prosedur pemulihan admin", 403)
        if action == "status":
            status = payload.get("status")
            if status not in {"active", "disabled"}:
                raise AdminFeatureError("Status akun tidak valid")
            user["active"] = status == "active"
            user["session_version"] = int(user.get("session_version", 0)) + 1
            _audit(state, actor, "user.status.updated", "user", user_id, {"status": status})
            return {"message": "Status akun diperbarui; sesi lama dicabut"}
        from werkzeug.security import generate_password_hash
        password = payload.get("password")
        if not isinstance(password, str) or len(password) < 12 or len(password) > 128:
            raise AdminFeatureError("Kata sandi baru harus terdiri dari 12–128 karakter")
        user["password_hash"] = generate_password_hash(password)
        user["session_version"] = int(user.get("session_version", 0)) + 1
        _audit(state, actor, "user.password.reset", "user", user_id, {"session_revoked": True})
        return {"message": "Kata sandi diperbarui; sesi lama dicabut"}

    if module == "finance" and action in {"account", "expense", "reconcile"}:
        if action == "account":
            code = _text(payload.get("code"), "Kode rekening", 32).upper()
            name = _text(payload.get("name"), "Nama kas/bank", 120)
            kind = payload.get("kind")
            if kind not in {"cash", "bank"}:
                raise AdminFeatureError("Jenis rekening harus kas atau bank")
            opening = _amount(payload.get("opening_balance", 0), minimum=0, maximum=1_000_000_000, name="Saldo awal")
            if any(a.get("code", "").casefold() == code.casefold() for a in state.get("financial_accounts", [])):
                raise AdminFeatureError("Kode rekening sudah terdaftar", 409)
            row = {"id": _id("FA"), "code": code, "name": name, "kind": kind, "opening_balance": opening, "balance": opening, "status": "active", "created_at": created_at, "created_by": actor}
            _record(state, "financial_accounts", row)
            _audit(state, actor, "finance.account.created", "financial_account", row["id"], {"code": code, "kind": kind})
            return {"message": "Rekening kas/bank dibuat", "record": row}
        if action == "expense":
            account_id = _text(payload.get("account_id"), "Rekening", 36)
            account = next((a for a in state.get("financial_accounts", []) if a.get("id") == account_id and a.get("status") == "active"), None)
            if not account:
                raise AdminFeatureError("Rekening kas/bank aktif tidak ditemukan", 404)
            amount = _amount(payload.get("amount"), minimum=1, maximum=100_000_000, name="Nominal pengeluaran")
            idem = _text(payload.get("idempotency_key", ""), "Kunci idempotensi", 100)
            prior = next((t for t in state.get("financial_transactions", []) if t.get("idempotency_key") == idem), None)
            if prior:
                if prior.get("account_id") == account_id and prior.get("kind") == "expense" and prior.get("amount") == amount:
                    return {"message": "Pengeluaran ini sudah diproses sebelumnya", "duplicate": True}
                raise AdminFeatureError("Kunci idempotensi sudah digunakan untuk transaksi berbeda", 409)
            if int(account.get("balance", 0)) < amount:
                raise AdminFeatureError("Saldo rekening kas/bank tidak cukup; transaksi dibatalkan", 409)
            category = _text(payload.get("category"), "Kategori pengeluaran", 80)
            beneficiary = _text(payload.get("beneficiary", ""), "Penerima", 180, False)
            reference = _text(payload.get("reference", ""), "Bukti/referensi", 120, False)
            description = _text(payload.get("description", ""), "Uraian", 300)
            before, after = int(account["balance"]), int(account["balance"]) - amount
            row = {"id": _id("FTX"), "account_id": account_id, "account_code": account["code"], "account_name": account["name"], "kind": "expense", "category": category, "beneficiary": beneficiary, "reference": reference, "description": description, "amount": amount, "balance_before": before, "balance_after": after, "idempotency_key": idem, "created_at": created_at, "created_by": actor}
            account["balance"] = after
            _record(state, "financial_transactions", row)
            _audit(state, actor, "finance.expense.recorded", "financial_transaction", row["id"], {"account_id": account_id, "amount": amount, "category": category})
            return {"message": "Pengeluaran dicatat dan saldo kas/bank diperbarui", "record": row}
        account_id = _text(payload.get("account_id"), "Rekening", 36)
        account = next((a for a in state.get("financial_accounts", []) if a.get("id") == account_id and a.get("status") == "active"), None)
        if not account:
            raise AdminFeatureError("Rekening kas/bank aktif tidak ditemukan", 404)
        statement = _amount(payload.get("statement_balance"), minimum=0, maximum=1_000_000_000, name="Saldo menurut rekening koran")
        reconciliation_date = _text(payload.get("date"), "Tanggal rekonsiliasi", 10)
        try:
            date.fromisoformat(reconciliation_date)
        except ValueError:
            raise AdminFeatureError("Tanggal rekonsiliasi tidak valid") from None
        book = int(account.get("balance", 0))
        row = {"id": _id("REC"), "account_id": account_id, "account_code": account["code"], "account_name": account["name"], "date": reconciliation_date, "statement_balance": statement, "book_balance": book, "variance": statement - book, "note": _text(payload.get("note", ""), "Catatan", 300, False), "status": "matched" if statement == book else "variance_review_required", "created_at": created_at, "created_by": actor}
        _record(state, "financial_reconciliations", row)
        _audit(state, actor, "finance.reconciled", "financial_account", account_id, {"date": reconciliation_date, "variance": row["variance"]})
        return {"message": "Perbandingan saldo dicatat; selisih harus ditinjau manual" if row["variance"] else "Saldo buku cocok dengan angka yang dimasukkan", "record": row}

    if module == "cash" and action in {"open", "close"}:
        if action == "open":
            if any(row.get("status") == "open" for row in state.get("cash_sessions", [])):
                raise AdminFeatureError("Sesi kas admin masih terbuka", 409)
            opening = _amount(payload.get("opening_amount", 0), minimum=0, maximum=100_000_000, name="Saldo awal kas")
            row = {"id": _id("CASH"), "status": "open", "opening_amount": opening, "opened_at": created_at, "opened_by": actor}
            _record(state, "cash_sessions", row)
            _audit(state, actor, "cash_session.opened", "cash_session", row["id"], {"opening_amount": opening})
            return {"message": "Sesi kas dibuka", "record": row}
        row = next((x for x in reversed(state.get("cash_sessions", [])) if x.get("status") == "open"), None)
        if not row:
            raise AdminFeatureError("Tidak ada sesi kas yang terbuka", 409)
        actual = _amount(payload.get("actual_amount"), minimum=0, maximum=100_000_000, name="Kas fisik saat tutup")
        movements = [tx for tx in state.get("transactions", []) if tx.get("created_at", "") >= row["opened_at"]]
        recorded_net = sum(int(tx.get("amount", 0)) * (1 if tx.get("type") in {"setor", "topup"} else -1 if tx.get("type") == "tarik" else 0) for tx in movements)
        expected = int(row["opening_amount"]) + recorded_net
        row.update({"status": "closed", "closed_at": created_at, "closed_by": actor, "actual_amount": actual, "recorded_expected_amount": expected, "variance": actual - expected, "movement_count": len(movements)})
        _audit(state, actor, "cash_session.closed", "cash_session", row["id"], {"variance": row["variance"], "movement_count": len(movements)})
        return {"message": "Sesi kas ditutup; selisih dicatat untuk pemeriksaan", "record": row}

    if module == "staff" and action in {"create", "status"}:
        if action == "status":
            staff_id = _text(payload.get("staff_id"), "Pegawai", 36)
            record = next((row for row in state.get("staff", []) if row.get("id") == staff_id), None)
            if not record:
                raise AdminFeatureError("Pegawai tidak ditemukan", 404)
            status = payload.get("status")
            if status not in {"active", "inactive"}:
                raise AdminFeatureError("Status pegawai tidak valid")
            record["status"] = status
            _audit(state, actor, "staff.status.updated", "staff", staff_id, {"status": status})
            return {"message": "Status pegawai diperbarui"}
        employee_id = _text(payload.get("employee_id"), "NIP/ID pegawai", 64)
        name = _text(payload.get("name"), "Nama lengkap", 180)
        role = payload.get("role")
        if role not in {"guru", "tenaga_kependidikan", "wali_kelas", "kasir"}:
            raise AdminFeatureError("Jenis pegawai tidak valid")
        if any(s.get("employee_id", "").casefold() == employee_id.casefold() for s in state.get("staff", [])):
            raise AdminFeatureError("NIP/ID pegawai sudah digunakan", 409)
        row = {"id": _id("STF"), "employee_id": employee_id, "name": name, "role": role, "email": _text(payload.get("email", ""), "Email", 254, False), "phone": _text(payload.get("phone", ""), "Telepon", 40, False), "status": "active", "created_at": created_at, "created_by": actor}
        _record(state, "staff", row)
        _audit(state, actor, "staff.created", "staff", row["id"], {"employee_id": employee_id, "role": role})
        return {"message": "Data guru/karyawan disimpan", "record": row}

    if module == "bumm" and action == "cashier":
        unit_id = _text(payload.get("unit_id"), "Unit usaha", 36)
        staff_id = _text(payload.get("staff_id"), "Kasir", 36)
        unit = next((x for x in state.get("bumm_units", []) if x.get("id") == unit_id and x.get("status") == "active"), None)
        staff = next((x for x in state.get("staff", []) if x.get("id") == staff_id and x.get("status") == "active" and x.get("role") == "kasir"), None)
        if not unit:
            raise AdminFeatureError("Unit usaha aktif tidak ditemukan", 404)
        if not staff:
            raise AdminFeatureError("Kasir aktif tidak ditemukan; daftarkan pada direktori pegawai dengan peran kasir", 404)
        if any(x.get("unit_id") == unit_id and x.get("staff_id") == staff_id and x.get("status") == "active" for x in state.get("bumm_cashiers", [])):
            raise AdminFeatureError("Kasir sudah ditugaskan ke unit tersebut", 409)
        row = {"id": _id("CAS"), "unit_id": unit_id, "unit_name": unit["name"], "staff_id": staff_id, "staff_name": staff["name"], "status": "active", "assigned_at": created_at, "assigned_by": actor}
        _record(state, "bumm_cashiers", row)
        _audit(state, actor, "bumm.cashier.assigned", "bumm_unit", unit_id, {"staff_id": staff_id})
        return {"message": "Kasir ditugaskan ke unit usaha", "record": row}

    if module == "bumm" and action in {"unit", "unit_status"}:
        if action == "unit_status":
            unit_id = _text(payload.get("unit_id"), "Unit usaha", 36)
            row = next((x for x in state.get("bumm_units", []) if x.get("id") == unit_id), None)
            if not row:
                raise AdminFeatureError("Unit usaha tidak ditemukan", 404)
            status = payload.get("status")
            if status not in {"active", "inactive"}:
                raise AdminFeatureError("Status unit tidak valid")
            row["status"] = status
            _audit(state, actor, "bumm.unit.status.updated", "bumm_unit", unit_id, {"status": status})
            return {"message": "Status unit diperbarui"}
        code = _text(payload.get("code"), "Kode unit", 32).upper()
        name = _text(payload.get("name"), "Nama unit usaha", 160)
        category = _text(payload.get("category"), "Bidang usaha", 80)
        if any(x.get("code", "").casefold() == code.casefold() for x in state.get("bumm_units", [])):
            raise AdminFeatureError("Kode unit sudah digunakan", 409)
        row = {"id": _id("BU"), "code": code, "name": name, "category": category, "status": "active", "created_at": created_at, "created_by": actor}
        _record(state, "bumm_units", row)
        _audit(state, actor, "bumm.unit.created", "bumm_unit", row["id"], {"code": code})
        return {"message": "Unit usaha disimpan", "record": row}

    if module == "gallery" and action in {"create", "archive"}:
        if action == "archive":
            gallery_id = _text(payload.get("gallery_id"), "Galeri", 36)
            row = next((x for x in state.get("gallery", []) if x.get("id") == gallery_id), None)
            if not row:
                raise AdminFeatureError("Gambar galeri tidak ditemukan", 404)
            row["status"] = "archived"
            row["archived_at"] = created_at
            row["archived_by"] = actor
            _audit(state, actor, "gallery.archived", "gallery", gallery_id, {})
            return {"message": "Gambar dikeluarkan dari galeri"}
        title = _text(payload.get("title"), "Judul foto", 140)
        image_path = _text(payload.get("image_path"), "Lokasi file gambar", 500)
        if not image_path.startswith(("/static/", "/admin/gallery/image/", "/gallery/image/")) and not is_cloudinary_delivery_url(image_path):
            raise AdminFeatureError("Gambar harus berasal dari penyimpanan yang diizinkan dan telah diunggah melalui halaman admin")
        row = {"id": _id("IMG"), "title": title, "image_path": image_path, "album": _text(payload.get("album", "slider"), "Album", 80), "status": "active", "created_at": created_at, "created_by": actor}
        _record(state, "gallery", row)
        _audit(state, actor, "gallery.created", "gallery", row["id"], {"title": title})
        return {"message": "Gambar slider/galeri ditambahkan", "record": row}

    raise AdminFeatureError("Aksi admin tidak dikenal", 404)
