# 1. الترقيع الجوهري - يجب أن يكون في السطر الأول تماماً
import eventlet
eventlet.monkey_patch()

# 2. الاستدعاءات
from flask import Flask, render_template, request, jsonify, send_file
from flask_socketio import SocketIO, join_room, emit, leave_room as flask_leave_room
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text, func
from apscheduler.schedulers.background import BackgroundScheduler
from werkzeug.security import generate_password_hash, check_password_hash
import pytz
import os
import re
import json
import time
import secrets
import subprocess
import io
from datetime import datetime

app = Flask(__name__)
app.config['SECRET_KEY'] = 'anas_chat_437_ultra'

# المسار المطلق لضمان عمل المجلدات في Hugging Face
app.config['UPLOAD_FOLDER'] = os.path.join(app.root_path, 'static', 'uploads')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# 3. إعدادات قاعدة البيانات
db_url = os.environ.get('DATABASE_URL', 'sqlite:///anas_chat_v14.db')
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
    "pool_timeout": 20
}

db = SQLAlchemy(app)

# 4. إعدادات SocketIO
socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode='eventlet',
    max_http_buffer_size=50 * 1024 * 1024
)

# كلمة سر الأدمن
ADMIN_PASSWORD = "anas_anas_anas_anas_anas"
SYSTEM_NAME = "⚙️ النظام"
RESERVED_NAMES = {"admin", "administrator", "system", "ادمن", "الادمن", "الأدمن", "النظام"}


# ========================== الجداول ==========================
class SiteSetting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    global_password = db.Column(db.String(100), default="anas2026")


class Room(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True)
    password = db.Column(db.String(50))


class User(db.Model):
    """حساب مستخدم (v8). كلمة السر تُحفظ مُشفّرة (hash) ولا تظهر لأحد حتى الأدمن."""
    __tablename__ = 'chat_user'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    gender = db.Column(db.String(10), default="male")      # male / female
    token = db.Column(db.String(80))
    created = db.Column(db.String(30))


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room = db.Column(db.String(50))
    username = db.Column(db.String(50))
    content = db.Column(db.String(2000))
    reply_to = db.Column(db.String(1000))
    file = db.Column(db.String(1000))
    file_type = db.Column(db.String(20))
    time = db.Column(db.String(20))
    reactions = db.Column(db.String(2000), default="{}")
    is_uploaded = db.Column(db.Boolean, default=False)
    gender = db.Column(db.String(10))                              # v8
    delivered_to = db.Column(db.String(1000), default="[]")        # v8 (وصلت)
    read_by = db.Column(db.String(1000), default="[]")             # v8 (شوهدت)


class FileStorage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), unique=True)
    data = db.Column(db.LargeBinary)


class BannedDevice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.String(150), unique=True)


class BannedIP(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ip_address = db.Column(db.String(100), unique=True)


class VisitorLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50))
    ip_address = db.Column(db.String(100))
    device_id = db.Column(db.String(150))
    room_name = db.Column(db.String(50))
    last_visit = db.Column(db.String(50))


# ========================================================
# 5. بناء وتحديث قاعدة البيانات بأمان تام
# ========================================================
with app.app_context():
    db.create_all()
    for stmt in (
        'ALTER TABLE message ADD COLUMN is_uploaded BOOLEAN DEFAULT FALSE;',
        "ALTER TABLE message ADD COLUMN gender VARCHAR(10);",
        "ALTER TABLE message ADD COLUMN delivered_to VARCHAR(1000) DEFAULT '[]';",
        "ALTER TABLE message ADD COLUMN read_by VARCHAR(1000) DEFAULT '[]';",
    ):
        try:
            db.session.execute(text(stmt))
            db.session.commit()
        except Exception:
            db.session.rollback()

    configs = SiteSetting.query.order_by(SiteSetting.id.asc()).all()
    if not configs:
        db.session.add(SiteSetting(global_password="anas2026"))
        db.session.commit()
    elif len(configs) > 1:
        for c in configs[1:]:
            db.session.delete(c)
        db.session.commit()


# ========================== رفع الملفات إلى Neon ==========================
def store_file_in_db(filename):
    """يحفظ نسخة من الملف المحلي داخل قاعدة البيانات (لا يحذف الملف المحلي)."""
    local_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if not os.path.exists(local_path):
        return False
    if FileStorage.query.filter_by(filename=filename).first():
        return True
    with open(local_path, 'rb') as f:
        db.session.add(FileStorage(filename=filename, data=f.read()))
    db.session.commit()
    return True


def save_files_to_neon():
    pending_messages = Message.query.filter(Message.file != None, Message.is_uploaded == False).all()
    for msg in pending_messages:
        if not msg.file:
            continue
        filename = msg.file.split('/')[-1]
        local_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)

        if os.path.exists(local_path):
            try:
                with open(local_path, 'rb') as f:
                    file_data = f.read()

                existing_file = FileStorage.query.filter_by(filename=filename).first()
                if not existing_file:
                    db.session.add(FileStorage(filename=filename, data=file_data))

                msg.is_uploaded = True
                db.session.commit()
                os.remove(local_path)
                print(f"تم رفع الملف بنجاح إلى Neon: {filename}")
            except Exception as e:
                db.session.rollback()
                print(f"فشل في رفع الملف {filename}: {e}")


def task_at_23_gmt():
    with app.app_context():
        try:
            save_files_to_neon()
            old_messages = Message.query.order_by(Message.id.desc()).offset(500).all()
            for msg in old_messages:
                if msg.file and msg.is_uploaded:
                    filename = msg.file.split('/')[-1]
                    file_record = FileStorage.query.filter_by(filename=filename).first()
                    if file_record:
                        db.session.delete(file_record)
                db.session.delete(msg)
            db.session.commit()
            print("[23:00 GMT] تم حفظ الملفات وتنظيف الرسائل (تم الإبقاء على 500 رسالة).")
        except Exception as e:
            db.session.rollback()
            print(f"[23:00 GMT] حدث خطأ: {e}")


def task_at_03_gmt():
    with app.app_context():
        try:
            save_files_to_neon()
            db.session.commit()
            print("[03:00 GMT] تم حفظ الملفات الجديدة المتراكمة بنجاح (بدون حذف أي رسائل).")
        except Exception as e:
            db.session.rollback()
            print(f"[03:00 GMT] حدث خطأ: {e}")


scheduler = BackgroundScheduler(daemon=True)
scheduler.add_job(func=task_at_23_gmt, trigger='cron', hour=23, minute=0, timezone=pytz.utc)
scheduler.add_job(func=task_at_03_gmt, trigger='cron', hour=3, minute=0, timezone=pytz.utc)
scheduler.start()


def get_site_setting():
    return SiteSetting.query.order_by(SiteSetting.id.asc()).first()


# الهياكل المؤقتة في الذاكرة الحية
active_sessions = {}
offline_history = {}
admin_watchers = {}      # sid -> room (مراقبة الأدمن الخفية)


def get_ip():
    return request.headers.get('X-Forwarded-For', request.remote_addr).split(',')[0].strip()


def safe_filename(name):
    """يمنع الخروج من مجلد الرفع (path traversal) مع إبقاء الأسماء العربية."""
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = re.sub(r'[\x00-\x1f"\'<>|?*:]', '_', name)
    return name[:200] or "file"


def compress_video(input_path):
    output_path = input_path + "_compressed.mp4"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", input_path, "-vcodec", "libx264", "-crf", "28",
             "-preset", "fast", "-acodec", "aac", "-f", "mp4", output_path],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if os.path.exists(output_path) and os.path.getsize(output_path) < os.path.getsize(input_path):
            os.remove(input_path)
            os.rename(output_path, input_path)
    except Exception as e:
        print("فشل ضغط الفيديو، سيتم إرساله بالحجم الأصلي كبديل آمن:", e)
        if os.path.exists(output_path):
            os.remove(output_path)


# ========================== أدوات الحسابات ==========================
_auth_fail = {}   # ip -> [timestamps]


def too_many_attempts(ip):
    now = time.time()
    lst = [t for t in _auth_fail.get(ip, []) if now - t < 300]
    _auth_fail[ip] = lst
    return len(lst) >= 12


def note_fail(ip):
    _auth_fail.setdefault(ip, []).append(time.time())


def find_user(username):
    username = (username or "").strip()
    if not username:
        return None
    return User.query.filter(func.lower(User.username) == username.lower()).first()


def auth_user(username, token):
    u = find_user(username)
    if u and u.token and token and secrets.compare_digest(str(u.token), str(token)):
        return u
    return None


def valid_username(name):
    if not (3 <= len(name) <= 20):
        return "اسم الحساب يجب أن يكون بين 3 و 20 حرفاً"
    if not re.match(r'^[\w\.\- ]+$', name) or '  ' in name:
        return "اسم الحساب يقبل حروفاً وأرقاماً ونقطة وشرطة فقط"
    if name.lower() in RESERVED_NAMES or "النظام" in name:
        return "هذا الاسم محجوز"
    return None


def user_payload(u):
    return {"status": "success", "username": u.username, "gender": u.gender, "token": u.token}


def device_is_banned(dev_id):
    return bool(dev_id) and BannedDevice.query.filter_by(device_id=dev_id).first() is not None


# ========================== أدوات الرسائل ==========================
def _loads(s, default=None):
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else (default if default is not None else [])
    except Exception:
        return default if default is not None else []


def status_of(m):
    if _loads(m.read_by):
        return "read"
    if _loads(m.delivered_to):
        return "delivered"
    return "sent"


def gender_map(messages):
    names = {m.username for m in messages if not m.gender and m.username}
    if not names:
        return {}
    users = User.query.filter(User.username.in_(list(names))).all()
    return {u.username: u.gender for u in users}


def serialize(m, gmap=None):
    gmap = gmap or {}
    return {
        "id": m.id, "username": m.username,
        "gender": m.gender or gmap.get(m.username, "male"),
        "msg": m.content, "reply_to": m.reply_to,
        "file": m.file, "file_type": m.file_type,
        "time": m.time, "reactions": m.reactions,
        "status": status_of(m), "readers": _loads(m.read_by)
    }


def serialize_list(messages):
    gmap = gender_map(messages)
    return [serialize(m, gmap) for m in messages]


def online_names(room):
    return [s['user'] for s in active_sessions.values() if s['room'] == room]


# ========================== مسارات الويب ==========================
@app.before_request
def check_global_ip_ban():
    if request.endpoint and request.endpoint.startswith('static'):
        return
    if BannedIP.query.filter_by(ip_address=get_ip()).first():
        return "<h1>أنت محظور نهائياً من دخول هذا الموقع.</h1>", 403


@app.route('/admin_gate')
def admin_gate():
    p = request.args.get('pass')
    if p == ADMIN_PASSWORD:
        online = [v for v in active_sessions.values()]
        banned_devs = BannedDevice.query.all()
        banned_ips = BannedIP.query.all()
        history = VisitorLog.query.order_by(VisitorLog.id.desc()).all()
        rooms = Room.query.all()
        online_users = {s['user'] for s in active_sessions.values()}
        # لا تُرسل كلمات السر أبداً إلى الأدمن: الاسم والجنس وتاريخ الإنشاء فقط
        users = [{"id": u.id, "username": u.username, "gender": u.gender,
                  "created": u.created or "-", "online": u.username in online_users}
                 for u in User.query.order_by(User.id.desc()).all()]

        config = get_site_setting()
        global_pass = config.global_password if config else "anas2026"

        return render_template('admin.html', online=online, banned_devs=banned_devs, banned_ips=banned_ips,
                               history=history, rooms=rooms, global_pass=global_pass, users=users)
    return "خطأ في كلمة السر", 401


@app.route('/api/check_global_pass', methods=['POST'])
def check_global_pass():
    data = request.json or {}
    config = get_site_setting()
    current_pass = config.global_password if config else "anas2026"
    if data.get('password') == current_pass:
        return jsonify({"status": "success"})
    return jsonify({"status": "wrong"}), 401


# ---------- الحسابات ----------
@app.route('/api/register', methods=['POST'])
def api_register():
    data = request.json or {}
    ip = get_ip()
    if too_many_attempts(ip):
        return jsonify({"status": "error", "msg": "محاولات كثيرة، انتظر قليلاً ثم أعد المحاولة"}), 429
    if device_is_banned(data.get('device_id')):
        return jsonify({"status": "banned", "msg": "أنت محظور"}), 403

    username = re.sub(r'\s+', ' ', (data.get('username') or '').strip())
    password = data.get('password') or ''
    gender = data.get('gender')

    err = valid_username(username)
    if err:
        return jsonify({"status": "error", "msg": err}), 400
    if not (4 <= len(password) <= 64):
        return jsonify({"status": "error", "msg": "كلمة السر يجب أن تكون بين 4 و 64 حرفاً"}), 400
    if gender not in ('male', 'female'):
        return jsonify({"status": "error", "msg": "اختر الجنس (ذكر / أنثى)"}), 400
    if find_user(username):
        note_fail(ip)
        return jsonify({"status": "error", "msg": "اسم الحساب مستخدم مسبقاً"}), 409

    u = User(username=username, password_hash=generate_password_hash(password), gender=gender,
             token=secrets.token_hex(24), created=datetime.now().strftime("%Y-%m-%d %H:%M"))
    db.session.add(u)
    db.session.commit()
    return jsonify(user_payload(u))


@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.json or {}
    ip = get_ip()
    if too_many_attempts(ip):
        return jsonify({"status": "error", "msg": "محاولات كثيرة، انتظر قليلاً ثم أعد المحاولة"}), 429
    if device_is_banned(data.get('device_id')):
        return jsonify({"status": "banned", "msg": "أنت محظور"}), 403

    u = find_user(data.get('username'))
    if not u or not check_password_hash(u.password_hash, data.get('password') or ''):
        note_fail(ip)
        return jsonify({"status": "error", "msg": "اسم الحساب أو كلمة السر غير صحيحة"}), 401
    if not u.token:
        u.token = secrets.token_hex(24)
        db.session.commit()
    return jsonify(user_payload(u))


@app.route('/api/me', methods=['POST'])
def api_me():
    data = request.json or {}
    u = auth_user(data.get('username'), data.get('token'))
    if not u:
        return jsonify({"status": "invalid"}), 401
    return jsonify(user_payload(u))


# ---------- الأدمن ----------
@app.route('/api/admin/update_global_pass', methods=['POST'])
def admin_update_global_pass():
    data = request.json or {}
    if data.get('pass') == ADMIN_PASSWORD:
        new_pass = (data.get('new_global_pass') or '').strip()
        if not new_pass:
            return jsonify({"status": "error", "msg": "كلمة السر فارغة"}), 400
        config = get_site_setting()
        config.global_password = new_pass
        db.session.commit()
        return jsonify({"status": "success"})
    return jsonify({"status": "unauthorized"}), 401


@app.route('/api/admin/delete_room', methods=['POST'])
def admin_delete_room():
    data = request.json or {}
    if data.get('pass') == ADMIN_PASSWORD:
        room = Room.query.get(data.get('room_id'))
        if room:
            Message.query.filter_by(room=room.name).delete()
            db.session.delete(room)
            db.session.commit()
            return jsonify({"status": "success"})
    return jsonify({"status": "unauthorized"}), 401


@app.route('/api/admin/delete_user', methods=['POST'])
def admin_delete_user():
    """حذف حساب مستخدم: يُطرد فوراً من الغرف ويُلغى تسجيل دخوله."""
    data = request.json or {}
    if data.get('pass') != ADMIN_PASSWORD:
        return jsonify({"status": "unauthorized"}), 401
    u = User.query.get(data.get('user_id'))
    if not u:
        return jsonify({"status": "error", "msg": "الحساب غير موجود"}), 404
    name = u.username
    db.session.delete(u)
    db.session.commit()
    rooms_touched = set()
    for sid, s in list(active_sessions.items()):
        if s['user'] == name:
            rooms_touched.add(s['room'])
            active_sessions.pop(sid, None)
            socketio.emit('account_deleted', {}, to=sid)
    for room in rooms_touched:
        socketio.emit('update_users', {'users': online_names(room)}, to=room)
    return jsonify({"status": "success"})


@app.route('/api/admin/delete_log', methods=['POST'])
def admin_delete_log():
    data = request.json or {}
    if data.get('pass') == ADMIN_PASSWORD:
        log_id = data.get('log_id')
        if log_id == "all":
            VisitorLog.query.delete()
            offline_history.clear()
            for r in Room.query.all():
                socketio.emit('offline_history_update', {}, to=r.name)
        else:
            log = VisitorLog.query.get(log_id)
            if log:
                if log.room_name in offline_history and log.username in offline_history[log.room_name]:
                    del offline_history[log.room_name][log.username]
                    socketio.emit('offline_history_update', offline_history[log.room_name], to=log.room_name)
                db.session.delete(log)
        db.session.commit()
        return jsonify({"status": "success"})
    return jsonify({"status": "unauthorized"}), 401


@app.route('/api/ban', methods=['POST'])
def api_ban():
    data = request.json or {}
    if data.get('pass') == ADMIN_PASSWORD:
        dev_id = data.get('device_id')
        ip = data.get('ip')
        if dev_id and not BannedDevice.query.filter_by(device_id=dev_id).first():
            db.session.add(BannedDevice(device_id=dev_id))
        if ip and not BannedIP.query.filter_by(ip_address=ip).first():
            db.session.add(BannedIP(ip_address=ip))
        db.session.commit()
        for sid, session in list(active_sessions.items()):
            if (dev_id and session['device_id'] == dev_id) or (ip and session['ip'] == ip):
                socketio.emit('kick_banned', {}, to=sid)
        return jsonify({"status": "success"})
    return jsonify({"status": "unauthorized"}), 401


@app.route('/api/unban', methods=['POST'])
def api_unban():
    data = request.json or {}
    if data.get('pass') == ADMIN_PASSWORD:
        dev_id = data.get('device_id')
        ip = data.get('ip')
        if dev_id:
            ban_entry = BannedDevice.query.filter_by(device_id=dev_id).first()
            if ban_entry:
                db.session.delete(ban_entry)
        if ip:
            ban_entry = BannedIP.query.filter_by(ip_address=ip).first()
            if ban_entry:
                db.session.delete(ban_entry)
        db.session.commit()
        return jsonify({"status": "success"})
    return jsonify({"status": "unauthorized"}), 401


# ---------- الصفحة الرئيسية والغرف والملفات ----------
@app.route('/')
def home():
    return render_template('index.html')


@app.route('/create_room', methods=['POST'])
def create_room():
    data = request.json or {}
    if not auth_user(data.get('username'), data.get('token')):
        return jsonify({"msg": "سجّل الدخول أولاً"}), 401
    name = (data.get('name') or '').strip()
    if not name or not data.get('password'):
        return jsonify({"msg": "أدخل اسم الغرفة وكلمة سرها"})
    if Room.query.filter_by(name=name).first():
        return jsonify({"msg": "اسم الغرفة موجود مسبقاً!"})
    db.session.add(Room(name=name, password=data['password']))
    db.session.commit()
    return jsonify({"msg": "تم الإنشاء بنجاح ✅"})


@app.route('/upload_chunk', methods=['POST'])
def upload_chunk():
    file = request.files['chunk']
    fname = safe_filename(request.form['filename'])
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], fname)
    with open(filepath, "ab") as f:
        f.write(file.read())
    return jsonify({"status": "success"})


@app.route('/file/<path:filename>')
def serve_file(filename):
    filename = safe_filename(filename)
    db_file = FileStorage.query.filter_by(filename=filename).first()
    if db_file:
        return send_file(io.BytesIO(db_file.data), download_name=filename)

    local_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if os.path.exists(local_path):
        return send_file(local_path)

    return "File not found", 404


@app.route('/api/user-disconnect', methods=['POST'])
def api_user_disconnect():
    try:
        data = json.loads(request.data.decode('utf-8'))
        user = data.get('user')
        room = data.get('room')
        reason = data.get('reason', 'انقطاع النت / خروج مفاجئ')
        ts = data.get('time', datetime.now().strftime("%I:%M %p"))

        keys_to_delete = [sid for sid, s in active_sessions.items() if s['user'] == user and s['room'] == room]
        for sid in keys_to_delete:
            active_sessions.pop(sid, None)

        if room:
            # إذا بقي للمستخدم جهاز آخر داخل الغرفة فلا نعتبره خارجاً
            if user not in online_names(room):
                offline_history.setdefault(room, {})[user] = {'time': ts, 'reason': reason}
                socketio.emit('offline_history_update', offline_history[room], to=room)
            socketio.emit('update_users', {'users': online_names(room)}, to=room)
    except Exception:
        pass
    return jsonify({"status": "ok"})


# ========================== أحداث SocketIO ==========================
@socketio.on('join')
def on_join(data):
    dev_id = data.get('device_id')
    ip = get_ip()
    if BannedDevice.query.filter_by(device_id=dev_id).first() or BannedIP.query.filter_by(ip_address=ip).first():
        emit('join_status', 'banned')
        return

    user = auth_user(data.get('username'), data.get('token'))
    if not user:
        emit('join_status', 'auth')
        return

    room_name = (data.get('room') or '').strip()
    r = Room.query.filter_by(name=room_name, password=data.get('password')).first()
    if not r:
        emit('join_status', 'error')
        return

    join_room(room_name)
    active_sessions[request.sid] = {'user': user.username, 'room': room_name, 'ip': ip,
                                    'device_id': dev_id, 'gender': user.gender}

    log = VisitorLog.query.filter_by(device_id=dev_id, room_name=room_name).first()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    if not log:
        db.session.add(VisitorLog(username=user.username, ip_address=ip, device_id=dev_id,
                                  room_name=room_name, last_visit=now))
    else:
        log.username = user.username
        log.ip_address = ip
        log.last_visit = now
    db.session.commit()

    emit('join_status', 'success')

    if room_name in offline_history:
        offline_history[room_name].pop(user.username, None)
        emit('offline_history_update', offline_history[room_name], to=room_name)

    emit('update_users', {'users': online_names(room_name)}, to=room_name)

    recent_messages = Message.query.filter_by(room=room_name).order_by(Message.id.desc()).limit(150).all()
    emit('load_history', serialize_list(list(reversed(recent_messages))))


@socketio.on('request_more_messages')
def request_more_messages(data):
    room = data.get('room')
    oldest_id = data.get('oldest_id')
    s = active_sessions.get(request.sid)
    if not room or not oldest_id or not s or s['room'] != room:
        return
    older = Message.query.filter(Message.room == room, Message.id < oldest_id) \
        .order_by(Message.id.desc()).limit(150).all()
    emit('receive_more_messages', serialize_list(older), to=request.sid)


def _mark_left(room, user, reason):
    ts = datetime.now().strftime("%I:%M %p")
    if room:
        flask_leave_room(room)
        if user not in online_names(room):
            offline_history.setdefault(room, {})[user] = {'time': ts, 'reason': reason}
            socketio.emit('offline_history_update', offline_history[room], to=room)
        socketio.emit('update_users', {'users': online_names(room)}, to=room)


@socketio.on('leave_room')
def on_leave_room_client(data):
    s = active_sessions.pop(request.sid, None)
    if not s:
        return
    _mark_left(s['room'], s['user'], (data or {}).get('reason', 'خروج عادي'))


@socketio.on('disconnect')
def on_disconnect():
    admin_watchers.pop(request.sid, None)
    s = active_sessions.pop(request.sid, None)
    if s:
        room, user = s['room'], s['user']
        ts = datetime.now().strftime("%I:%M %p")
        if user not in online_names(room):
            offline_history.setdefault(room, {})[user] = {'time': ts, 'reason': "انقطاع الاتصال"}
            socketio.emit('offline_history_update', offline_history[room], to=room)
        socketio.emit('update_users', {'users': online_names(room)}, to=room)
        socketio.emit('message', {
            "id": f"sys_leave_{request.sid}", "username": SYSTEM_NAME,
            "msg": f"لقد غادر/ت {user} الدردشة.",
            "reply_to": None, "file": None, "file_type": None,
            "time": ts, "reactions": "{}", "gender": "male", "status": "sent", "readers": []
        }, to=room)


@socketio.on('message')
def handle_msg(data):
    session_data = active_sessions.get(request.sid)
    if not session_data or BannedDevice.query.filter_by(device_id=session_data['device_id']).first() \
            or BannedIP.query.filter_by(ip_address=session_data['ip']).first():
        return

    # المرسل والغرفة يؤخذان من الجلسة (لا من الطلب) لمنع انتحال الأسماء
    username = session_data['user']
    room = session_data['room']
    gender = session_data.get('gender', 'male')
    content = (data.get('msg') or '')[:2000]

    ts = datetime.now().strftime("%I:%M %p")
    ft = None
    final_file_url = None

    if data.get('file'):
        fname = safe_filename(data['file'])
        ext = fname.split('.')[-1].lower()
        if ext in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
            ft = 'image'
        elif ext in ['mp4', 'webm', 'ogg', 'mov']:
            ft = 'video'
        elif ext in ['mp3', 'wav', 'weba', 'm4a']:
            ft = 'audio'
        else:
            ft = 'file'

        filepath = os.path.join(app.config['UPLOAD_FOLDER'], fname)
        if os.path.exists(filepath):
            if ft == 'video':
                compress_video(filepath)
            final_file_url = f"/file/{fname}"

    if not content.strip() and not final_file_url:
        return

    # الرد: إن كانت الرسالة الأصلية قد حُذفت قبل الإرسال نُبقي نسخة الرد (نص + صورة) ونضع علامة فقط
    reply = data.get('reply_to')
    if reply:
        try:
            r = json.loads(reply)
            rid = r.get('id')
            if rid is not None and str(rid).isdigit() and not Message.query.get(int(rid)):
                r['orig_deleted'] = True
            reply = json.dumps(r, ensure_ascii=False)
            if len(reply) > 1000:
                r['text'] = (r.get('text') or '')[:30]
                reply = json.dumps(r, ensure_ascii=False)[:1000]
        except Exception:
            reply = None

    new_m = Message(room=room, username=username, content=content, reply_to=reply,
                    file=final_file_url, file_type=ft, time=ts, reactions="{}",
                    is_uploaded=False, gender=gender, delivered_to="[]", read_by="[]")
    db.session.add(new_m)
    db.session.commit()

    emit('message', serialize(new_m), to=room)


@socketio.on('delete_message')
def delete_msg(data):
    m = Message.query.get(data.get('id'))
    session_data = active_sessions.get(request.sid)
    if m and session_data and m.username == session_data['user']:
        room = m.room
        msg_id_str = str(m.id)

        # نحفظ الصورة/الملف في قاعدة البيانات قبل الحذف كي تبقى صالحة لأي رد معلّق عند الطرف الآخر
        if m.file:
            try:
                store_file_in_db(m.file.split('/')[-1])
            except Exception:
                db.session.rollback()

        # الردود المرسلة سابقاً على هذه الرسالة تتحول إلى "رسالة محذوفة"
        for msg in Message.query.filter_by(room=room).filter(Message.reply_to != None).all():
            try:
                r_data = json.loads(msg.reply_to)
                if str(r_data.get('id')) == msg_id_str:
                    r_data['deleted'] = True
                    r_data['text'] = "رسالة محذوفة"
                    r_data['file'] = None
                    msg.reply_to = json.dumps(r_data, ensure_ascii=False)
            except Exception:
                pass

        db.session.delete(m)
        db.session.commit()

        emit('message_deleted', {'id': data['id']}, to=room)

        recent = Message.query.filter_by(room=room).order_by(Message.id.desc()).limit(150).all()
        emit('reload_history_chunk', serialize_list(list(reversed(recent))), to=room)


# ---------- وصلت / شوهدت ----------
def _ack(kind, ids):
    s = active_sessions.get(request.sid)
    if not s or not isinstance(ids, list):
        return
    user, room = s['user'], s['room']
    clean = [int(i) for i in ids[:300] if str(i).isdigit()]
    if not clean:
        return
    msgs = Message.query.filter(Message.id.in_(clean), Message.room == room, Message.username != user).all()
    updates = []
    for m in msgs:
        delivered, readers = _loads(m.delivered_to), _loads(m.read_by)
        changed = False
        if user not in delivered:
            delivered.append(user)
            changed = True
        if kind == 'read' and user not in readers:
            readers.append(user)
            changed = True
        if changed:
            m.delivered_to = json.dumps(delivered)
            m.read_by = json.dumps(readers)
            updates.append({"id": m.id, "status": status_of(m), "readers": readers})
    if updates:
        db.session.commit()
        emit('status_update', updates, to=room)


@socketio.on('ack_delivered')
def ack_delivered(data):
    _ack('delivered', (data or {}).get('ids'))


@socketio.on('ack_read')
def ack_read(data):
    _ack('read', (data or {}).get('ids'))


# ---------- التفاعلات (ردود الإيموجي) ----------
@socketio.on('send_reaction')
def handle_reaction(data):
    session_data = active_sessions.get(request.sid)
    if not session_data:
        return
    msg_id = data.get('msg_id')
    emoji = str(data.get('emoji') or '')[:32]
    if not emoji:
        return
    username = session_data['user']
    m = Message.query.get(msg_id)
    if m and m.room == session_data['room']:
        try:
            rx = json.loads(m.reactions or "{}")
        except Exception:
            rx = {}

        if emoji not in rx:
            rx[emoji] = []
        if username in rx[emoji]:
            rx[emoji].remove(username)
            if not rx[emoji]:
                del rx[emoji]
        else:
            rx[emoji].append(username)

        m.reactions = json.dumps(rx, ensure_ascii=False)
        db.session.commit()
        emit('update_reaction', {'msg_id': msg_id, 'reactions': rx}, to=m.room)


# ---------- مراقبة الأدمن الخفية للغرفة ----------
@socketio.on('admin_watch')
def admin_watch(data):
    """الأدمن يشاهد الغرفة مباشرة دون حساب ودون أن يظهر في قائمة المتواجدين."""
    if (data or {}).get('pass') != ADMIN_PASSWORD:
        emit('watch_error', 'unauthorized')
        return
    room = (data.get('room') or '').strip()
    if not Room.query.filter_by(name=room).first():
        emit('watch_error', 'الغرفة غير موجودة')
        return
    old = admin_watchers.pop(request.sid, None)
    if old:
        flask_leave_room(old)
    join_room(room)                       # يستقبل الأحداث فقط، ولا يُضاف إلى active_sessions
    admin_watchers[request.sid] = room
    recent = Message.query.filter_by(room=room).order_by(Message.id.desc()).limit(100).all()
    emit('watch_history', {'room': room, 'messages': serialize_list(list(reversed(recent))),
                           'users': online_names(room)})


@socketio.on('admin_unwatch')
def admin_unwatch(data=None):
    room = admin_watchers.pop(request.sid, None)
    if room:
        flask_leave_room(room)


if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=7860)
