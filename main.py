import os
import re
import json
import time
import uuid
import shutil
import sqlite3
import zipfile
import secrets
from pathlib import Path, PurePosixPath
from functools import wraps
from flask import (
    Flask, request, redirect, url_for, session, flash,
    render_template_string, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(os.environ.get("PHARAOH_DATA_DIR", "./pharaoh_data")).resolve()
PROJECTS_DIR = BASE_DIR / "projects"
DB_PATH = BASE_DIR / "hosting.sqlite3"
BASE_DIR.mkdir(parents=True, exist_ok=True)
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

APP = Flask(__name__)
# مفتاح ثابت عشان الجلسة متضيعش
APP.secret_key = os.environ.get("SECRET_KEY", "pharaoh_secret_key_12345")
APP.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

CSS = """
:root{color-scheme:dark;--bg:#0b1020;--panel:#141d33;--line:#293653;--muted:#9aa9c4;--gold:#e8b85d;--green:#4bd39a}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(135deg,#0b1020,#101a2e);color:#edf2ff;font-family:Tahoma,Arial,sans-serif}
.wrap{max-width:1050px;margin:32px auto;padding:0 16px}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
h1{font-size:25px;margin:0;color:var(--gold)}h2{font-size:19px;margin-top:0}.muted{color:var(--muted);font-size:13px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px;margin:16px 0;box-shadow:0 10px 30px #0003}
input,button{font:inherit;border-radius:10px;padding:11px;border:1px solid var(--line)}
input{width:100%;background:#0c1427;color:white;margin:6px 0 12px}
button,.btn{background:#b78335;color:#101522;border:0;font-weight:bold;cursor:pointer;text-decoration:none;display:inline-block;padding:10px 14px;border-radius:10px}
.btn.secondary,button.secondary{background:#273653;color:#edf2ff}.btn.danger,button.danger{background:#8d3543;color:white}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.row form{display:inline}
.flash{padding:10px 13px;border-radius:10px;background:#293653;margin:10px 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#070c17;border:1px solid var(--line);padding:14px;border-radius:10px;max-height:520px;overflow:auto;color:#cce3d5}
a{color:#f2c879}.status{font-weight:bold;color:var(--green)}.warning{color:#ffd27a}
small{color:var(--muted)}label{font-size:13px;color:#c8d3e8}
"""

PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PHARAOH HOSTING</title>
<style>""" + CSS + """</style></head><body><div class="wrap">
<div class="top"><div><h1>𓂀 PHARAOH HOSTING</h1><div class="muted">منصة إدارة واستضافة مشاريع Python وJavaScript</div></div>
<div class="row">{% if user %}<span>أهلاً {{user}}</span><a class="btn secondary" href="{{url_for('logout')}}">خروج</a>{% endif %}</div></div>
{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="flash">{{m}}</div>{% endfor %}{% endwith %}
{{body|safe}}
</div></body></html>"""

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, created_at INTEGER NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS projects(
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL,
            folder TEXT NOT NULL, kind TEXT NOT NULL, entry TEXT NOT NULL,
            created_at INTEGER NOT NULL)""")

init_db()

def current_user():
    uid = session.get("uid")
    if not uid: return None
    with db() as con:
        return con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not current_user(): return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped

def safe_extract_zip(file_storage, destination):
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(file_storage.stream) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or not path.parts:
                raise ValueError("ملف ZIP يحتوي على مسار غير آمن.")
            target = destination.joinpath(*path.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)

def find_project_root(folder):
    candidates = [folder]
    children = [p for p in folder.iterdir() if p.is_dir()]
    if not [p for p in folder.iterdir() if p.is_file()] and len(children) == 1:
        candidates.insert(0, children[0])
    for root in candidates:
        for entry in ("main.py", "bot.py"):
            if (root / entry).is_file(): return root, "python", entry
        for entry in ("main.js", "index.js", "bot.js"):
            if (root / entry).is_file(): return root, "node", entry
    raise ValueError("لم أجد main.py أو bot.py أو ملف JS للتشغيل.")

def project_row(project_id, user_id=None):
    with db() as con:
        if user_id is None:
            return con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return con.execute("SELECT * FROM projects WHERE id=? AND user_id=?", (project_id, user_id)).fetchone()

def owned_project(project_id):
    user = current_user()
    p = project_row(project_id, user["id"])
    if not p: abort(404)
    return p

@app.route("/")
def index():
    user = current_user()
    if not user: return redirect(url_for("login"))
    with db() as con:
        projects = con.execute("SELECT * FROM projects WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
    cards = ""
    for p in projects:
        cards += f"""
        <div class="panel"><h2>{p['name']}</h2>
        <div class="muted">النوع: {p['kind']} • الملف: {p['entry']}</div>
        <p class="warning">⚠️ التشغيل الفعلي للبوت محتاج سيرفر VPS أو Docker (الخطة المجانية بتسمح بالرفع والفحص بس).</p>
        <div class="row">
        <a class="btn" href="{url_for('logs', project_id=p['id'])}">عرض الملفات والفحص</a>
        <form method="post" action="{url_for('delete', project_id=p['id'])}" onsubmit="return confirm('حذف المشروع؟')"><button class="danger">حذف</button></form>
        </div></div>"""
    body = f"""
    <div class="panel"><h2>لوحة التحكم</h2>
    <p class="muted">ارفع ZIP يحتوي على مشروعك. الحد الأقصى 50MB.</p>
    <form method="post" action="{url_for('upload')}" enctype="multipart/form-data">
    <label>اسم المشروع</label><input name="name" maxlength="60" required placeholder="مثال: بوت التيليجرام">
    <label>ملف ZIP</label><input type="file" name="archive" accept=".zip" required>
    <button>رفع المشروع وفحصه</button></form>
    </div><h2>مشاريعي</h2>{cards or '<div class="panel muted">لسه مفيش مشاريع. ارفع أول ZIP.</div>'}
    """
    return render_template_string(PAGE, user=user["username"], body=body)

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if len(username) < 3 or len(password) < 5:
            flash("اسم المستخدم 3 حروف وكلمة المرور 5 حروف على الأقل.")
        else:
            try:
                with db() as con:
                    con.execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                                (username, generate_password_hash(password), int(time.time())))
                flash("تم إنشاء الحساب. سجل دخولك.")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("اسم المستخدم موجود بالفعل.")
    body = f"""<div class="panel"><h2>إنشاء حساب</h2><form method="post">
    <label>اسم المستخدم</label><input name="username" required>
    <label>كلمة المرور</label><input type="password" name="password" required>
    <button>إنشاء الحساب</button></form><a href="{url_for('login')}">عندي حساب</a></div>"""
    return render_template_string(PAGE, user=None, body=body)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["uid"] = user["id"]
            return redirect(url_for("index"))
        flash("بيانات الدخول غلط.")
    body = f"""<div class="panel"><h2>تسجيل الدخول</h2><form method="post">
    <label>اسم المستخدم</label><input name="username" required>
    <label>كلمة المرور</label><input type="password" name="password" required>
    <button>دخول</button></form><a href="{url_for('register')}">إنشاء حساب جديد</a></div>"""
    return render_template_string(PAGE, user=None, body=body)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/upload", methods=["POST"])
@login_required
def upload():
    user = current_user()
    archive = request.files.get("archive")
    name = secure_filename(request.form.get("name", "project"))[:60] or "project"
    if not archive or not archive.filename.lower().endswith(".zip"):
        flash("ارفع ملف ZIP صحيح.")
        return redirect(url_for("index"))
    project_id = uuid.uuid4().hex
    project_dir = PROJECTS_DIR / str(user["id"]) / project_id
    temp_dir = project_dir / "extracted"
    try:
        project_dir.mkdir(parents=True, exist_ok=False)
        safe_extract_zip(archive, temp_dir)
        root, kind, entry = find_project_root(temp_dir)
        with db() as con:
            con.execute("INSERT INTO projects(id,user_id,name,folder,kind,entry,created_at) VALUES(?,?,?,?,?,?,?)",
                (project_id, user["id"], name, str(root.resolve()), kind, entry, int(time.time())))
        flash("تم رفع المشروع وفحصه بنجاح! (تقدر تشوف الملفات من زر العرض).")
    except Exception as exc:
        shutil.rmtree(project_dir, ignore_errors=True)
        flash("فشل رفع المشروع: " + str(exc)[:400])
    return redirect(url_for("index"))

@app.route("/logs/<project_id>")
@login_required
def logs(project_id):
    p = owned_project(project_id)
    files = []
    try:
        for path in Path(p["folder"]).rglob("*"):
            if path.is_file():
                files.append(str(path.relative_to(Path(p["folder"]))))
    except Exception:
        pass
    file_list = "\n".join(files) if files else "المجلد فاضي."
    body = f"""<div class="panel"><h2>ملفات المشروع: {p['name']}</h2>
    <p class="muted">دي الملفات اللي اتفحصت واتفكت من الـ ZIP بنجاح.</p>
    <pre>{_html_escape(file_list)}</pre>
    <div class="row"><a class="btn secondary" href="{url_for('index')}">رجوع</a></div></div>"""
    return render_template_string(PAGE, user=current_user()["username"], body=body)

def _html_escape(value):
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#x27;"))

@app.route("/delete/<project_id>", methods=["POST"])
@login_required
def delete(project_id):
    p = owned_project(project_id)
    folder = Path(p["folder"]).resolve()
    user_root = (PROJECTS_DIR / str(current_user()["id"])).resolve()
    if user_root in folder.parents:
        shutil.rmtree(folder.parent if folder.name == "extracted" else folder, ignore_errors=True)
    with db() as con:
        con.execute("DELETE FROM projects WHERE id=? AND user_id=?", (project_id, current_user()["id"]))
    flash("تم حذف المشروع.")
    return redirect(url_for("index"))

@app.errorhandler(413)
def too_large(_):
    return "حجم الملف أكبر من الحد المسموح (50MB).", 413

if __name__ == "__main__":
    APP.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
