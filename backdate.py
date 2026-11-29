from app import app, db, Issue
from datetime import timedelta

with app.app_context():
    issue = db.session.get(Issue, 4)
    issue.created_at = issue.created_at - timedelta(days=10)
    db.session.commit()
    print("Issue 4 moved back 10 days")