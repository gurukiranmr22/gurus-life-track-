import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

with tempfile.TemporaryDirectory() as startup:
    with patch("flask.Flask.auto_find_instance_path", return_value=startup):
        import app as lifetrack


class LifeTrackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "test.sqlite3"
        self.app = lifetrack.app
        config = patch.dict(self.app.config, TESTING=True, DATABASE=self.database)
        config.start()
        self.addCleanup(config.stop)
        with self.app.app_context():
            lifetrack.db().executescript(lifetrack.SCHEMA)
        clock = patch.object(lifetrack, "now_local", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.set_clock(23, 9)
        self.client = self.app.test_client()

    def set_clock(self, day, hour, minute=0):
        self.now = datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo("Europe/London"))

    def post(self, client, path, page=None, **fields):
        response = client.get(page or path)
        token = re.search(rb'name="csrf" value="([^"]+)"', response.data)
        self.assertIsNotNone(token)
        return client.post(path, data={"csrf": token.group(1).decode(), **fields})

    def signup(self, client=None, email=" Planner@Example.test "):
        return self.post(client or self.client, "/signup", name="Demo Planner",
                         email=email, password="demo password")

    def create_goal(self, title="Planning goal", client=None):
        result = self.post(client or self.client, "/goals", title=title)
        self.assertEqual(result.location, "/goals")
        with self.app.app_context():
            return lifetrack.db().execute(
                "SELECT id FROM goals WHERE title=?", (title,)
            ).fetchone()["id"]

    def create(self, title, kind, starts="2026-11-23", at="09:30"):
        view = "intentions" if kind == "once" else "habits"
        if kind == "once" and not hasattr(self, "goal_id"):
            self.goal_id = self.create_goal()
        response = self.post(self.client, f"/tasks?view={view}",
                             title=title, kind=kind, starts=starts, at=at,
                             goal_id=getattr(self, "goal_id", ""))
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            return lifetrack.db().execute(
                "SELECT id FROM tasks WHERE title = ?", (title,)
            ).fetchone()["id"]

    def complete(self, task_id, client=None, day=None, done="yes"):
        return self.post(client or self.client, f"/tasks/{task_id}/complete", page="/today",
                         day=day or self.now.date().isoformat(), done=done)

    def completions(self, task_id):
        with self.app.app_context():
            return [row["day"] for row in lifetrack.db().execute(
                "SELECT day FROM completions WHERE task_id = ? ORDER BY day", (task_id,))]

    def today(self, client=None):
        return (client or self.client).get("/today").get_data(as_text=True)

    def next_task(self):
        return self.today().split('<section class="next">', 1)[1].split("</section>", 1)[0]

    def test_01_guest_home_and_today_redirect(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/today").location, "/login")

    def test_02_signup_login_and_logout(self):
        self.assertEqual(self.signup().location, "/today")
        self.assertEqual(self.post(self.client, "/logout", page="/today").location, "/")
        wrong = self.post(self.client, "/login", email="planner@example.test", password="wrong")
        self.assertIn(b"Email or password is incorrect.", wrong.data)
        valid = self.post(self.client, "/login", email="planner@example.test", password="demo password")
        self.assertEqual(valid.location, "/today")

    def test_03_profile_requires_token_and_current_password(self):
        self.signup()
        self.assertEqual(self.client.post("/profile").status_code, 400)
        fields = {"name": "Updated Planner", "email": "planner@example.test"}
        wrong = self.post(self.client, "/profile", current_password="wrong", **fields)
        self.assertIn(b"Enter your current password", wrong.data)
        valid = self.post(self.client, "/profile", current_password="demo password", **fields)
        self.assertEqual(valid.location, "/profile")
        self.assertIn(b"Updated Planner", self.client.get("/profile").data)

    def test_04_due_list_and_next_task_minute_boundary(self):
        self.signup()
        self.create("Daily reading", "daily", at="08:00")
        self.create("Appointment", "once")
        self.create("Weekly review", "weekly", at="10:00")
        for title in ("Daily reading", "Appointment", "Weekly review"):
            self.assertIn(title, self.today())
        self.assertIn("Appointment", self.next_task())
        self.set_clock(23, 9, 30)
        self.assertIn("Appointment", self.next_task())
        self.set_clock(23, 9, 31)
        self.assertIn("Weekly review", self.next_task())
        self.assertIn("Appointment", self.today())

    def test_05_daily_completion_duplicate_undo_and_reset(self):
        self.signup()
        task_id = self.create("Daily reading", "daily")
        self.complete(task_id)
        self.complete(task_id)
        self.assertEqual(self.completions(task_id), ["2026-11-23"])
        self.assertIn("Undo completion for Daily reading", self.today())
        self.complete(task_id, done="no")
        self.assertEqual(self.completions(task_id), [])
        self.complete(task_id)
        self.set_clock(24, 7)
        self.assertIn("Complete Daily reading", self.today())
        self.complete(task_id, day="2026-11-23")
        self.assertEqual(self.completions(task_id), ["2026-11-23"])

    def test_06_weekly_review_returns_next_monday(self):
        self.signup()
        self.create("Weekly review", "weekly", at="10:00")
        self.set_clock(24, 7)
        self.assertNotIn("Complete Weekly review", self.today())
        self.set_clock(30, 9)
        self.assertIn("Complete Weekly review", self.today())
        self.assertIn("Weekly review", self.next_task())

    def test_07_rescheduling_keeps_completion_and_deletion_cascades(self):
        self.signup()
        task_id = self.create("Appointment", "once")
        self.complete(task_id)
        self.set_clock(24, 7)
        self.assertNotIn("Appointment", self.today())
        path = f"/tasks/{task_id}"
        edit = self.post(self.client, path, title="Appointment", kind="once", goal_id=self.goal_id,
                         starts="2026-11-24", at="09:30")
        self.assertEqual(edit.status_code, 302)
        self.assertIn("Undo completion for Appointment", self.today())
        self.assertEqual(self.completions(task_id), ["2026-11-23"])
        self.assertEqual(self.post(self.client, path + "/delete", page=path).status_code, 302)
        self.assertEqual(self.completions(task_id), [])

    def test_08_duplicate_email_and_private_edit_view(self):
        self.signup()
        task_id = self.create("Private intention", "once")
        other = self.app.test_client()
        self.assertIn(b"already in use", self.signup(other).data)
        self.assertEqual(self.signup(other, "other@example.test").status_code, 302)
        self.assertNotIn("Private intention", self.today(other))
        self.assertEqual(other.get(f"/tasks/{task_id}").status_code, 404)

    def test_09_blank_title_is_rejected(self):
        self.signup()
        result = self.post(self.client, "/tasks?view=habits", title=" ", kind="daily",
                           starts="2026-11-23", at="09:30")
        self.assertIn(b"Enter a task name, date and time.", result.data)
        with self.app.app_context():
            self.assertEqual(lifetrack.db().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

    def test_10_overdue_intention_has_original_date_and_stays_out_of_next_and_progress(self):
        self.signup()
        self.create("Book induction", "once")
        self.create("Daily reading", "daily")
        self.set_clock(24, 7)
        page = self.today()
        self.assertIn("Overdue intentions", page)
        self.assertIn("Complete Book induction", page)
        self.assertIn("Due 2026-11-23 at 09:30", page)
        self.assertIn("0 of 1", page)
        self.assertNotIn("Book induction", self.next_task())

    def test_11_overdue_completion_is_saved_once_and_item_disappears(self):
        self.signup()
        task_id = self.create("Book induction", "once")
        self.set_clock(24, 7)
        self.assertEqual(self.complete(task_id).location, "/today")
        self.complete(task_id)
        self.complete(task_id, done="no")
        self.assertEqual(self.completions(task_id), ["2026-11-24"])
        self.assertNotIn("Book induction", self.today())

    def test_12_overdue_intention_rejects_stale_form(self):
        self.signup()
        task_id = self.create("Book induction", "once")
        self.set_clock(24, 7)
        self.complete(task_id, day="2026-11-23")
        self.assertEqual(self.completions(task_id), [])
        self.assertIn("Complete Book induction", self.today())

    def test_13_overdue_intention_is_private(self):
        self.signup()
        task_id = self.create("Private intention", "once")
        self.set_clock(24, 7)
        other = self.app.test_client()
        self.signup(other, "other@example.test")
        self.assertNotIn("Private intention", self.today(other))
        self.assertEqual(self.complete(task_id, client=other).status_code, 404)
        self.assertEqual(self.completions(task_id), [])

    def test_14_only_unfinished_past_one_off_tasks_are_overdue(self):
        self.signup()
        done = self.create("Finished intention", "once")
        self.complete(done)
        weekly = self.create("Weekly review", "weekly")
        future = self.create("Future intention", "once", starts="2026-11-25")
        self.create("Open past intention", "once")
        self.set_clock(24, 7)
        page = self.today().split('id="overdue-title"', 1)[1]
        self.assertIn("Open past intention", page)
        for title in ("Finished intention", "Weekly review", "Future intention"):
            self.assertNotIn(title, page)
        self.complete(weekly)
        self.complete(future)
        self.assertEqual(self.completions(weekly), [])
        self.assertEqual(self.completions(future), [])

    def test_15_goal_edit_updates_linked_intention_display(self):
        self.assertEqual(self.client.get("/goals").location, "/login")
        self.signup()
        task_id = self.create("Appointment", "once")
        self.assertIn(b'selected>Planning goal', self.client.get(f"/tasks/{task_id}").data)
        result = self.post(self.client, f"/goals/{self.goal_id}",
                           title="Fitness", details="Exercise consistently")
        self.assertEqual(result.location, "/goals")
        self.assertIn(b"Exercise consistently", self.client.get("/goals").data)
        self.assertIn("Goal · Fitness", self.today())

    def test_16_intentions_require_a_goal_owned_by_the_current_user(self):
        self.signup()
        self.create_goal("My goal")
        other = self.app.test_client()
        self.signup(other, email="other@example.test")
        other_goal = self.create_goal("Private goal", other)
        self.assertEqual(self.client.get(f"/goals/{other_goal}").status_code, 404)
        result = self.post(self.client, f"/goals/{other_goal}", page="/goals", title="Changed")
        self.assertEqual(result.status_code, 404)
        path = "/tasks?view=intentions"
        for goal_id in ("", other_goal):
            result = self.post(self.client, path, title="Appointment", kind="once",
                               starts="2026-11-23", at="09:30", goal_id=goal_id)
            self.assertIn(b"Choose one of your goals", result.data)
            self.assertNotIn(b"Private goal", result.data)
        with self.app.app_context():
            self.assertEqual(lifetrack.db().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

    def test_17_old_database_keeps_tasks_and_completions_after_upgrade(self):
        self.signup()
        with self.app.app_context():
            connection = lifetrack.db()
            with connection:
                connection.execute("ALTER TABLE tasks DROP COLUMN goal_id")
                connection.execute(
                    "INSERT INTO tasks VALUES (1, 1, 'Existing intention', 'once', '2026-11-23', '09:30')"
                )
                connection.execute("INSERT INTO completions VALUES (1, '2026-11-23')")
            lifetrack.initialize_database()
            lifetrack.initialize_database()
        self.assertEqual(self.completions(1), ["2026-11-23"])
        self.assertIn("Existing intention", self.today())
        goal = self.create_goal()
        result = self.post(self.client, "/tasks/1", title="Existing intention", kind="once",
                           starts="2026-11-23", at="09:30", goal_id=goal)
        self.assertEqual(result.location, "/tasks?view=intentions")
        self.assertIn("Goal · Planning goal", self.today())
        self.assertEqual(self.completions(1), ["2026-11-23"])


if __name__ == "__main__":
    print(f"Python {sys.version.split()[0]} | Flask {version('Flask')} | "
          f"Werkzeug {version('Werkzeug')} | SQLite {sqlite3.sqlite_version}", flush=True)
    unittest.main(verbosity=2)
