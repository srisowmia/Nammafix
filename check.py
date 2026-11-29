from app import app, Issue, Escalation, now

with app.app_context():
    for i in Issue.query.all():
        age = (now() - i.created_at).total_seconds() / 86400
        esc = Escalation.query.filter_by(issue_id=i.id).first() is not None
        print(i.id, i.category, i.status, "age_days=%.1f" % age, "escalated=%s" % esc)