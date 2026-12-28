import os
import glob
import json
import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash, g

app = Flask(__name__)
app.secret_key = 'brettenwood-secret-key-2024'

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')
DATABASE = os.path.join(DATA_DIR, 'brettenwood.db')
PORTFOLIO_IMG_DIR = os.path.join(os.path.dirname(__file__), 'static', 'images', 'portfolio')


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
def get_db():
    """Get a database connection for the current request (cached on g)."""
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row          # rows behave like dicts
        g.db.execute('PRAGMA journal_mode=WAL')  # better concurrency
    return g.db


@app.teardown_appcontext
def close_db(exc):
    """Close database connection at end of request."""
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    """Create tables if they don't exist and migrate legacy JSON data."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DATABASE)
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
        CREATE TABLE IF NOT EXISTS portfolio_descriptions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            filename    TEXT UNIQUE NOT NULL,
            title       TEXT,
            description TEXT,
            category    TEXT DEFAULT 'residential'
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

    # Migration from old portfolio_descriptions table to projects
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='portfolio_descriptions'")
    if cur.fetchone():
        old_rows = cur.execute("SELECT filename, title, description, category FROM portfolio_descriptions").fetchall()
        for row in old_rows:
            cur.execute("SELECT id FROM project_images WHERE filename=?", (row['filename'],))
            if not cur.fetchone():
                cur.execute("INSERT INTO projects (title, description, category, created_at) VALUES (?, ?, ?, ?)",
                            (row['title'] or 'Untitled', row['description'] or '', row['category'], datetime.now().isoformat()))
                project_id = cur.lastrowid
                cur.execute("INSERT INTO project_images (project_id, filename, is_primary) VALUES (?, ?, 1)", (project_id, row['filename']))

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Home page default content (used as fallback if DB has no saved value)
# ---------------------------------------------------------------------------
HOME_DEFAULTS = {
    'hero': {
        'badge': 'KwaZulu-Natal Premier Water Infrastructure',
        'title_line1': 'Reliable Water',
        'title_accent': 'Backup',
        'title_line2': 'for KZN Homes',
        'subtitle': "Specialised water security systems engineered for South Africa's coastal climate. Grundfos pumps, premium tanks, and expert installation\u2014all in one.",
        'btn_primary_text': 'View Systems',
        'btn_secondary_text': 'Get a Quote',
        'strip_left': 'Ballito \u00b7 Salt Rock \u00b7 Zimbali',
        'strip_center': 'Certified Engineering Partner',
        'strip_right': '24/7 Support',
    },
    'stats': [
        {'icon': 'fa-house',              'value': '500+', 'label': 'Installations'},
        {'icon': 'fa-star',               'value': '4.9\u2605', 'label': 'Customer Rating'},
        {'icon': 'fa-calendar-check',     'value': '10+',  'label': 'Years Experience'},
        {'icon': 'fa-map-location-dot',   'value': '4',    'label': 'Service Regions'},
    ],
    'features': [
        {'icon': 'fa-screwdriver-wrench', 'title': 'Expert Installation',   'text': "Our technicians are qualified plumbers and structural engineers who integrate water infrastructure into your property blueprint.", 'dark': False},
        {'icon': 'fa-map-location-dot',   'title': 'Local KZN Expertise',   'text': "From the salt-heavy North Coast air to the Zimbali terrain, we understand KwaZulu-Natal's unique environmental challenges.", 'dark': True},
        {'icon': 'fa-award',              'title': 'Premium Quality',        'text': 'We partner exclusively with top-tier manufacturers including Grundfos pumps and high-density UV-protected tank suppliers.', 'dark': False},
        {'icon': 'fa-clock-rotate-left',  'title': 'Fast Turnaround',       'text': 'Most residential installations completed within 1\u20132 days. Emergency backup installations available 24/7 across KZN.', 'dark': False},
    ],
    'services': {
        'eyebrow': 'What We Offer',
        'title': 'Engineered Solutions',
        'lead': 'Every system is custom-scoped for your property layout, water demand, and municipal supply characteristics.',
        'items': [
            {'title': 'Municipal Backup Systems',    'desc': 'Seamlessly switch to stored reserves during municipal outages with automated pressure-switch control.'},
            {'title': 'Rainwater Harvesting',        'desc': 'Full-scale rainwater capture, filtration and treatment for non-potable household use.'},
            {'title': 'Solar Pump Integration',      'desc': 'Photovoltaic-powered pump arrays for 100% off-grid water reliability.'},
            {'title': 'Tank & Pump Maintenance',     'desc': 'Annual service contracts covering pump inspection, valve replacement, and tank cleaning.'},
        ],
    },
    'areas': [
        {'icon': 'fa-city',         'name': 'Durban Metro',  'desc': 'Greater Durban, Pinetown, Westville'},
        {'icon': 'fa-umbrella-beach','name': 'South Coast',  'desc': 'Amanzimtoti, Scottburgh, Margate'},
        {'icon': 'fa-water',        'name': 'North Coast',   'desc': 'Ballito, Salt Rock, Zimbali, Shakas Rock'},
        {'icon': 'fa-mountain',     'name': 'Inland KZN',    'desc': 'Hillcrest, Kloof, Waterfall, Midlands'},
    ],
    'about': {
        'eyebrow': 'About Us',
        'title': 'A Decade of Water Infrastructure Excellence',
        'lead': "Founded in KwaZulu-Natal, BrettenWood Projects has grown from a local plumbing outfit into the region's premier water backup specialists. We combine engineering rigour with a deep understanding of KZN's unique water supply challenges.",
        'bullets': [
            'Fully registered and insured',
            'Grundfos Authorised Installer',
            '10-year manufacturer tank warranties',
            '1-year labour warranty on all installations',
        ],
        'stat1_value': '500+', 'stat1_label': 'Completed Projects',
        'stat2_value': '10+',  'stat2_label': 'Years in Business',
        'stat3_value': '4',    'stat3_label': 'Service Regions',
        'stat4_value': '24/7', 'stat4_label': 'Emergency Support',
    },
    'cta': {
        'title': 'Ready for zero downtime?',
        'text': 'Join hundreds of KZN homeowners who have secured their water supply with BrettenWood Projects.',
        'btn1': 'Book an Assessment',
        'btn2': 'Read Reviews',
    },
}


# ---------------------------------------------------------------------------
# Data access functions
# ---------------------------------------------------------------------------
def load_reviews():
    """Return all reviews as a list of dicts, newest first."""
    db = get_db()
    rows = db.execute(
        'SELECT * FROM reviews ORDER BY timestamp DESC'
    ).fetchall()
    return [dict(r) for r in rows]


def save_review(name, email, rating, title, review_text):
    """Insert a single review and return its id."""
    db = get_db()
    cur = db.execute(
        'INSERT INTO reviews (name, email, rating, title, review, timestamp) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (name, email, rating, title, review_text, datetime.now().isoformat()))
    db.commit()
    return cur.lastrowid


def load_projects():
    """Return all projects with their associated images."""
    db = get_db()
    rows = db.execute('''
        SELECT p.id, p.title, p.description, p.category, p.created_at,
               GROUP_CONCAT(i.filename) as filenames
        FROM projects p
        LEFT JOIN project_images i ON p.id = i.project_id
        GROUP BY p.id
        ORDER BY p.id DESC
    ''').fetchall()

    projects = []
    for r in rows:
        filenames = r['filenames'].split(',') if r['filenames'] else []
        primary_image = filenames[0] if filenames else None
        
        projects.append({
            'id': r['id'],
            'title': r['title'],
            'description': r['description'],
            'category': r['category'],
            'created_at': r['created_at'],
            'images': [{'url': f'images/portfolio/{fn}', 'filename': fn} for fn in filenames],
            'primary_image': {'url': f'images/portfolio/{primary_image}', 'filename': primary_image} if primary_image else None
        })
    return projects


def save_project(title, description, category, filenames):
    """Save a new project with multiple images."""
    db = get_db()
    cur = db.cursor()
    cur.execute(
        'INSERT INTO projects (title, description, category, created_at) VALUES (?, ?, ?, ?)',
        (title, description, category, datetime.now().isoformat())
    )
    project_id = cur.lastrowid
    
    for idx, fn in enumerate(filenames):
        is_primary = 1 if idx == 0 else 0
        cur.execute('INSERT INTO project_images (project_id, filename, is_primary) VALUES (?, ?, ?)', 
                    (project_id, fn, is_primary))
        
    db.commit()


def load_home_content():
    """Return home content dict, merging DB values over defaults."""
    db = get_db()
    rows = db.execute('SELECT section, content FROM home_content').fetchall()
    result = {}
    for row in rows:
        try:
            result[row['section']] = json.loads(row['content'])
        except (json.JSONDecodeError, TypeError):
            pass
    # Merge: DB values override defaults, missing sections use defaults
    merged = {}
    for key, default_val in HOME_DEFAULTS.items():
        merged[key] = result.get(key, default_val)
    return merged


def save_home_section(section, data):
    """Upsert a single home content section."""
    db = get_db()
    db.execute(
        'INSERT INTO home_content (section, content) VALUES (?, ?) '
        'ON CONFLICT(section) DO UPDATE SET content=excluded.content',
        (section, json.dumps(data, ensure_ascii=False))
    )
    db.commit()


# ---------------------------------------------------------------------------
# Tank Systems Data — grouped by size, each with JoJo + Eco variants
# ---------------------------------------------------------------------------
TANK_SYSTEMS = [
    {
        'id': '1000L',
        'capacity': '1000L',
        'pump': 'Grundfos CM3-5 Pressure Pump',
        'pump_specs': '0.55 kW | 45 L/min | Max 5 bar',
        'ideal_for': 'Small households, apartments, townhouses',
        'brands': {
            'jojo': {
                'label': 'JoJo',
                'image': 'images/tanks/jojo_1000.png',
                'tank_name': '1000L JoJo Slimline Vertical Tank',
                'stand': 'Heavy-Duty Galvanised Steel Tank Stand',
            },
            'eco': {
                'label': 'Eco',
                'image': 'images/tanks/eco_1000.jpg',
                'tank_name': '1000L Eco Slim Vertical Tank (UV Stabilised)',
                'stand': 'Powder-Coated Steel Tank Stand',
            },
        },
        'shared_components': [
            'Grundfos CM3-5 Pressure Pump',
            'Pressure Switch (adjustable cut-in/cut-out)',
            'Non-Return / Check Valve (32mm)',
            'Full Installation Kit (pipework, fittings, float valve)',
            '1-Year Labour Warranty',
        ],
    },
    {
        'id': '2500L',
        'capacity': '2500L',
        'pump': 'Grundfos CM5-7 Pressure Pump',
        'pump_specs': '0.75 kW | 65 L/min | Max 7 bar',
        'ideal_for': 'Medium to large family homes',
        'brands': {
            'jojo': {
                'label': 'JoJo',
                'image': 'images/tanks/jojo_2500.webp',
                'tank_name': '2500L JoJo Vertical Storage Tank',
                'stand': 'Heavy-Duty Galvanised Steel Tank Stand',
            },
            'eco': {
                'label': 'Eco',
                'image': 'images/tanks/eco_2500.webp',
                'tank_name': '2500L Eco Vertical Storage Tank (UV Stabilised)',
                'stand': 'Powder-Coated Steel Tank Stand',
            },
        },
        'shared_components': [
            'Grundfos CM5-7 Pressure Pump',
            'Pressure Switch (adjustable cut-in/cut-out)',
            'Non-Return / Check Valve (40mm)',
            'Full Installation Kit (pipework, fittings, float valve)',
            '1-Year Labour Warranty',
        ],
    },
    {
        'id': '5000L',
        'capacity': '5000L',
        'pump': 'Grundfos CM10-2 Pressure Pump',
        'pump_specs': '1.1 kW | 120 L/min | Max 8 bar',
        'ideal_for': 'Large family homes, small commercial',
        'brands': {
            'jojo': {
                'label': 'JoJo',
                'image': 'images/tanks/jojo_5000.jpg',
                'tank_name': '5000L JoJo Vertical Storage Tank',
                'stand': 'Heavy-Duty Galvanised Steel Tank Stand',
            },
            'eco': {
                'label': 'Eco',
                'image': 'images/tanks/eco_5000.jpg',
                'tank_name': '5000L Eco Vertical Storage Tank (UV Stabilised)',
                'stand': 'Powder-Coated Steel Tank Stand',
            },
        },
        'shared_components': [
            'Grundfos CM10-2 Pressure Pump',
            'Pressure Switch (adjustable cut-in/cut-out)',
            'Non-Return / Check Valve (50mm)',
            'Full Installation Kit (pipework, fittings, float valve)',
            'Level Indicator / Gauge',
            '1-Year Labour Warranty',
        ],
    },
]


@app.route('/')
def home():
    content = load_home_content()
    return render_template('home.html', content=content)


@app.route('/systems')
def systems():
    size_filter = request.args.get('size', 'all')

    filtered = TANK_SYSTEMS
    if size_filter != 'all':
        filtered = [s for s in filtered if s['capacity'] == size_filter]

    return render_template('systems.html',
                           systems=filtered,
                           size_filter=size_filter)


@app.route('/portfolio')
def portfolio():
    projects = load_projects()
    category_filter = request.args.get('category', 'all')

    if category_filter != 'all':
        projects = [p for p in projects if p.get('category') == category_filter]

    return render_template('portfolio.html',
                           projects=projects,
                           category_filter=category_filter)


# ---------------------------------------------------------------------------
# Hidden Admin Portal Routes
# ---------------------------------------------------------------------------

ADMIN_PASSWORD = os.environ.get('BW_ADMIN_PASSWORD', 'bwProjects2026')

@app.route('/bw-admin-portal', methods=['GET', 'POST'])
def admin_portal():
    from flask import session

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'login':
            password = request.form.get('password')
            if password == ADMIN_PASSWORD:
                session['is_admin'] = True
                flash('Successfully logged into Admin Dashboard.', 'success')
            else:
                flash('Incorrect password.', 'danger')
            return redirect(url_for('admin_portal'))

        elif action == 'logout':
            session.pop('is_admin', None)
            flash('Logged out.', 'success')
            return redirect(url_for('admin_portal'))

    is_authenticated = session.get('is_admin', False)

    # If logged in, show existing portfolio items and home content
    portfolio_items = []
    home_content = {}
    if is_authenticated:
        portfolio_items = load_projects()
        home_content = load_home_content()

    return render_template('admin.html',
                           is_authenticated=is_authenticated,
                           portfolio=portfolio_items,
                           home_content=home_content)


@app.route('/submit_project', methods=['POST'])
def submit_project():
    from flask import session
    if not session.get('is_admin', False):
        flash('Unauthorized.', 'danger')
        return redirect(url_for('admin_portal'))

    title = request.form.get('title', '').strip()
    description = request.form.get('description', '').strip()
    category = request.form.get('category', 'residential').strip()
    files = request.files.getlist('files')

    if not title or not files or all(f.filename == '' for f in files):
        flash('Project title and at least one image file are required.', 'danger')
        return redirect(url_for('admin_portal'))

    try:
        os.makedirs(PORTFOLIO_IMG_DIR, exist_ok=True)
        saved_filenames = []
        for i, file in enumerate(files):
            if file and file.filename:
                ext = os.path.splitext(file.filename)[1]
                secure_name = f"portfolio_{datetime.now().strftime('%Y%m%d%H%M%S')}_{i}{ext}"
                file.save(os.path.join(PORTFOLIO_IMG_DIR, secure_name))
                saved_filenames.append(secure_name)

        if saved_filenames:
            save_project(title, description, category, saved_filenames)
            flash('New portfolio project successfully uploaded!', 'success')
        else:
            flash('No valid images were uploaded.', 'danger')
    except Exception as e:
        app.logger.error(f'Failed to upload project: {e}')
        flash(f'Error uploading project: {e}', 'danger')

    return redirect(url_for('admin_portal'))


@app.route('/save_home_section', methods=['POST'])
def save_home_section_route():
    from flask import session
    if not session.get('is_admin', False):
        flash('Unauthorized.', 'danger')
        return redirect(url_for('admin_portal'))

    section = request.form.get('section', '').strip()
    if not section or section not in HOME_DEFAULTS:
        flash('Invalid section.', 'danger')
        return redirect(url_for('admin_portal') + '#tab-' + section)

    form = request.form

    try:
        if section == 'hero':
            data = {
                'badge':            form.get('badge', '').strip(),
                'title_line1':      form.get('title_line1', '').strip(),
                'title_accent':     form.get('title_accent', '').strip(),
                'title_line2':      form.get('title_line2', '').strip(),
                'subtitle':         form.get('subtitle', '').strip(),
                'btn_primary_text': form.get('btn_primary_text', '').strip(),
                'btn_secondary_text': form.get('btn_secondary_text', '').strip(),
                'strip_left':       form.get('strip_left', '').strip(),
                'strip_center':     form.get('strip_center', '').strip(),
                'strip_right':      form.get('strip_right', '').strip(),
            }
        elif section == 'stats':
            data = []
            icons   = form.getlist('stat_icon')
            values  = form.getlist('stat_value')
            labels  = form.getlist('stat_label')
            for icon, val, lbl in zip(icons, values, labels):
                data.append({'icon': icon.strip(), 'value': val.strip(), 'label': lbl.strip()})
        elif section == 'features':
            data = []
            icons   = form.getlist('feat_icon')
            titles  = form.getlist('feat_title')
            texts   = form.getlist('feat_text')
            darks   = form.getlist('feat_dark')
            for i, (icon, title, text) in enumerate(zip(icons, titles, texts)):
                data.append({
                    'icon': icon.strip(), 'title': title.strip(),
                    'text': text.strip(), 'dark': str(i) in darks
                })
        elif section == 'services':
            item_titles = form.getlist('svc_title')
            item_descs  = form.getlist('svc_desc')
            items = [{'title': t.strip(), 'desc': d.strip()}
                     for t, d in zip(item_titles, item_descs)]
            data = {
                'eyebrow': form.get('eyebrow', '').strip(),
                'title':   form.get('title', '').strip(),
                'lead':    form.get('lead', '').strip(),
                'items':   items,
            }
        elif section == 'areas':
            data = []
            icons  = form.getlist('area_icon')
            names  = form.getlist('area_name')
            descs  = form.getlist('area_desc')
            for icon, name, desc in zip(icons, names, descs):
                data.append({'icon': icon.strip(), 'name': name.strip(), 'desc': desc.strip()})
        elif section == 'about':
            bullets_raw = form.get('bullets', '').strip()
            bullets = [b.strip() for b in bullets_raw.splitlines() if b.strip()]
            data = {
                'eyebrow':    form.get('eyebrow', '').strip(),
                'title':      form.get('title', '').strip(),
                'lead':       form.get('lead', '').strip(),
                'bullets':    bullets,
                'stat1_value': form.get('stat1_value', '').strip(),
                'stat1_label': form.get('stat1_label', '').strip(),
                'stat2_value': form.get('stat2_value', '').strip(),
                'stat2_label': form.get('stat2_label', '').strip(),
                'stat3_value': form.get('stat3_value', '').strip(),
                'stat3_label': form.get('stat3_label', '').strip(),
                'stat4_value': form.get('stat4_value', '').strip(),
                'stat4_label': form.get('stat4_label', '').strip(),
            }
        elif section == 'cta':
            data = {
                'title': form.get('title', '').strip(),
                'text':  form.get('text', '').strip(),
                'btn1':  form.get('btn1', '').strip(),
                'btn2':  form.get('btn2', '').strip(),
            }
        else:
            flash('Unknown section.', 'danger')
            return redirect(url_for('admin_portal'))

        save_home_section(section, data)
        flash(f'Home page \'{section}\' section updated successfully!', 'success')
    except Exception as e:
        app.logger.error(f'Failed to save home section {section}: {e}')
        flash(f'Error saving section: {e}', 'danger')

    return redirect(url_for('admin_portal') + '#tab-' + section)


@app.route('/delete_project/<int:project_id>', methods=['POST'])
def delete_project(project_id):
    from flask import session
    if not session.get('is_admin', False):
        flash('Unauthorized.', 'danger')
        return redirect(url_for('admin_portal'))

    try:
        db = get_db()
        # Delete image files from disk
        rows = db.execute('SELECT filename FROM project_images WHERE project_id = ?', (project_id,)).fetchall()
        for row in rows:
            filepath = os.path.join(PORTFOLIO_IMG_DIR, row['filename'])
            if os.path.exists(filepath):
                os.remove(filepath)
                
        # Delete metadata from SQLite
        db.execute('DELETE FROM project_images WHERE project_id = ?', (project_id,))
        db.execute('DELETE FROM projects WHERE id = ?', (project_id,))
        db.commit()

        flash('Project deleted.', 'success')
    except Exception as e:
        app.logger.error(f'Failed to delete project: {e}')
        flash('Error deleting project.', 'danger')

    return redirect(url_for('admin_portal'))


@app.route('/reviews')
def reviews():
    all_reviews = load_reviews()  # already sorted newest-first by the DB query
    return render_template('reviews.html', reviews=all_reviews)


@app.route('/contact')
def contact():
    return render_template('contact.html')


@app.route('/submit_review', methods=['POST'])
def submit_review():
    name = request.form.get('name', '').strip()
    email = request.form.get('email', '').strip()
    rating = request.form.get('rating', '').strip()
    title = request.form.get('title', '').strip()
    review_text = request.form.get('review', '').strip()

    errors = []
    if not name:
        errors.append('Name is required.')
    if not rating or rating not in ['1', '2', '3', '4', '5']:
        errors.append('A valid rating (1-5) is required.')
    if not review_text:
        errors.append('Review text is required.')

    if errors:
        for err in errors:
            flash(err, 'danger')
        return redirect(url_for('reviews'))

    save_review(name, email, int(rating), title, review_text)

    flash('Thank you for your review! It has been submitted successfully.', 'success')
    return redirect(url_for('reviews'))


@app.route('/submit_contact', methods=['POST'])
def submit_contact():
    name = request.form.get('name', '').strip()
    email = request.form.get('email', '').strip()
    phone = request.form.get('phone', '').strip()
    area = request.form.get('area', '').strip()
    urgency = request.form.get('urgency', '').strip()
    message = request.form.get('message', '').strip()

    errors = []
    if not name:
        errors.append('Name is required.')
    if not email:
        errors.append('Email is required.')
    if not message:
        errors.append('Message is required.')

    if errors:
        for err in errors:
            flash(err, 'danger')
        return redirect(url_for('contact'))

    # In production: send email via SMTP or save to DB
    flash(f'Thank you {name}! We will be in touch shortly.', 'success')
    return redirect(url_for('contact'))


# ---------------------------------------------------------------------------
# Initialise database on import (works with gunicorn & flask run)
# ---------------------------------------------------------------------------
init_db()

if __name__ == '__main__':
    # Ensure required directories exist
    for d in [PORTFOLIO_IMG_DIR,
              os.path.join(os.path.dirname(__file__), 'static', 'images', 'tanks')]:
        os.makedirs(d, exist_ok=True)

    app.run(debug=True, host='0.0.0.0', port=5000)
