from flask import Flask, request, jsonify, render_template, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST
from datetime import datetime, timezone
from functools import wraps
import math
import os
import json
import time
import threading
import urllib.request
from sqlalchemy import func

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///nammafix.db')
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-only-key')
db = SQLAlchemy(app)

CATEGORIES = ["Pothole", "Streetlight", "Garbage", "Water Leakage", "Other"]
CATEGORY_WEIGHT = {"Water Leakage": 5, "Streetlight": 4, "Pothole": 3, "Garbage": 2, "Other": 1}
STATUSES = ["Reported", "Assigned", "In Progress", "Resolved"]
# Days an issue may stay unresolved before it is escalated
SLA_DAYS = {"Water Leakage": 2, "Garbage": 3, "Streetlight": 5, "Pothole": 7, "Other": 7}
ESCALATION_BOOST = 50

# Two reports of the same category within this distance (in metres) are treated as one issue
DUPLICATE_RADIUS_M = {"Pothole": 30, "Streetlight": 25, "Garbage": 50, "Water Leakage": 40, "Other": 30}


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- Database tables ----------

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=now)


class Issue(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(500), nullable=False)
    location = db.Column(db.String(200), nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(50), default='Reported')
    priority_score = db.Column(db.Integer, default=0)
    duplicate_count = db.Column(db.Integer, default=1)
    upvote_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=now)
    resolved_at = db.Column(db.DateTime, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))

    def to_dict(self):
        return {
            "id": self.id,
            "category": self.category,
            "description": self.description,
            "location": self.location,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "status": self.status,
            "priority_score": self.priority_score,
            "duplicate_count": self.duplicate_count,
            "upvote_count": self.upvote_count,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M")
        }


class Upvote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey('issue.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    __table_args__ = (db.UniqueConstraint('issue_id', 'user_id', name='one_vote_per_user'),)
class Escalation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey('issue.id'), nullable=False, unique=True)
    escalated_at = db.Column(db.DateTime, default=now)
class Report(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey('issue.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=now)
    __table_args__ = (db.UniqueConstraint('issue_id', 'user_id', name='one_report_per_user'),)

# ---------- Helpers ----------

def current_user():
    user_id = session.get('user_id')
    return db.session.get(User, user_id) if user_id else None


@app.context_processor
def inject_user():
    return {'current_user': current_user()}


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get('user_id'):
            flash('Please log in first.', 'error')
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapped

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            flash('Please log in first.', 'error')
            return redirect(url_for('login'))
        if not user.is_admin:
            flash('This page is for administrators only.', 'error')
            return redirect(url_for('issues'))
        return view(*args, **kwargs)
    return wrapped


def distance_m(lat1, lon1, lat2, lon2):
    """Haversine formula: distance in metres between two GPS points."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))

def calculate_priority(issue):
    days_open = (now() - issue.created_at).days
    weight = CATEGORY_WEIGHT.get(issue.category, 1)
    score = (issue.duplicate_count * 10) + (weight * 5) + (days_open * 2) + (issue.upvote_count * 3)
    if Escalation.query.filter_by(issue_id=issue.id).first():
        score += ESCALATION_BOOST
        REPORTS_TOTAL = Counter('nammafix_reports_total', 'Report submissions received')
        OPEN_ISSUES = Gauge('nammafix_open_issues', 'Issues not yet resolved')
        ESCALATED_ISSUES = Gauge('nammafix_escalated_issues', 'Issues escalated for SLA breach')
    return score

def add_or_merge_issue(category, description, location, latitude, longitude, user_id):
    """Geo duplicate detection. Returns (issue, outcome) where outcome is
    'new', 'merged' or 'already' (this user had already reported it)."""
    radius = DUPLICATE_RADIUS_M.get(category, 30)
    candidates = Issue.query.filter(Issue.category == category, Issue.status != 'Resolved').all()

    nearest, nearest_distance = None, None
    for c in candidates:
        d = distance_m(latitude, longitude, c.latitude, c.longitude)
        if d <= radius and (nearest is None or d < nearest_distance):
            nearest, nearest_distance = c, d

    if nearest:
        already = (nearest.user_id == user_id or
                   Report.query.filter_by(issue_id=nearest.id, user_id=user_id).first())
        if already:
            return nearest, 'already'
        db.session.add(Report(issue_id=nearest.id, user_id=user_id))
        nearest.duplicate_count += 1
        nearest.priority_score = calculate_priority(nearest)
        db.session.commit()
        return nearest, 'merged'

    issue = Issue(category=category, description=description.strip(), location=location,
                  latitude=latitude, longitude=longitude, user_id=user_id)
    db.session.add(issue)
    db.session.commit()
    db.session.add(Report(issue_id=issue.id, user_id=user_id))
    issue.priority_score = calculate_priority(issue)
    db.session.commit()
    return issue, 'new'

def send_slack(text):
    url = os.environ.get('SLACK_WEBHOOK_URL')
    if not url:
        return
    try:
        req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                     headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass


def run_sla_check():
    """Escalate unresolved issues that passed their category deadline."""
    open_issues = Issue.query.filter(Issue.status != 'Resolved').all()
    already = {e.issue_id for e in Escalation.query.all()}
    newly = []

    for issue in open_issues:
        age_days = (now() - issue.created_at).total_seconds() / 86400
        if age_days > SLA_DAYS.get(issue.category, 7) and issue.id not in already:
            db.session.add(Escalation(issue_id=issue.id))
            newly.append(issue)
    db.session.commit()

    for issue in open_issues:
        issue.priority_score = calculate_priority(issue)
    db.session.commit()

    for issue in newly:
        send_slack(f"SLA breached: {issue.category} issue #{issue.id} at {issue.location} "
                   f"is overdue and has been escalated.")
    return len(newly)


def sla_loop():
    while True:
        time.sleep(300)
        with app.app_context():
            run_sla_check()
# ---------- Account pages ----------

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not name or not email or len(password) < 6:
            flash('Please fill in all fields. Password must be at least 6 characters.', 'error')
            return render_template('register.html')

        if User.query.filter_by(email=email).first():
            flash('An account with this email already exists. Please log in.', 'error')
            return render_template('register.html')

        is_first_user = User.query.count() == 0
        user = User(name=name, email=email,
                    password_hash=generate_password_hash(password),
                    is_admin=is_first_user)
        db.session.add(user)
        db.session.commit()
        session['user_id'] = user.id
        flash(f'Welcome, {user.name}! Your account has been created.', 'success')
        return redirect(url_for('issues'))

    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user = User.query.filter_by(email=email).first()

        if user and check_password_hash(user.password_hash, password):
            session['user_id'] = user.id
            flash(f'Welcome back, {user.name}!', 'success')
            return redirect(url_for('issues'))

        flash('Incorrect email or password.', 'error')
        return render_template('login.html')

    return render_template('login.html')


@app.route('/logout')
def logout():
    session.pop('user_id', None)
    flash('You have been logged out.', 'info')
    return redirect(url_for('home'))


# ---------- Issue pages ----------

@app.route('/')
def home():
    return render_template('index.html')


@app.route('/report', methods=['GET', 'POST'])
@login_required
def report():
    if request.method == 'POST':
        category = request.form.get('category', '').strip()
        location = request.form.get('location', '').strip()[:200]
        description = request.form.get('description', '').strip()

        try:
            latitude = float(request.form.get('latitude', ''))
            longitude = float(request.form.get('longitude', ''))
        except ValueError:
            flash('Please click on the map to choose the location.', 'error')
            return render_template('report.html', categories=CATEGORIES)

        valid_point = -90 <= latitude <= 90 and -180 <= longitude <= 180
        if category not in CATEGORIES or not location or not description or not valid_point:
            flash('Please fill in all the fields and choose a location on the map.', 'error')
            return render_template('report.html', categories=CATEGORIES)

        issue, outcome = add_or_merge_issue(category, description, location,
                                            latitude, longitude, session['user_id'])
        REPORTS_TOTAL.inc()
        if outcome == 'already':
            flash(f'You have already reported this issue (#{issue.id}). '
                  f'You can click "I see this too" on it, but your report is not counted twice.', 'info')
        elif outcome == 'merged':
            radius = DUPLICATE_RADIUS_M.get(category, 30)
            flash(f'A {category} report already exists within {radius} m of this spot. '
                  f'Your report has been added to it (now {issue.duplicate_count} reports).', 'info')
        else:
            flash('Thank you! Your issue has been reported.', 'success')
        return redirect(url_for('issues'))

    return render_template('report.html', categories=CATEGORIES)

@app.route('/issues')
def issues():
    all_issues = Issue.query.order_by(Issue.priority_score.desc()).all()
    voted_ids = []
    if session.get('user_id'):
        votes = Upvote.query.filter_by(user_id=session['user_id']).all()
        voted_ids = [v.issue_id for v in votes]
    escalated_ids = {e.issue_id for e in Escalation.query.all()}
    return render_template('issues.html', issues=all_issues, voted_ids=voted_ids,escalated_ids=escalated_ids)


@app.route('/issues/<int:issue_id>/upvote', methods=['POST'])
@login_required
def upvote(issue_id):
    issue = db.get_or_404(Issue, issue_id)
    user_id = session['user_id']

    already = Upvote.query.filter_by(issue_id=issue_id, user_id=user_id).first()
    if already:
        flash('You have already confirmed this issue.', 'info')
    else:
        db.session.add(Upvote(issue_id=issue_id, user_id=user_id))
        issue.upvote_count += 1
        issue.priority_score = calculate_priority(issue)
        db.session.commit()
        flash('Thanks for confirming this issue. Its priority has been increased.', 'success')

    return redirect(url_for('issues'))
# ---------- Public dashboard ----------

@app.route('/dashboard')
def dashboard():
    total = Issue.query.count()
    resolved_issues = Issue.query.filter(Issue.status == 'Resolved').all()
    open_issues = Issue.query.filter(Issue.status != 'Resolved').all()
    escalated = Escalation.query.count()

    durations = [(i.resolved_at - i.created_at).total_seconds() / 86400
                 for i in resolved_issues if i.resolved_at]
    avg_days = round(sum(durations) / len(durations), 1) if durations else None

    by_category = {c: 0 for c in CATEGORIES}
    for i in open_issues:
        by_category[i.category] = by_category.get(i.category, 0) + 1
    max_count = max(by_category.values()) if by_category else 0

    pins = [{"lat": i.latitude, "lng": i.longitude, "category": i.category,
             "status": i.status, "reports": i.duplicate_count} for i in open_issues]

    return render_template('dashboard.html', total=total, open_count=len(open_issues),
                           resolved_count=len(resolved_issues), escalated=escalated,
                           avg_days=avg_days, by_category=by_category,
                           max_count=max_count, pins=pins)

# ---------- Admin pages ----------

@app.route('/admin')
@admin_required
def admin():
    all_issues = Issue.query.order_by(Issue.priority_score.desc()).all()
    escalated_ids = {e.issue_id for e in Escalation.query.all()}
    return render_template('admin.html', issues=all_issues, statuses=STATUSES,
                           escalated_ids=escalated_ids)


@app.route('/admin/sla-check', methods=['POST'])
@admin_required
def sla_check():
    count = run_sla_check()
    flash(f'SLA check complete. {count} issue(s) newly escalated.', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/issues/<int:issue_id>/status', methods=['POST'])
@admin_required
def update_status(issue_id):
    issue = db.get_or_404(Issue, issue_id)
    new_status = request.form.get('status', '')

    if new_status not in STATUSES:
        flash('Invalid status.', 'error')
        return redirect(url_for('admin'))

    issue.status = new_status
    issue.resolved_at = now() if new_status == 'Resolved' else None
    db.session.commit()
    flash(f'Issue #{issue.id} is now "{new_status}".', 'success')
    return redirect(url_for('admin'))
# ---------- JSON API and health check ----------

@app.route('/metrics')
def metrics():
    OPEN_ISSUES.set(Issue.query.filter(Issue.status != 'Resolved').count())
    ESCALATED_ISSUES.set(Escalation.query.count())
    return generate_latest(), 200, {'Content-Type': CONTENT_TYPE_LATEST}

@app.route('/health')
def health():
    return {"status": "healthy"}, 200


@app.route('/api/issues', methods=['GET'])
def api_get_issues():
    all_issues = Issue.query.order_by(Issue.priority_score.desc()).all()
    return jsonify([i.to_dict() for i in all_issues])


with app.app_context():
    db.create_all()

threading.Thread(target=sla_loop, daemon=True).start()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)