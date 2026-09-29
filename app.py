import os
import sqlite3
from datetime import datetime, date
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for, flash,
    send_from_directory, jsonify, abort
)
from flask_login import (
    LoginManager, UserMixin, login_user, logout_user,
    login_required, current_user
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
ALLOWED_EXTENSIONS = {"pdf", "doc", "docx", "txt", "png", "jpg", "jpeg", "zip", "rar"}
DB_PATH = os.path.join(BASE_DIR, "sams.db")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "sams-dev-secret-key-change-in-production")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["REMEMBER_COOKIE_DURATION"] = 30 * 24 * 60 * 60  # 30 days
app.config["PERMANENT_SESSION_LIFETIME"] = 30 * 24 * 60 * 60

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"
login_manager.login_message = "Please log in to access this page."
login_manager.login_message_category = "error"


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db():
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS user (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        username      TEXT UNIQUE NOT NULL,
        email         TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role          TEXT NOT NULL CHECK(role IN ('admin','teacher','student')),
        full_name     TEXT NOT NULL,
        created_at    TEXT DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS course (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        description TEXT,
        teacher_id  INTEGER REFERENCES user(id) ON DELETE SET NULL,
        created_at  TEXT DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS student_course (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        course_id  INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
        UNIQUE(student_id, course_id)
    );

    CREATE TABLE IF NOT EXISTS assignment (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT NOT NULL,
        description TEXT,
        file_path   TEXT,
        course_id   INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
        max_marks   REAL DEFAULT 100,
        due_date    TEXT,
        created_by  INTEGER REFERENCES user(id) ON DELETE SET NULL,
        created_at  TEXT DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS submission (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id INTEGER NOT NULL REFERENCES assignment(id) ON DELETE CASCADE,
        student_id   INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        file_path    TEXT NOT NULL,
        submitted_at TEXT DEFAULT (datetime('now','localtime')),
        marks        REAL,
        feedback     TEXT,
        evaluated_at TEXT,
        UNIQUE(assignment_id, student_id)
    );
    """)
    # Seed an admin account if the table is empty
    count = db.execute("SELECT COUNT(*) FROM user WHERE role='admin'").fetchone()[0]
    if count == 0:
        db.execute(
            "INSERT INTO user (username, email, password_hash, role, full_name) VALUES (?,?,?,?,?)",
            ("admin", "admin@sams.edu",
             generate_password_hash("admin123"), "admin", "System Administrator"),
        )
    db.commit()
    db.close()


def query_db(sql, args=(), one=False):
    db = get_db()
    rows = db.execute(sql, args).fetchall()
    db.close()
    return (rows[0] if rows else None) if one else rows


def execute_db(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    last_id = cur.lastrowid
    db.close()
    return last_id


# ---------------------------------------------------------------------------
# User model for Flask-Login
# ---------------------------------------------------------------------------

class User(UserMixin):
    def __init__(self, id, username, email, role, full_name):
        self.id = id
        self.username = username
        self.email = email
        self.role = role
        self.full_name = full_name


@login_manager.user_loader
def load_user(user_id):
    row = query_db("SELECT * FROM user WHERE id = ?", (user_id,), one=True)
    if row:
        return User(row["id"], row["username"], row["email"], row["role"], row["full_name"])
    return None


# ---------------------------------------------------------------------------
# Decorators — role-based access control
# ---------------------------------------------------------------------------

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapped
    return decorator


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_upload(file, subfolder=""):
    dest_dir = os.path.join(app.config["UPLOAD_FOLDER"], subfolder)
    os.makedirs(dest_dir, exist_ok=True)
    filename = secure_filename(file.filename)
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    unique_name = f"{ts}_{filename}"
    file.save(os.path.join(dest_dir, unique_name))
    return os.path.join(subfolder, unique_name) if subfolder else unique_name


def submission_status(assignment_row, submission_row):
    """Return one of: Pending, Submitted, Late, Evaluated."""
    if submission_row:
        if submission_row["evaluated_at"]:
            return "Evaluated"
        due = assignment_row["due_date"]
        if due:
            due_dt = datetime.strptime(due, "%Y-%m-%d")
            submitted_dt = datetime.strptime(
                submission_row["submitted_at"], "%Y-%m-%d %H:%M:%S"
            )
            if submitted_dt.date() > due_dt.date():
                return "Late"
        return "Submitted"
    due = assignment_row["due_date"]
    if due:
        due_dt = datetime.strptime(due, "%Y-%m-%d")
        if date.today() > due_dt.date():
            return "Overdue"
    return "Pending"


def fmt_date(value):
    if not value:
        return "—"
    try:
        dt = datetime.strptime(value, "%Y-%m-%d")
        return dt.strftime("%b %d, %Y")
    except (ValueError, TypeError):
        try:
            dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
            return dt.strftime("%b %d, %Y, %H:%M")
        except (ValueError, TypeError):
            return value


app.jinja_env.filters["fmt_date"] = fmt_date


# ---------------------------------------------------------------------------
# Context processor — inject current datetime so dashboards can compare
# ---------------------------------------------------------------------------

@app.context_processor
def inject_now():
    return {"now": datetime.now()}


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/")
@login_required
def index():
    if current_user.role == "admin":
        return redirect(url_for("admin_dashboard"))
    if current_user.role == "teacher":
        return redirect(url_for("teacher_dashboard"))
    return redirect(url_for("student_dashboard"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = request.form.get("remember") == "on"
        user_row = query_db("SELECT * FROM user WHERE username = ?", (username,), one=True)
        if user_row and check_password_hash(user_row["password_hash"], password):
            user = User(user_row["id"], user_row["username"], user_row["email"],
                        user_row["role"], user_row["full_name"])
            login_user(user, remember=remember)
            flash(f"Welcome back, {user.full_name}!", "success")
            return redirect(url_for("index"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Admin routes
# ---------------------------------------------------------------------------

@app.route("/admin/dashboard")
@role_required("admin")
def admin_dashboard():
    stats = {
        "teachers": query_db("SELECT COUNT(*) AS c FROM user WHERE role='teacher'")[0]["c"],
        "students": query_db("SELECT COUNT(*) AS c FROM user WHERE role='student'")[0]["c"],
        "courses": query_db("SELECT COUNT(*) AS c FROM course")[0]["c"],
        "assignments": query_db("SELECT COUNT(*) AS c FROM assignment")[0]["c"],
        "submissions": query_db("SELECT COUNT(*) AS c FROM submission")[0]["c"],
    }
    return render_template("admin/dashboard.html", stats=stats)


@app.route("/admin/users")
@role_required("admin")
def admin_users():
    users = query_db("SELECT * FROM user ORDER BY created_at DESC")
    return render_template("admin/users.html", users=users)


@app.route("/admin/users/add", methods=["POST"])
@role_required("admin")
def admin_add_user():
    username = request.form.get("username", "").strip()
    email = request.form.get("email", "").strip()
    full_name = request.form.get("full_name", "").strip()
    role = request.form.get("role", "")
    password = request.form.get("password", "")
    if not all([username, email, full_name, role, password]):
        flash("All fields are required.", "error")
        return redirect(url_for("admin_users"))
    if role not in ("teacher", "student"):
        flash("Role must be teacher or student.", "error")
        return redirect(url_for("admin_users"))
    existing = query_db("SELECT id FROM user WHERE username=? OR email=?", (username, email), one=True)
    if existing:
        flash("Username or email already exists.", "error")
        return redirect(url_for("admin_users"))
    execute_db(
        "INSERT INTO user (username, email, password_hash, role, full_name) VALUES (?,?,?,?,?)",
        (username, email, generate_password_hash(password), role, full_name),
    )
    flash(f"User '{username}' created successfully.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@role_required("admin")
def admin_delete_user(user_id):
    row = query_db("SELECT * FROM user WHERE id=?", (user_id,), one=True)
    if not row:
        flash("User not found.", "error")
        return redirect(url_for("admin_users"))
    if row["role"] == "admin":
        flash("Cannot delete an admin account.", "error")
        return redirect(url_for("admin_users"))
    execute_db("DELETE FROM user WHERE id=?", (user_id,))
    flash(f"User '{row['username']}' deleted.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/courses")
@role_required("admin")
def admin_courses():
    courses = query_db("""
        SELECT c.*, u.full_name AS teacher_name
        FROM course c
        LEFT JOIN user u ON c.teacher_id = u.id
        ORDER BY c.created_at DESC
    """)
    teachers = query_db("SELECT id, full_name FROM user WHERE role='teacher' ORDER BY full_name")
    return render_template("admin/courses.html", courses=courses, teachers=teachers)


@app.route("/admin/courses/add", methods=["POST"])
@role_required("admin")
def admin_add_course():
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    teacher_id = request.form.get("teacher_id", type=int)
    if not name:
        flash("Course name is required.", "error")
        return redirect(url_for("admin_courses"))
    if teacher_id in (None, 0):
        teacher_id = None
    execute_db(
        "INSERT INTO course (name, description, teacher_id) VALUES (?,?,?)",
        (name, description, teacher_id),
    )
    flash(f"Course '{name}' created.", "success")
    return redirect(url_for("admin_courses"))


@app.route("/admin/courses/<int:course_id>/delete", methods=["POST"])
@role_required("admin")
def admin_delete_course(course_id):
    row = query_db("SELECT name FROM course WHERE id=?", (course_id,), one=True)
    if not row:
        flash("Course not found.", "error")
        return redirect(url_for("admin_courses"))
    execute_db("DELETE FROM course WHERE id=?", (course_id,))
    flash(f"Course '{row['name']}' deleted.", "success")
    return redirect(url_for("admin_courses"))


@app.route("/admin/courses/<int:course_id>/assign-teacher", methods=["POST"])
@role_required("admin")
def admin_assign_teacher(course_id):
    teacher_id = request.form.get("teacher_id", type=int)
    if teacher_id in (None, 0):
        teacher_id = None
    execute_db("UPDATE course SET teacher_id=? WHERE id=?", (teacher_id, course_id))
    flash("Teacher assigned.", "success")
    return redirect(url_for("admin_courses"))


@app.route("/admin/enrollments")
@role_required("admin")
def admin_enrollments():
    courses = query_db("SELECT id, name FROM course ORDER BY name")
    students = query_db("SELECT id, full_name FROM user WHERE role='student' ORDER BY full_name")
    enrollments = query_db("""
        SELECT sc.id, u.full_name AS student_name, u.username, c.name AS course_name
        FROM student_course sc
        JOIN user u ON sc.student_id = u.id
        JOIN course c ON sc.course_id = c.id
        ORDER BY u.full_name, c.name
    """)
    return render_template("admin/enrollments.html", courses=courses, students=students, enrollments=enrollments)


@app.route("/admin/enrollments/add", methods=["POST"])
@role_required("admin")
def admin_add_enrollment():
    student_id = request.form.get("student_id", type=int)
    course_id = request.form.get("course_id", type=int)
    if not student_id or not course_id:
        flash("Select both a student and a course.", "error")
        return redirect(url_for("admin_enrollments"))
    existing = query_db(
        "SELECT id FROM student_course WHERE student_id=? AND course_id=?",
        (student_id, course_id), one=True,
    )
    if existing:
        flash("Student is already enrolled in this course.", "error")
        return redirect(url_for("admin_enrollments"))
    execute_db(
        "INSERT INTO student_course (student_id, course_id) VALUES (?,?)",
        (student_id, course_id),
    )
    flash("Student enrolled successfully.", "success")
    return redirect(url_for("admin_enrollments"))


@app.route("/admin/enrollments/<int:enrollment_id>/delete", methods=["POST"])
@role_required("admin")
def admin_delete_enrollment(enrollment_id):
    execute_db("DELETE FROM student_course WHERE id=?", (enrollment_id,))
    flash("Enrollment removed.", "success")
    return redirect(url_for("admin_enrollments"))


# ---------------------------------------------------------------------------
# Teacher routes
# ---------------------------------------------------------------------------

@app.route("/teacher/dashboard")
@role_required("teacher")
def teacher_dashboard():
    stats = {
        "courses": query_db(
            "SELECT COUNT(*) AS c FROM course WHERE teacher_id=?", (current_user.id,)
        )[0]["c"],
        "assignments": query_db(
            "SELECT COUNT(*) AS c FROM assignment WHERE created_by=?", (current_user.id,)
        )[0]["c"],
        "submissions": query_db(
            "SELECT COUNT(*) AS c FROM submission s "
            "JOIN assignment a ON s.assignment_id=a.id WHERE a.created_by=?",
            (current_user.id,),
        )[0]["c"],
        "pending_eval": query_db(
            "SELECT COUNT(*) AS c FROM submission s "
            "JOIN assignment a ON s.assignment_id=a.id "
            "WHERE a.created_by=? AND s.evaluated_at IS NULL",
            (current_user.id,),
        )[0]["c"],
    }
    recent = query_db("""
        SELECT s.*, a.title AS assignment_title, u.full_name AS student_name,
               a.max_marks, a.due_date
        FROM submission s
        JOIN assignment a ON s.assignment_id = a.id
        JOIN user u ON s.student_id = u.id
        WHERE a.created_by = ?
        ORDER BY s.submitted_at DESC
        LIMIT 5
    """, (current_user.id,))
    return render_template("teacher/dashboard.html", stats=stats, recent=recent)


@app.route("/teacher/assignments")
@role_required("teacher")
def teacher_assignments():
    assignments = query_db("""
        SELECT a.*, c.name AS course_name,
               (SELECT COUNT(*) FROM submission s WHERE s.assignment_id = a.id) AS submission_count
        FROM assignment a
        LEFT JOIN course c ON a.course_id = c.id
        WHERE a.created_by = ?
        ORDER BY a.created_at DESC
    """, (current_user.id,))
    return render_template("teacher/assignments.html", assignments=assignments)


@app.route("/teacher/assignments/create", methods=["GET", "POST"])
@role_required("teacher")
def teacher_create_assignment():
    courses = query_db(
        "SELECT id, name FROM course WHERE teacher_id=? ORDER BY name", (current_user.id,)
    )
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        course_id = request.form.get("course_id", type=int)
        max_marks = request.form.get("max_marks", type=float) or 100
        due_date = request.form.get("due_date", "").strip() or None
        if not title or not course_id:
            flash("Title and course are required.", "error")
            return render_template("teacher/create_assignment.html", courses=courses)
        file_path = None
        file = request.files.get("file")
        if file and file.filename and allowed_file(file.filename):
            file_path = save_upload(file, "questions")
        execute_db(
            "INSERT INTO assignment (title, description, file_path, course_id, max_marks, due_date, created_by) "
            "VALUES (?,?,?,?,?,?,?)",
            (title, description, file_path, course_id, max_marks, due_date, current_user.id),
        )
        flash("Assignment created successfully.", "success")
        return redirect(url_for("teacher_assignments"))
    return render_template("teacher/create_assignment.html", courses=courses)


@app.route("/teacher/assignments/<int:assignment_id>/delete", methods=["POST"])
@role_required("teacher")
def teacher_delete_assignment(assignment_id):
    row = query_db("SELECT * FROM assignment WHERE id=? AND created_by=?",
                   (assignment_id, current_user.id), one=True)
    if not row:
        flash("Assignment not found or you do not own it.", "error")
        return redirect(url_for("teacher_assignments"))
    if row["file_path"]:
        fp = os.path.join(app.config["UPLOAD_FOLDER"], row["file_path"])
        if os.path.exists(fp):
            os.remove(fp)
    execute_db("DELETE FROM assignment WHERE id=?", (assignment_id,))
    flash("Assignment deleted.", "success")
    return redirect(url_for("teacher_assignments"))


@app.route("/teacher/assignments/<int:assignment_id>/submissions")
@role_required("teacher")
def teacher_submissions(assignment_id):
    assignment = query_db(
        "SELECT * FROM assignment WHERE id=? AND created_by=?",
        (assignment_id, current_user.id), one=True,
    )
    if not assignment:
        abort(404)
    submissions = query_db("""
        SELECT s.*, u.full_name AS student_name, u.username, u.email
        FROM submission s
        JOIN user u ON s.student_id = u.id
        WHERE s.assignment_id = ?
        ORDER BY s.submitted_at DESC
    """, (assignment_id,))
    return render_template("teacher/submissions.html", assignment=assignment, submissions=submissions)


@app.route("/teacher/submissions/<int:submission_id>/evaluate", methods=["POST"])
@role_required("teacher")
def teacher_evaluate(submission_id):
    sub = query_db("""
        SELECT s.* FROM submission s
        JOIN assignment a ON s.assignment_id = a.id
        WHERE s.id=? AND a.created_by=?
    """, (submission_id, current_user.id), one=True)
    if not sub:
        flash("Submission not found or you do not have permission.", "error")
        return redirect(url_for("teacher_assignments"))
    marks = request.form.get("marks", type=float)
    feedback = request.form.get("feedback", "").strip()
    if marks is None:
        flash("Marks are required.", "error")
        return redirect(url_for("teacher_submissions", assignment_id=sub["assignment_id"]))
    execute_db(
        "UPDATE submission SET marks=?, feedback=?, evaluated_at=datetime('now','localtime') WHERE id=?",
        (marks, feedback, submission_id),
    )
    flash("Marks and feedback saved.", "success")
    return redirect(url_for("teacher_submissions", assignment_id=sub["assignment_id"]))


# ---------------------------------------------------------------------------
# Student routes
# ---------------------------------------------------------------------------

@app.route("/student/dashboard")
@role_required("student")
def student_dashboard():
    stats = {
        "total": query_db(
            "SELECT COUNT(*) AS c FROM assignment a "
            "JOIN student_course sc ON a.course_id = sc.course_id "
            "WHERE sc.student_id = ?", (current_user.id,)
        )[0]["c"],
        "submitted": query_db(
            "SELECT COUNT(*) AS c FROM submission WHERE student_id = ?", (current_user.id,)
        )[0]["c"],
        "pending": query_db(
            "SELECT COUNT(*) AS c FROM assignment a "
            "JOIN student_course sc ON a.course_id = sc.course_id "
            "WHERE sc.student_id = ? "
            "AND a.id NOT IN (SELECT assignment_id FROM submission WHERE student_id = ?)",
            (current_user.id, current_user.id),
        )[0]["c"],
        "evaluated": query_db(
            "SELECT COUNT(*) AS c FROM submission WHERE student_id = ? AND evaluated_at IS NOT NULL",
            (current_user.id,),
        )[0]["c"],
    }
    upcoming = query_db("""
        SELECT a.title, a.due_date, c.name AS course_name
        FROM assignment a
        JOIN student_course sc ON a.course_id = sc.course_id
        JOIN course c ON a.course_id = c.id
        WHERE sc.student_id = ?
          AND a.id NOT IN (SELECT assignment_id FROM submission WHERE student_id = ?)
        ORDER BY a.due_date ASC
        LIMIT 5
    """, (current_user.id, current_user.id))
    return render_template("student/dashboard.html", stats=stats, upcoming=upcoming)


@app.route("/student/assignments")
@role_required("student")
def student_assignments():
    assignments = query_db("""
        SELECT a.*, c.name AS course_name, s.id AS submission_id,
               s.marks, s.feedback, s.evaluated_at, s.submitted_at, s.file_path AS sub_file
        FROM assignment a
        JOIN student_course sc ON a.course_id = sc.course_id
        JOIN course c ON a.course_id = c.id
        LEFT JOIN submission s ON s.assignment_id = a.id AND s.student_id = ?
        WHERE sc.student_id = ?
        ORDER BY a.due_date ASC
    """, (current_user.id, current_user.id))
    enriched = []
    for row in assignments:
        d = dict(row)
        d["status"] = submission_status(row, row if row["submission_id"] else None)
        enriched.append(d)
    return render_template("student/assignments.html", assignments=enriched)


@app.route("/student/assignments/<int:assignment_id>/submit", methods=["GET", "POST"])
@role_required("student")
def student_submit(assignment_id):
    assignment = query_db("""
        SELECT a.* FROM assignment a
        JOIN student_course sc ON a.course_id = sc.course_id
        WHERE a.id = ? AND sc.student_id = ?
    """, (assignment_id, current_user.id), one=True)
    if not assignment:
        abort(404)
    existing = query_db(
        "SELECT * FROM submission WHERE assignment_id=? AND student_id=?",
        (assignment_id, current_user.id), one=True,
    )
    if request.method == "POST":
        if existing:
            flash("You have already submitted this assignment.", "error")
            return redirect(url_for("student_assignments"))
        file = request.files.get("file")
        if not file or not file.filename or not allowed_file(file.filename):
            flash("Please upload a valid file.", "error")
            return render_template("student/submit.html", assignment=assignment)
        file_path = save_upload(file, "submissions")
        execute_db(
            "INSERT INTO submission (assignment_id, student_id, file_path) VALUES (?,?,?)",
            (assignment_id, current_user.id, file_path),
        )
        flash("Assignment submitted successfully.", "success")
        return redirect(url_for("student_assignments"))
    return render_template("student/submit.html", assignment=assignment, existing=existing)


@app.route("/student/submission/<int:assignment_id>/result")
@role_required("student")
def student_result(assignment_id):
    sub = query_db("""
        SELECT s.*, a.title, a.max_marks, a.due_date, a.description AS assignment_desc
        FROM submission s
        JOIN assignment a ON s.assignment_id = a.id
        WHERE s.assignment_id = ? AND s.student_id = ?
    """, (assignment_id, current_user.id), one=True)
    if not sub:
        abort(404)
    return render_template("student/result.html", submission=sub)


# ---------------------------------------------------------------------------
# File download (serves uploaded files; auth required)
# ---------------------------------------------------------------------------

@app.route("/uploads/<path:filename>")
@login_required
def serve_upload(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


# ---------------------------------------------------------------------------
# API endpoint for auto-refresh dashboard stats
# ---------------------------------------------------------------------------

@app.route("/api/dashboard-stats")
@login_required
def api_dashboard_stats():
    role = current_user.role
    data = {}
    if role == "admin":
        data = {
            "teachers": query_db("SELECT COUNT(*) AS c FROM user WHERE role='teacher'")[0]["c"],
            "students": query_db("SELECT COUNT(*) AS c FROM user WHERE role='student'")[0]["c"],
            "courses": query_db("SELECT COUNT(*) AS c FROM course")[0]["c"],
            "assignments": query_db("SELECT COUNT(*) AS c FROM assignment")[0]["c"],
        }
    elif role == "teacher":
        data = {
            "courses": query_db("SELECT COUNT(*) AS c FROM course WHERE teacher_id=?", (current_user.id,))[0]["c"],
            "assignments": query_db("SELECT COUNT(*) AS c FROM assignment WHERE created_by=?", (current_user.id,))[0]["c"],
            "submissions": query_db("SELECT COUNT(*) AS c FROM submission s JOIN assignment a ON s.assignment_id=a.id WHERE a.created_by=?", (current_user.id,))[0]["c"],
            "pending_eval": query_db("SELECT COUNT(*) AS c FROM submission s JOIN assignment a ON s.assignment_id=a.id WHERE a.created_by=? AND s.evaluated_at IS NULL", (current_user.id,))[0]["c"],
        }
    elif role == "student":
        data = {
            "total": query_db("SELECT COUNT(*) AS c FROM assignment a JOIN student_course sc ON a.course_id=sc.course_id WHERE sc.student_id=?", (current_user.id,))[0]["c"],
            "submitted": query_db("SELECT COUNT(*) AS c FROM submission WHERE student_id=?", (current_user.id,))[0]["c"],
            "pending": query_db("SELECT COUNT(*) AS c FROM assignment a JOIN student_course sc ON a.course_id=sc.course_id WHERE sc.student_id=? AND a.id NOT IN (SELECT assignment_id FROM submission WHERE student_id=?)", (current_user.id, current_user.id))[0]["c"],
            "evaluated": query_db("SELECT COUNT(*) AS c FROM submission WHERE student_id=? AND evaluated_at IS NOT NULL", (current_user.id,))[0]["c"],
        }
    return jsonify(data)


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403,
                           message="You do not have permission to access this page."), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404,
                           message="The page you are looking for does not exist."), 404


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db()
    app.run(debug=True, host="0.0.0.0", port=5000)
