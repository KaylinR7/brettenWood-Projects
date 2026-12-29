import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime
from urllib.parse import quote as urlquote

import click
from dotenv import load_dotenv
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from content import DEFAULTS, SECTIONS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, '.env'))

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
DATA_DIR = os.path.join(BASE_DIR, 'data')
DATABASE = os.path.join(DATA_DIR, 'brettenwood.db')
IMAGES_DIR = os.path.join(BASE_DIR, 'static', 'images')
PORTFOLIO_IMG_DIR = os.path.join(IMAGES_DIR, 'portfolio')


def load_secret_key():
    """Use SECRET_KEY from the environment, or a random one kept in data/."""
    if os.environ.get('SECRET_KEY'):
        return os.environ['SECRET_KEY']
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, 'secret_key')
    try:
        with open(path, 'x', encoding='ascii') as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path, encoding='ascii') as f:
        return f.read().strip()


app = Flask(__name__)
app.secret_key = load_secret_key()
app.config.update(
    MAX_CONTENT_LENGTH=80 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE='Lax',
    # Set BW_HTTPS=1 on the live server so the login cookie is only sent over https
    SESSION_COOKIE_SECURE=os.environ.get('BW_HTTPS') == '1',
)
# Set BW_PROXY=1 when the host puts its own server in front of the site, so limits
# count each visitor instead of that server. Leave it off otherwise: visitors could
# then fake their address.
if os.environ.get('BW_PROXY') == '1':
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
def get_db():
    """Get a database connection for the current request (cached on g)."""
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row          # rows behave like dicts
    return g.db


@app.teardown_appcontext
def close_db(exc):
    """Close database connection at end of request."""
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    """Create missing tables and columns. Safe to run on every start."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DATABASE)
    # Not WAL: it breaks when the files are on network storage, as on some hosts
    conn.execute('PRAGMA journal_mode=DELETE')
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute('''
        CREATE TABLE IF NOT EXISTS reviews (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            name      TEXT    NOT NULL,
            email     TEXT,
            rating    INTEGER NOT NULL,
            title     TEXT,
            review    TEXT    NOT NULL,
            timestamp TEXT    NOT NULL
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS projects (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            description TEXT,
            category    TEXT DEFAULT 'residential',
            created_at  TEXT NOT NULL
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS project_images (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id  INTEGER NOT NULL,
            filename    TEXT NOT NULL,
            is_primary  BOOLEAN DEFAULT 0,
            FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS home_content (
            section TEXT PRIMARY KEY,
            content TEXT NOT NULL
        )
    ''')
    cur.execute('CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    cur.execute('CREATE TABLE IF NOT EXISTS attempts (kind TEXT NOT NULL, visitor TEXT NOT NULL, at REAL NOT NULL)')

    # Reviews wait for approval. Reviews from before this existed also start as pending.
    if 'approved' not in [r['name'] for r in cur.execute('PRAGMA table_info(reviews)')]:
        cur.execute('ALTER TABLE reviews ADD COLUMN approved INTEGER NOT NULL DEFAULT 0')

    # One-time move from the old portfolio_descriptions table. It must not repeat,
    # or projects deleted in the admin portal come back on the next start.
    has_legacy = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='portfolio_descriptions'").fetchone()
    done = cur.execute("SELECT 1 FROM app_meta WHERE key='legacy_portfolio_moved'").fetchone()
    if has_legacy and not done:
        for row in cur.execute('SELECT filename, title, description, category FROM portfolio_descriptions').fetchall():
            if cur.execute('SELECT 1 FROM project_images WHERE filename=?', (row['filename'],)).fetchone():
                continue
            cur.execute('INSERT INTO projects (title, description, category, created_at) VALUES (?, ?, ?, ?)',
                        (row['title'] or 'Untitled', row['description'] or '', row['category'],
                         datetime.now().isoformat()))
            cur.execute('INSERT INTO project_images (project_id, filename, is_primary) VALUES (?, ?, 1)',
                        (cur.lastrowid, row['filename']))
    if not done:
        cur.execute("INSERT OR IGNORE INTO app_meta (key, value) VALUES ('legacy_portfolio_moved', '1')")

    conn.commit()
    conn.close()


def get_meta(key):
    row = get_db().execute('SELECT value FROM app_meta WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else None


def set_meta(key, value):
    db = get_db()
    db.execute('INSERT INTO app_meta (key, value) VALUES (?, ?) '
               'ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))
    db.commit()


# ---------------------------------------------------------------------------
# Site content: values saved in the admin portal over the defaults in content.py
# ---------------------------------------------------------------------------
def load_content():
    if 'content' not in g:
        saved = {}
        for row in get_db().execute('SELECT section, content FROM home_content'):
            try:
                saved[row['section']] = json.loads(row['content'])
            except (json.JSONDecodeError, TypeError):
                app.logger.error('Unreadable saved content for section %s', row['section'])
        g.content = {}
        for key, default in DEFAULTS.items():
            value = saved.get(key, default)
            if isinstance(default, dict) and isinstance(value, dict):
                value = {**default, **value}   # keep defaults for fields added later
            g.content[key] = value
    return g.content


def save_content(section, data):
    db = get_db()
    db.execute('INSERT INTO home_content (section, content) VALUES (?, ?) '
               'ON CONFLICT(section) DO UPDATE SET content=excluded.content',
               (section, json.dumps(data, ensure_ascii=False)))
    db.commit()
    g.pop('content', None)


def phone_digits(number):
    """International digits for tel: and wa.me links (073 ... becomes 2773 ...)."""
    digits = re.sub(r'\D', '', number or '')
    return '27' + digits[1:] if digits.startswith('0') and not digits.startswith('00') else digits.lstrip('0')


def whatsapp_url(text=''):
    url = 'https://wa.me/' + phone_digits(load_content()['settings']['whatsapp'])
    return url + '?text=' + urlquote(text) if text else url


# ---------------------------------------------------------------------------
# Data access functions
# ---------------------------------------------------------------------------
def load_reviews(approved_only=True):
    """Return reviews as a list of dicts, newest first."""
    where = 'WHERE approved = 1' if approved_only else ''
    rows = get_db().execute(f'SELECT * FROM reviews {where} ORDER BY approved, timestamp DESC').fetchall()
    return [dict(r) for r in rows]


def average_rating():
    """Average of approved reviews, e.g. '4.8', or None when there are none."""
    avg = get_db().execute('SELECT AVG(rating) FROM reviews WHERE approved = 1').fetchone()[0]
    return f'{avg:.1f}' if avg else None


def load_projects(public=True):
    """Return projects with their images. The public site skips projects without a photo."""
    db = get_db()
    images = {}
    for r in db.execute('SELECT project_id, filename FROM project_images ORDER BY id'):
        if os.path.exists(os.path.join(PORTFOLIO_IMG_DIR, r['filename'])):
            images.setdefault(r['project_id'], []).append(
                {'url': f"images/portfolio/{r['filename']}", 'filename': r['filename']})
    projects = []
    for r in db.execute('SELECT id, title, description, category FROM projects ORDER BY id DESC'):
        imgs = images.get(r['id'], [])
        if imgs or not public:
            projects.append({**dict(r), 'images': imgs, 'primary_image': imgs[0] if imgs else None})
    return projects


# ---------------------------------------------------------------------------
# Image uploads
# ---------------------------------------------------------------------------
class UploadError(ValueError):
    pass


def image_extension(head):
    """Work out the image type from the file's first bytes, never from its name."""
    if head.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp'
    return None


def save_images(files, folder, prefix):
    """Check every file first, then save. Returns the new filenames."""
    checked = []
    for file in files:
        if not file or not file.filename:
            continue
        ext = image_extension(file.stream.read(16))
        file.stream.seek(0)
        if not ext:
            raise UploadError(f'"{file.filename}" is not a JPG, PNG or WebP photo. Nothing was saved.')
        checked.append((file, f'{prefix}_{uuid.uuid4().hex[:16]}{ext}'))
    target = os.path.join(IMAGES_DIR, folder)
    os.makedirs(target, exist_ok=True)
    for file, name in checked:
        file.save(os.path.join(target, name))
    return [name for _, name in checked]


# ---------------------------------------------------------------------------
# Admin login and form protection
# ---------------------------------------------------------------------------
MAX_FAILED_LOGINS = 8
LOCKOUT_SECONDS = 10 * 60
MAX_REVIEWS = 5                 # per visitor...
REVIEW_SECONDS = 60 * 60        # ...per hour
MAX_PENDING_REVIEWS = 100
VISITOR_POST_BYTES = 64 * 1024  # plenty for text; only the admin uploads photos


def attempts_left(kind, limit, seconds):
    """Kept in the database so every server process sees the same count."""
    db = get_db()
    db.execute('DELETE FROM attempts WHERE kind = ? AND at < ?', (kind, time.time() - seconds))
    db.commit()
    used = db.execute('SELECT COUNT(*) FROM attempts WHERE kind = ? AND visitor = ?',
                      (kind, request.remote_addr or '')).fetchone()[0]
    return used < limit


def add_attempt(kind):
    db = get_db()
    db.execute('INSERT INTO attempts (kind, visitor, at) VALUES (?, ?, ?)',
               (kind, request.remote_addr or '', time.time()))
    db.commit()


def clear_attempts(kind):
    db = get_db()
    db.execute('DELETE FROM attempts WHERE kind = ? AND visitor = ?', (kind, request.remote_addr or ''))
    db.commit()


def password_source():
    """The password set in the admin portal, else BW_ADMIN_PASSWORD, else None."""
    return get_meta('admin_password_hash') or os.environ.get('BW_ADMIN_PASSWORD') or None


def password_matches(password):
    stored = get_meta('admin_password_hash')
    if stored:
        return check_password_hash(stored, password)
    expected = os.environ.get('BW_ADMIN_PASSWORD')
    return bool(expected) and hmac.compare_digest(expected.encode(), password.encode())


def admin_token():
    """Tied to the current password, so changing it logs out every other device."""
    return hmac.new(app.secret_key.encode(), (password_source() or '').encode(), hashlib.sha256).hexdigest()


def is_admin():
    return bool(password_source()) and hmac.compare_digest(session.get('admin', ''), admin_token())


def csrf_token():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(24)
    return session['csrf']


# These only build a WhatsApp message and save nothing, so they need no token.
NO_CSRF = {'quote', 'submit_contact'}
PUBLIC_POSTS = NO_CSRF | {'submit_review', 'admin_portal'}


@app.before_request
def protect_posts():
    if request.method != 'POST' or request.endpoint is None:
        return None
    if not is_admin():
        request.max_content_length = VISITOR_POST_BYTES
    if request.endpoint not in NO_CSRF:
        sent = request.form.get('csrf_token', '')
        if not hmac.compare_digest(sent.encode(), session.get('csrf', '').encode()) or not sent:
            flash('That page was open too long. Please try again.', 'danger')
            return redirect(url_for('reviews' if request.endpoint == 'submit_review' else 'admin_portal'))
    if request.endpoint not in PUBLIC_POSTS and not is_admin():
        flash('Please log in first.', 'danger')
        return redirect(url_for('admin_portal'))
    return None


def csp_nonce():
    """Marks this page's own scripts. The browser refuses any other script."""
    if 'csp_nonce' not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


@app.after_request
def security_headers(response):
    if response.mimetype == 'text/html':
        response.headers['Content-Security-Policy'] = '; '.join([
            "default-src 'self'",
            f"script-src 'nonce-{csp_nonce()}'",
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com "
            'https://fonts.googleapis.com',
            "font-src 'self' https://cdnjs.cloudflare.com https://fonts.gstatic.com",
            "img-src 'self' data:",
            "object-src 'none'",
            "base-uri 'self'",
            "frame-ancestors 'self'"])
    if request.endpoint == 'admin_portal':
        response.headers['Cache-Control'] = 'no-store'
    if app.config['SESSION_COOKIE_SECURE']:
        response.headers['Strict-Transport-Security'] = 'max-age=2592000'   # 30 days
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    return response


@app.context_processor
def template_globals():
    content = load_content()
    return {
        'content': content,
        'site': content['settings'],
        'pages': content['pages'],
        'tel_url': 'tel:+' + phone_digits(content['settings']['phone']),
        'whatsapp_link': whatsapp_url(),
        'csrf_token': csrf_token,
        'csp_nonce': csp_nonce,
        'current_year': datetime.now().year,
    }


# ---------------------------------------------------------------------------
# Public pages
# ---------------------------------------------------------------------------
@app.route('/')
def home():
    rating = average_rating()
    stats = []
    for stat in load_content()['stats']:
        if '{rating}' in stat['value']:
            if not rating:
                continue
            stat = {**stat, 'value': stat['value'].replace('{rating}', rating + '★')}
        stats.append(stat)
    return render_template('home.html', stats=stats)


def visible_packages():
    return [p for p in load_content()['packages'] if p.get('visible')]


@app.route('/systems')
def systems():
    packages = visible_packages()
    capacities = list(dict.fromkeys(p['capacity'] for p in packages if p['capacity']))
    size_filter = request.args.get('size', 'all')
    if size_filter != 'all':
        packages = [p for p in packages if p['capacity'] == size_filter]
    return render_template('systems.html', systems=packages, capacities=capacities, size_filter=size_filter)


@app.route('/portfolio')
def portfolio():
    projects = load_projects()
    category_filter = request.args.get('category', 'all')
    if category_filter != 'all':
        projects = [p for p in projects if p['category'] == category_filter]
    return render_template('portfolio.html', projects=projects, category_filter=category_filter)


@app.route('/reviews')
def reviews():
    return render_template('reviews.html', reviews=load_reviews(), average=average_rating())


@app.route('/submit_review', methods=['POST'])
def submit_review():
    form = request.form
    name = form.get('name', '').strip()[:80]
    review_text = form.get('review', '').strip()[:2000]
    rating = form.get('rating', '').strip()

    errors = []
    if not name:
        errors.append('Name is required.')
    if rating not in ('1', '2', '3', '4', '5'):
        errors.append('A valid rating (1-5) is required.')
    if not review_text:
        errors.append('Review text is required.')
    if errors:
        for err in errors:
            flash(err, 'danger')
        return redirect(url_for('reviews'))

    db = get_db()
    pending = db.execute('SELECT COUNT(*) FROM reviews WHERE approved = 0').fetchone()[0]
    if pending >= MAX_PENDING_REVIEWS or not attempts_left('review', MAX_REVIEWS, REVIEW_SECONDS):
        flash('We cannot take more reviews right now. Please try again later.', 'danger')
        return redirect(url_for('reviews'))
    add_attempt('review')
    db.execute('INSERT INTO reviews (name, email, rating, title, review, timestamp, approved) '
               'VALUES (?, ?, ?, ?, ?, ?, 0)',
               (name, form.get('email', '').strip()[:120], int(rating),
                form.get('title', '').strip()[:120], review_text, datetime.now().isoformat()))
    db.commit()
    flash('Thank you for your review! It will appear here once we have checked it.', 'success')
    return redirect(url_for('reviews'))


# ---------------------------------------------------------------------------
# WhatsApp quotation and enquiry forms
# ---------------------------------------------------------------------------
def form_value(name, limit=200):
    # '*' is WhatsApp's bold marker, so typed ones would break the layout
    return request.form.get(name, '').strip().replace('*', '')[:limit]


def whatsapp_message(greeting, lines, note_label, note):
    text = greeting + '\n\n' + '\n'.join(f'*{label}:* {value}' for label, value in lines if value)
    return text + (f'\n\n*{note_label}:*\n{note}' if note else '')


@app.route('/quote', methods=['GET', 'POST'])
def quote():
    if request.method == 'POST':
        required = {'name': 'your name', 'phone': 'your phone number', 'suburb': 'your suburb'}
        missing = [label for key, label in required.items() if not form_value(key)]
        if not missing:
            return redirect(whatsapp_url(whatsapp_message(
                load_content()['quote']['greeting'],
                [('Package', form_value('package')), ('Similar to', form_value('project')),
                 ('Name', form_value('name')), ('Phone', form_value('phone')), ('Email', form_value('email')),
                 ('Suburb', form_value('suburb')), ('Area', form_value('area')),
                 ('Property', form_value('property')), ('When', form_value('timeframe'))],
                'Details', form_value('message', 1200))), code=303)
        flash('Please fill in ' + ', '.join(missing) + '.', 'danger')

    # One choice per package and tank brand, e.g. "2500L System – JoJo tank"
    options = []
    selected = request.form.get('package', '')
    for p in visible_packages():
        labels = [b['label'] for b in p['brands'] if b['label']] or ['']
        for i, label in enumerate(labels):
            text = p['name'] + (f' – {label} tank' if label else '')
            options.append(text)
            if not selected and p['id'] == request.args.get('system') and (
                    label == request.args.get('brand') or
                    (i == 0 and request.args.get('brand') not in labels)):
                selected = text
    project = request.form.get('project', '')
    if not project:
        project_id = request.args.get('project', type=int)   # None unless it is a number
        project = next((p['title'] for p in load_projects() if p['id'] == project_id), '')
    return render_template('quote.html', options=options, selected=selected, project=project)


@app.route('/contact')
def contact():
    return render_template('contact.html')


@app.route('/submit_contact', methods=['POST'])
def submit_contact():
    if not form_value('name') or not form_value('message'):
        flash('Please fill in your name and message.', 'danger')
        return redirect(url_for('contact'))
    return redirect(whatsapp_url(whatsapp_message(
        'Hi Brettenwood Projects, I have an enquiry.',
        [('Name', form_value('name')), ('Phone', form_value('phone')),
         ('Email', form_value('email')), ('Area', form_value('area'))],
        'Message', form_value('message', 1200))), code=303)


# ---------------------------------------------------------------------------
# Admin portal
# ---------------------------------------------------------------------------
def to_admin(tab):
    return redirect(url_for('admin_portal') + '#tab-' + tab)


@app.route('/bw-admin-portal', methods=['GET', 'POST'])
def admin_portal():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'login':
            if not attempts_left('login', MAX_FAILED_LOGINS, LOCKOUT_SECONDS):
                flash('Too many wrong passwords. Please wait 10 minutes.', 'danger')
            elif password_matches(request.form.get('password', '')):
                clear_attempts('login')
                session.clear()
                session['admin'] = admin_token()
                flash('Welcome back.', 'success')
            else:
                add_attempt('login')
                flash('Incorrect password.', 'danger')
        elif action == 'logout':
            session.clear()
            flash('Logged out.', 'success')
        return redirect(url_for('admin_portal'))

    if not is_admin():
        return render_template('admin.html', is_authenticated=False, no_password=not password_source())
    return render_template('admin.html', is_authenticated=True, sections=SECTIONS,
                           portfolio=load_projects(public=False), reviews=load_reviews(approved_only=False))


@app.route('/admin/password', methods=['POST'])
def change_password():
    new = request.form.get('new_password', '')
    if not password_matches(request.form.get('current_password', '')):
        flash('Your current password is not correct.', 'danger')
    elif len(new) < 10:
        flash('Please use at least 10 characters.', 'danger')
    elif new != request.form.get('confirm_password', ''):
        flash('The two new passwords do not match.', 'danger')
    else:
        set_meta('admin_password_hash', generate_password_hash(new))
        session['admin'] = admin_token()
        flash('Password changed. Other devices have been logged out.', 'success')
    return to_admin('password')


def read_field(field, name, current):
    """Read one admin form field according to its type in content.py."""
    if field['type'] == 'image':
        saved = save_images([request.files.get(name)], 'site', 'site')
        return f'images/site/{saved[0]}' if saved else current
    value = request.form.get(name, '').strip()
    if field['type'] == 'lines':
        return [line.strip() for line in value.splitlines() if line.strip()]
    if field['type'] == 'url' and value and not re.match(r'https?://', value, re.I):
        return 'https://' + value
    return value


@app.route('/admin/section/<key>', methods=['POST'])
def save_section(key):
    section = next((s for s in SECTIONS if s['key'] == key), None) or abort(404)
    current = load_content()[key]

    rows = None
    if 'columns' in section:
        names = [c['key'] for c in section['columns']]
        columns = [request.form.getlist('row_' + n) for n in names]
        rows = [dict(zip(names, (v.strip() for v in values))) for values in zip(*columns)]
        rows = [r for r in rows if any(v for k, v in r.items() if k != 'style')]
    try:
        if 'fields' in section:
            data = {f['key']: read_field(f, f['key'], current.get(f['key'], '')) for f in section['fields']}
            if rows is not None:
                data[section['items_key']] = rows
        else:
            data = rows
    except UploadError as e:
        flash(str(e), 'danger')
        return to_admin(key)
    if key == 'settings' and len(phone_digits(data['whatsapp'])) < 11:
        flash('That WhatsApp number looks too short. Nothing was saved.', 'danger')
        return to_admin(key)

    save_content(key, data)
    flash(f'{section["tab"]} saved.', 'success')
    return to_admin(key)


@app.route('/admin/package', methods=['POST'])
def save_package():
    form = request.form
    packages = list(load_content()['packages'])
    index = next((i for i, p in enumerate(packages) if p['id'] == form.get('id')), None)
    old = packages[index] if index is not None else {'id': uuid.uuid4().hex[:8], 'brands': []}

    name = form.get('name', '').strip()
    if not name:
        flash('A package needs a name.', 'danger')
        return to_admin('packages')
    try:
        brands = []
        for i in range(2):
            image = old['brands'][i]['image'] if i < len(old['brands']) else ''
            saved = save_images([request.files.get(f'brand{i}_image')], 'tanks', 'tank')
            brand = {k: form.get(f'brand{i}_{k}', '').strip() for k in ('label', 'tank_name', 'stand')}
            brand['image'] = f'images/tanks/{saved[0]}' if saved else image
            if brand['label'] or brand['tank_name']:
                brands.append(brand)
    except UploadError as e:
        flash(str(e), 'danger')
        return to_admin('packages')

    package = {'id': old['id'], 'name': name, 'visible': form.get('visible') == '1', 'brands': brands,
               'included': [x.strip() for x in form.get('included', '').splitlines() if x.strip()]}
    for key in ('capacity', 'price', 'pump', 'pump_specs', 'ideal_for'):
        package[key] = form.get(key, '').strip()

    if index is not None:
        packages.pop(index)
    try:
        position = max(1, int(form.get('position', '')))
    except ValueError:
        position = len(packages) + 1
    packages.insert(position - 1, package)
    save_content('packages', packages)
    flash(f'{name} saved.', 'success')
    return to_admin('packages')


@app.route('/admin/package/<package_id>/delete', methods=['POST'])
def delete_package(package_id):
    save_content('packages', [p for p in load_content()['packages'] if p['id'] != package_id])
    flash('Package deleted.', 'success')
    return to_admin('packages')


@app.route('/admin/review/<int:review_id>', methods=['POST'])
def moderate_review(review_id):
    db = get_db()
    action = request.form.get('action')
    if action == 'delete':
        db.execute('DELETE FROM reviews WHERE id = ?', (review_id,))
        flash('Review deleted.', 'success')
    elif action in ('approve', 'hide'):
        db.execute('UPDATE reviews SET approved = ? WHERE id = ?', (action == 'approve', review_id))
        flash('Review is now live.' if action == 'approve' else 'Review hidden.', 'success')
    db.commit()
    return to_admin('reviews')


@app.route('/submit_project', methods=['POST'])
@app.route('/admin/project/<int:project_id>', methods=['POST'])
def submit_project(project_id=None):
    """Add a project, or update one (new photos are added to the existing ones)."""
    form = request.form
    title = form.get('title', '').strip()
    category = form.get('category') if form.get('category') in ('residential', 'commercial') else 'residential'
    details = (title, form.get('description', '').strip(), category)
    files = [f for f in request.files.getlist('files') if f.filename]
    db = get_db()

    if not title or (project_id is None and not files):
        flash('A title and at least one photo are required.', 'danger')
        return to_admin('portfolio')
    if project_id and not db.execute('SELECT 1 FROM projects WHERE id = ?', (project_id,)).fetchone():
        abort(404)
    try:
        filenames = save_images(files, 'portfolio', 'portfolio')
    except UploadError as e:
        flash(str(e), 'danger')
        return to_admin('portfolio')

    if project_id is None:
        project_id = db.execute(
            'INSERT INTO projects (title, description, category, created_at) VALUES (?, ?, ?, ?)',
            (*details, datetime.now().isoformat())).lastrowid
    else:
        db.execute('UPDATE projects SET title = ?, description = ?, category = ? WHERE id = ?',
                   (*details, project_id))
    db.executemany('INSERT INTO project_images (project_id, filename) VALUES (?, ?)',
                   [(project_id, name) for name in filenames])
    db.commit()
    flash(f'{title} saved.', 'success')
    return to_admin('portfolio')


@app.route('/delete_project/<int:project_id>', methods=['POST'])
def delete_project(project_id):
    db = get_db()
    rows = db.execute('SELECT filename FROM project_images WHERE project_id = ?', (project_id,)).fetchall()
    db.execute('DELETE FROM project_images WHERE project_id = ?', (project_id,))
    db.execute('DELETE FROM projects WHERE id = ?', (project_id,))
    db.commit()
    for row in rows:
        path = os.path.join(PORTFOLIO_IMG_DIR, row['filename'])
        if os.path.exists(path):
            os.remove(path)
    flash('Project deleted.', 'success')
    return to_admin('portfolio')


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
@app.errorhandler(404)
def not_found(e):
    return render_template('404.html'), 404


@app.errorhandler(413)
def too_large(e):
    page = {'quote': 'quote', 'submit_contact': 'contact', 'submit_review': 'reviews'}.get(request.endpoint)
    if page:
        flash('That message is too long. Please shorten it and try again.', 'danger')
        return redirect(url_for(page), code=303)
    if not is_admin():
        flash('Please log in first.', 'danger')
        return redirect(url_for('admin_portal'))
    flash('Those photos are too large together (80 MB limit). Try fewer at a time.', 'danger')
    return redirect(url_for('admin_portal'))


# ---------------------------------------------------------------------------
# Commands and start-up
# ---------------------------------------------------------------------------
@app.cli.command('reset-admin-password')
def reset_admin_password():
    """Forget the password set in the admin portal and use BW_ADMIN_PASSWORD again."""
    db = get_db()
    db.execute("DELETE FROM app_meta WHERE key = 'admin_password_hash'")
    db.commit()
    click.echo('Done. Log in with BW_ADMIN_PASSWORD from .env.')


init_db()   # on import, so it also runs under gunicorn and flask run

if __name__ == '__main__':
    app.run(debug=os.environ.get('BW_DEBUG') == '1', host='127.0.0.1', port=5000)
