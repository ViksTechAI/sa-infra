import csv
import io
import logging
import os
import re
import smtplib
import sqlite3
import uuid
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("sa_infra")

# Load .env file from the project root (if python-dotenv is installed)
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "sa_infra.db"
UPLOAD_FOLDER = BASE_DIR / "uploads"
UPLOAD_FOLDER.mkdir(exist_ok=True)

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
ALLOWED_PDF_EXTENSIONS = {"pdf"}
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "webm", "mov"}

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass


# =====================================
# APP INITIALIZATION & CONFIGURATION
# =====================================

app = Flask(
    __name__,
    template_folder=str(BASE_DIR),
)

app.config["SECRET_KEY"] = os.environ.get("SA_SECRET_KEY", "dev-only-change-this")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB max upload size (for videos)

ADMIN_USERNAME = os.environ.get("SA_ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("SA_ADMIN_PASSWORD", "Password123")


# =====================================
# HELPERS
# =====================================

def parse_positive_int(value):
    try:
        parsed = int(value)
        return parsed if parsed > 0 else None
    except (TypeError, ValueError):
        return None


def normalize_whatsapp(raw_number):
    return re.sub(r"\D+", "", raw_number or "")


def save_uploaded_file(file_storage, allowed_extensions):
    if not file_storage or not file_storage.filename:
        return None

    filename = secure_filename(file_storage.filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in allowed_extensions:
        return None

    unique_name = f"{uuid.uuid4().hex}_{filename}"
    file_storage.save(UPLOAD_FOLDER / unique_name)
    return unique_name


def remove_uploaded_file(filename):
    if filename:
        fpath = UPLOAD_FOLDER / filename
        if fpath.exists():
            fpath.unlink()


# =====================================
# DATABASE HELPERS (SQLite)
# =====================================

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS enquiries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT,
                message TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                location TEXT NOT NULL,
                description TEXT,
                amenities TEXT,
                specifications TEXT,
                image_filename TEXT,
                brochure_filename TEXT,
                video_filename TEXT,
                floorplan_filename TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        # Safely migrate existing sa_infra.db if new columns don't exist yet
        for col in ("video_filename", "floorplan_filename"):
            try:
                conn.execute(f"ALTER TABLE projects ADD COLUMN {col} TEXT")
            except sqlite3.OperationalError:
                pass

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS site_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                hero_tagline TEXT,
                hero_title TEXT,
                hero_subtitle TEXT,
                seo_title TEXT,
                seo_description TEXT,
                whatsapp_number TEXT,
                notify_email TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS news_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                published_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS testimonials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_name TEXT NOT NULL,
                role_or_project TEXT,
                quote TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO site_settings
            (id, hero_tagline, hero_title, hero_subtitle, seo_title, seo_description, whatsapp_number, notify_email)
            VALUES (
                1,
                'BUILDING TRUST. CREATING LANDMARKS.',
                'Spaces that inspire. Foundations that last.',
                'Thoughtfully planned real estate and construction solutions shaped around quality, trust and lasting value.',
                'SA Infra | Real Estate & Construction',
                'Premium real estate, residential, and commercial construction projects by SA Infra.',
                '',
                ''
            )
            """
        )
        conn.commit()


init_db()


def send_enquiry_notification(notify_email, name, email, phone, message):
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))

    if not (notify_email and smtp_host and smtp_user and smtp_pass):
        return

    msg = EmailMessage()
    msg["Subject"] = f"New SA Infra Enquiry from {name}"
    msg["From"] = smtp_user
    msg["To"] = notify_email
    msg.set_content(
        f"Name: {name}\nEmail: {email}\nPhone: {phone or '-'}\n\nMessage:\n{message}"
    )

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as exc:
        logger.warning("Failed to send enquiry notification email: %s", exc)


@app.context_processor
def inject_site_settings():
    try:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM site_settings WHERE id = 1").fetchone()
        return {"site": dict(row) if row else {}}
    except sqlite3.OperationalError:
        return {"site": {}}


# =====================================
# ADMIN AUTHENTICATION & DASHBOARD
# =====================================

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("admin_logged_in"):
        return redirect(url_for("admin_enquiries"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            session.clear()
            session["admin_logged_in"] = True
            return redirect(url_for("admin_enquiries"))

        return render_template(
            "admin_login.html",
            error="Invalid username or password!",
        )

    return render_template("admin_login.html")


@app.route("/admin/enquiries")
@app.route("/dashboard")
@app.route("/dashboard.html")
def admin_enquiries():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        enquiries = conn.execute(
            "SELECT * FROM enquiries ORDER BY id DESC"
        ).fetchall()

    return render_template("admin_enquiries.html", enquiries=enquiries)


@app.route("/admin/enquiries/export")
def export_enquiries():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        rows = conn.execute(
            "SELECT date, name, email, phone, message FROM enquiries ORDER BY id DESC"
        ).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Name", "Email", "Phone", "Message"])
    for row in rows:
        writer.writerow([row["date"], row["name"], row["email"], row["phone"], row["message"]])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=sa_infra_enquiries.csv"},
    )


@app.route("/admin/enquiries/delete/<int:enquiry_id>", methods=["POST"])
def delete_enquiry(enquiry_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        conn.execute("DELETE FROM enquiries WHERE id = ?", (enquiry_id,))
        conn.commit()

    flash("Enquiry deleted.", "success")
    return redirect(url_for("admin_enquiries"))


# =====================================
# ADMIN CMS, NEWS & TESTIMONIALS
# =====================================

@app.route("/admin/cms", methods=["GET", "POST"])
def admin_cms():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        if request.method == "POST":
            action = request.form.get("action", "settings")

            if action == "settings":
                whatsapp_clean = normalize_whatsapp(request.form.get("whatsapp_number", ""))
                conn.execute(
                    """
                    UPDATE site_settings
                    SET hero_tagline = ?, hero_title = ?, hero_subtitle = ?,
                        seo_title = ?, seo_description = ?, whatsapp_number = ?, notify_email = ?
                    WHERE id = 1
                    """,
                    (
                        request.form.get("hero_tagline", "").strip(),
                        request.form.get("hero_title", "").strip(),
                        request.form.get("hero_subtitle", "").strip(),
                        request.form.get("seo_title", "").strip(),
                        request.form.get("seo_description", "").strip(),
                        whatsapp_clean,
                        request.form.get("notify_email", "").strip(),
                    ),
                )
                flash("Site settings saved.", "success")
            elif action == "add_news":
                title = request.form.get("news_title", "").strip()
                summary = request.form.get("news_summary", "").strip()
                if title and summary:
                    conn.execute(
                        "INSERT INTO news_posts (title, summary, published_at) VALUES (?, ?, ?)",
                        (title, summary, datetime.now().strftime("%Y-%m-%d")),
                    )
                    flash("News post added.", "success")
                else:
                    flash("Headline and summary are required.", "error")
            elif action == "delete_news":
                item_id = parse_positive_int(request.form.get("id"))
                if item_id is not None:
                    conn.execute("DELETE FROM news_posts WHERE id = ?", (item_id,))
                    flash("News post deleted.", "success")
                else:
                    flash("Invalid news post ID.", "error")
            elif action == "add_testimonial":
                client_name = request.form.get("client_name", "").strip()
                role = request.form.get("role_or_project", "").strip()
                quote = request.form.get("quote", "").strip()
                if client_name and quote:
                    conn.execute(
                        "INSERT INTO testimonials (client_name, role_or_project, quote, created_at) VALUES (?, ?, ?, ?)",
                        (client_name, role, quote, datetime.now().strftime("%Y-%m-%d")),
                    )
                    flash("Testimonial added.", "success")
                else:
                    flash("Client name and quote are required.", "error")
            elif action == "delete_testimonial":
                item_id = parse_positive_int(request.form.get("id"))
                if item_id is not None:
                    conn.execute("DELETE FROM testimonials WHERE id = ?", (item_id,))
                    flash("Testimonial deleted.", "success")
                else:
                    flash("Invalid testimonial ID.", "error")

            conn.commit()
            return redirect(url_for("admin_cms"))

        settings = conn.execute("SELECT * FROM site_settings WHERE id = 1").fetchone()
        news_list = conn.execute("SELECT * FROM news_posts ORDER BY id DESC").fetchall()
        testimonials_list = conn.execute("SELECT * FROM testimonials ORDER BY id DESC").fetchall()

    return render_template(
        "admin_cms.html",
        settings=settings,
        news_list=news_list,
        testimonials_list=testimonials_list,
    )


# =====================================
# ADMIN PROJECTS CRUD
# =====================================

@app.route("/admin/projects", methods=["GET", "POST"])
def admin_projects():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        status = request.form.get("status", "Ongoing").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()
        amenities = request.form.get("amenities", "").strip()
        specifications = request.form.get("specifications", "").strip()
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        image_file = save_uploaded_file(request.files.get("image"), ALLOWED_IMAGE_EXTENSIONS)
        brochure_file = save_uploaded_file(request.files.get("brochure"), ALLOWED_PDF_EXTENSIONS)
        video_file = save_uploaded_file(request.files.get("video"), ALLOWED_VIDEO_EXTENSIONS)
        floorplan_file = save_uploaded_file(
            request.files.get("floorplan"),
            ALLOWED_IMAGE_EXTENSIONS | ALLOWED_PDF_EXTENSIONS,
        )

        if title and location:
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO projects
                    (title, status, location, description, amenities, specifications,
                     image_filename, brochure_filename, video_filename, floorplan_filename, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        title,
                        status,
                        location,
                        description,
                        amenities,
                        specifications,
                        image_file,
                        brochure_file,
                        video_file,
                        floorplan_file,
                        created_at,
                    ),
                )
                conn.commit()
            flash("Project added.", "success")
        else:
            flash("Title and location are required.", "error")

        return redirect(url_for("admin_projects"))

    with get_db() as conn:
        projects_list = conn.execute(
            "SELECT * FROM projects ORDER BY id DESC"
        ).fetchall()

    return render_template("admin_projects.html", projects=projects_list)


@app.route("/admin/projects/edit/<int:project_id>", methods=["POST"])
def edit_project(project_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        project = conn.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if not project:
            flash("Project not found.", "error")
            return redirect(url_for("admin_projects"))

        title = request.form.get("title", "").strip() or project["title"]
        status = request.form.get("status", "").strip() or project["status"]
        location = request.form.get("location", "").strip() or project["location"]
        description = request.form.get("description", "").strip()
        amenities = request.form.get("amenities", "").strip()
        specifications = request.form.get("specifications", "").strip()

        image_file = save_uploaded_file(request.files.get("image"), ALLOWED_IMAGE_EXTENSIONS)
        brochure_file = save_uploaded_file(request.files.get("brochure"), ALLOWED_PDF_EXTENSIONS)
        video_file = save_uploaded_file(request.files.get("video"), ALLOWED_VIDEO_EXTENSIONS)
        floorplan_file = save_uploaded_file(
            request.files.get("floorplan"),
            ALLOWED_IMAGE_EXTENSIONS | ALLOWED_PDF_EXTENSIONS,
        )

        if image_file:
            remove_uploaded_file(project["image_filename"])
        else:
            image_file = project["image_filename"]

        if brochure_file:
            remove_uploaded_file(project["brochure_filename"])
        else:
            brochure_file = project["brochure_filename"]

        if video_file:
            remove_uploaded_file(project["video_filename"])
        else:
            video_file = project["video_filename"]

        if floorplan_file:
            remove_uploaded_file(project["floorplan_filename"])
        else:
            floorplan_file = project["floorplan_filename"]

        conn.execute(
            """
            UPDATE projects
            SET title = ?, status = ?, location = ?, description = ?,
                amenities = ?, specifications = ?,
                image_filename = ?, brochure_filename = ?,
                video_filename = ?, floorplan_filename = ?
            WHERE id = ?
            """,
            (
                title,
                status,
                location,
                description,
                amenities,
                specifications,
                image_file,
                brochure_file,
                video_file,
                floorplan_file,
                project_id,
            ),
        )
        conn.commit()

    flash("Project updated.", "success")
    return redirect(url_for("admin_projects"))


@app.route("/admin/projects/delete/<int:project_id>", methods=["POST"])
def delete_project(project_id):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin_login"))

    with get_db() as conn:
        project = conn.execute(
            """
            SELECT image_filename, brochure_filename, video_filename, floorplan_filename
            FROM projects WHERE id = ?
            """,
            (project_id,),
        ).fetchone()
        if project:
            for fname in (
                project["image_filename"],
                project["brochure_filename"],
                project["video_filename"],
                project["floorplan_filename"],
            ):
                remove_uploaded_file(fname)
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()

    flash("Project deleted.", "success")
    return redirect(url_for("admin_projects"))


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


# =====================================
# PUBLIC PAGE ROUTES
# =====================================

@app.route("/")
@app.route("/home")
@app.route("/home.html")
def home():
    return render_template("home.html")


@app.route("/about")
@app.route("/about us.html")
def about():
    return render_template("about us.html")


@app.route("/projects")
@app.route("/projects.html")
def projects():
    with get_db() as conn:
        projects_list = conn.execute(
            "SELECT * FROM projects ORDER BY id DESC"
        ).fetchall()
    return render_template("projects.html", projects=projects_list)


@app.route("/project")
@app.route("/project/<int:project_id>")
def project_details(project_id=None):
    project = None
    if project_id is not None:
        with get_db() as conn:
            project = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
    return render_template("complete_project.html", project=project)


@app.route("/gallery")
@app.route("/gallery.html")
def gallery():
    return render_template("gallery.html")


@app.route("/news")
@app.route("/news.html")
def news():
    with get_db() as conn:
        news_posts = conn.execute(
            "SELECT * FROM news_posts ORDER BY id DESC"
        ).fetchall()
    return render_template("news.html", news_posts=news_posts)


@app.route("/careers")
@app.route("/careers.html")
def careers():
    return render_template("careers.html")


@app.route("/testimonials")
@app.route("/testimonials.html")
@app.route("/testimonals")
@app.route("/testimonals.html")
def testimonials():
    with get_db() as conn:
        testimonials_list = conn.execute(
            "SELECT * FROM testimonials ORDER BY id DESC"
        ).fetchall()
    return render_template("testimonals.html", testimonials=testimonials_list)


@app.route("/contact", methods=["GET", "POST"])
@app.route("/contact.html", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        # Honeypot field for basic spam filtering
        if request.form.get("website", "").strip():
            return render_template(
                "contact.html",
                success="Thank you! Your message has been received.",
            )

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        phone = request.form.get("phone", "").strip()
        message = request.form.get("message", "").strip()
        submitted_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if name and email and message:
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO enquiries (date, name, email, phone, message)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (submitted_at, name, email, phone, message),
                )
                settings = conn.execute(
                    "SELECT notify_email FROM site_settings WHERE id = 1"
                ).fetchone()
                conn.commit()

            notify_email = settings["notify_email"] if settings else ""
            send_enquiry_notification(notify_email, name, email, phone, message)

            return render_template(
                "contact.html",
                success="Thank you! Your message has been received.",
            )

        return render_template(
            "contact.html",
            error="Please fill in your name, email, and message.",
        )

    return render_template("contact.html")


# =====================================
# STATIC & UPLOADED ASSETS
# =====================================

@app.route("/style.css")
def stylesheet():
    return send_from_directory(BASE_DIR, "style.css")


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


# =====================================
# ENTRY POINT
# =====================================

if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "0").strip().lower() in {"1", "true", "yes"}
    app.run(host="0.0.0.0", debug=debug_mode, port=5000)