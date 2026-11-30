import os
import re
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, g, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__, instance_relative_config=True)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=32_768)

instance = Path(app.instance_path)
instance.mkdir(exist_ok=True)

# Keep a local fallback key so sessions can survive a restart.
key_file = instance / "secret.key"
if not key_file.exists():
    try:
        with key_file.open("x") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass

app.secret_key = os.environ.get("SECRET_KEY") or key_file.read_text()
app.config["DATABASE"] = instance / "lifetrack_v2.sqlite3"

SCHEMA = """CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL, kind TEXT NOT NULL,
    starts TEXT NOT NULL, at TEXT NOT NULL,
    goal_id INTEGER REFERENCES goals(id)
);
CREATE TABLE IF NOT EXISTS completions (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    day TEXT NOT NULL, PRIMARY KEY (task_id, day)
);"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection:
        connection.close()


def initialize_database():
    connection = db()
    connection.executescript(SCHEMA)

    
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = connection.execute("PRAGMA table_info(tasks)").fetchall()
        if all(column["name"] != "goal_id" for column in columns):
            connection.execute("ALTER TABLE tasks ADD COLUMN goal_id INTEGER REFERENCES goals(id)")


with app.app_context():
    initialize_database()


@app.before_request
def load_user():
    token = session.setdefault("csrf", secrets.token_hex(24))
    if request.method == "POST" and not secrets.compare_digest(
        token.encode(), request.form.get("csrf", "").encode()
    ):
        abort(400, "The form expired. Reload the page and try again.")

    g.user = None
    if "user" in session:
        g.user = db().execute(
            "SELECT * FROM users WHERE id = :user_id",
            {"user_id": session["user"]}
        ).fetchone()

    if not g.user and request.path not in {"/login", "/signup"} and request.endpoint not in {"home", "static", None}:
        return redirect("/login")


def field(name):
    return request.form.get(name, "").strip()


def owned_task(task_id):
    item = db().execute(
        "SELECT * FROM tasks WHERE id = :task_id AND user_id = :user_id",
        {"task_id": task_id, "user_id": g.user["id"]},
    ).fetchone()
    if item is None:
        abort(404)
    return item


@app.get("/")
def home():
    return render_template("index.html", page="Home")


@app.route("/signup", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
@app.route("/profile", methods=["GET", "POST"])
def account():
    mode = request.path[1:]

    if request.method == "POST":
        name = field("name")
        email = field("email").lower()
        password = request.form.get("password", "")

        if mode == "login":
            user = db().execute(
                "SELECT * FROM users WHERE email = :email",
                {"email": email}
            ).fetchone()
            if user and len(password) <= 128 and check_password_hash(user["password"], password):
                session.clear()
                session["user"] = user["id"]
                return redirect("/today")
            flash("Email or password is incorrect.")
        else:
            current = request.form.get("current_password", "")
            if not 1 <= len(name) <= 60 or len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                flash("Enter a name and a valid email address.")
            elif (mode == "signup" or password) and not 8 <= len(password) <= 128:
                flash("Use 8 to 128 characters for your password.")
            elif mode == "profile" and (len(current) > 128 or not check_password_hash(g.user["password"], current)):
                flash("Enter your current password to save changes.")
            else:
                try:
                    with db():
                        if mode == "signup":
                            result = db().execute(
                                "INSERT INTO users(name,email,password) VALUES (:name, :email, :password)",
                                {"name": name, "email": email, "password": generate_password_hash(password)},
                            )
                        else:
                            hashed = generate_password_hash(password) if password else g.user["password"]
                            db().execute(
                                "UPDATE users SET name=:name, email=:email, password=:password WHERE id=:user_id",
                                {"name": name, "email": email, "password": hashed, "user_id": g.user["id"]},
                            )
                except sqlite3.IntegrityError:
                    flash("That email address is already in use.")
                else:
                    if mode == "signup":
                        session.clear()
                        session["user"] = result.lastrowid
                        return redirect("/today")
                    flash("Profile updated.")
                    return redirect("/profile")

    titles = {"signup": "Sign up", "login": "Log in", "profile": "Profile"}
    return render_template("index.html", page=titles[mode], mode=mode)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")


def now_local():
    return datetime.now(ZoneInfo("Europe/London"))


def user_goals():
    return db().execute(
        "SELECT * FROM goals WHERE user_id=? ORDER BY title COLLATE NOCASE, id",
        (g.user["id"],),
    ).fetchall()


@app.route("/goals", methods=["GET", "POST"])
@app.route("/goals/<int:goal_id>", methods=["GET", "POST"])
def goals(goal_id=None):
    goals = user_goals()
    goal = next((row for row in goals if row["id"] == goal_id), None)
    if goal_id is not None and goal is None:
        abort(404)

    if request.method == "POST":
        title = field("title")
        details = field("details")
        if 1 <= len(title) <= 100 and len(details) <= 500:
            with db():
                if goal is None:
                    db().execute(
                        "INSERT INTO goals(user_id, title, details) VALUES (?, ?, ?)",
                        (g.user["id"], title, details),
                    )
                else:
                    db().execute(
                        "UPDATE goals SET title=?, details=? WHERE id=? AND user_id=?",
                        (title, details, goal_id, g.user["id"]),
                    )
            flash("Goal saved.")
            return redirect("/goals")
        flash("Enter a goal name of up to 100 characters and details of up to 500 characters.")

    return render_template("index.html", page="Goals", goals=goals, goal=goal)


@app.route("/tasks", methods=["GET", "POST"])
@app.route("/tasks/<int:item_id>", methods=["GET", "POST"])
def tasks(item_id=None):
    item = owned_task(item_id) if item_id else None
    intentions = item["kind"] == "once" if item else request.args.get("view") == "intentions"
    view = "intentions" if intentions else "habits"
    goals = user_goals() if intentions else []

    if request.method == "POST":
        title = field("title")
        kind = field("kind")
        selected_goal = field("goal_id")
        goal_id = next((goal["id"] for goal in goals if str(goal["id"]) == selected_goal), None)
        if intentions and goal_id is None:
            flash("Choose one of your goals for this intention.")
        elif save_task(item, intentions, title, kind, goal_id):
            flash("Intention saved." if intentions else "Habit saved.")
            return redirect(f"/tasks?view={view}")

    rows = db().execute(
        """SELECT tasks.*, goals.title AS goal_title FROM tasks
           LEFT JOIN goals ON goals.id=tasks.goal_id AND goals.user_id=tasks.user_id
           WHERE tasks.user_id=:user_id ORDER BY starts, at""",
        {"user_id": g.user["id"]},
    ).fetchall()
    items = [row for row in rows if (row["kind"] == "once") == intentions]

    return render_template(
        "index.html",
        page="Intentions" if intentions else "Habits",
        items=items,
        item=item,
        goals=goals,
        today=now_local().date().isoformat(),
        view=view,
    )


def save_task(item, intentions, title, kind, goal_id):
    try:
        starts = date.fromisoformat(field("starts"))
        if starts.year == 9999:
            raise ValueError
        at = time.fromisoformat(field("at"))
        if not 1 <= len(title) <= 100 or kind not in ("once", "daily", "weekly"):
            raise ValueError
        if (kind == "once") != intentions:
            raise ValueError

        values = {
            "title": title, "kind": kind, "starts": starts.isoformat(),
            "at": at.strftime("%H:%M"), "task_id": item["id"] if item else None,
            "user_id": g.user["id"], "goal_id": goal_id,
        }
        with db():
            if item:
                db().execute(
                    "UPDATE tasks SET title=:title, kind=:kind, starts=:starts, at=:at, goal_id=:goal_id WHERE id=:task_id",
                    values,
                )
                if item["kind"] != kind:
                    db().execute("DELETE FROM completions WHERE task_id=:task_id", values)
            else:
                db().execute(
                    "INSERT INTO tasks(title,kind,starts,at,user_id,goal_id) VALUES (:title, :kind, :starts, :at, :user_id, :goal_id)",
                    values,
                )
    except (ValueError, sqlite3.IntegrityError):
        flash("Enter a task name, date and time.")
        return False
    return True


@app.post("/tasks/<int:item_id>/delete")
def delete_task(item_id):
    task = owned_task(item_id)
    with db():
        db().execute("DELETE FROM tasks WHERE id=:task_id", {"task_id": item_id})
    is_intention = task["kind"] == "once"
    flash("Intention deleted." if is_intention else "Habit deleted.")
    return redirect("/tasks?view=intentions" if is_intention else "/tasks?view=habits")


def occurrence(task, day):
    start = date.fromisoformat(task["starts"])
    if task["kind"] == "once":
        return start if start >= day else None
    first = max(start, day)
    if task["kind"] == "weekly":
        # Advance to the weekday on which the habit originally started.
        first += timedelta(days=(start.weekday() - first.weekday()) % 7)
    return first


def is_overdue_intention(task, day):
    return task["kind"] == "once" and task["starts"] < day.isoformat()


@app.get("/today")
def today():
    now = now_local()
    day = now.date()
    rows = db().execute(
        """SELECT tasks.*, goals.title AS goal_title, EXISTS(
            SELECT 1 FROM completions WHERE task_id=tasks.id
              AND (day=:day OR tasks.kind='once')
        ) AS done FROM tasks
        LEFT JOIN goals ON goals.id=tasks.goal_id AND goals.user_id=tasks.user_id
        WHERE tasks.user_id=:user_id ORDER BY tasks.at, tasks.id""",
        {"day": day.isoformat(), "user_id": g.user["id"]},
    ).fetchall()

    due, upcoming = [], []
    for task in rows:
        when = occurrence(task, day)
        if when == day:
            due.append(task)
        # A task can stay on today's list after its time has passed.
        if when == day and (task["done"] or task["at"] < now.strftime("%H:%M")):
            when = occurrence(task, day + timedelta(days=1))
        if when and not (task["kind"] == "once" and task["done"]):
            upcoming.append((when, task["at"], task["id"], task))

    overdue = sorted(
        (task for task in rows if is_overdue_intention(task, day) and not task["done"]),
        key=lambda task: (task["starts"], task["at"], task["id"]),
    )
    return render_template(
        "index.html",
        page="Today",
        overdue=overdue,
        due=due,
        next_task=min(upcoming, default=None),
        day=day,
        finished=sum(task["done"] for task in due),
    )


@app.post("/tasks/<int:item_id>/complete")
def complete(item_id):
    task = owned_task(item_id)
    day = now_local().date()
    values = {"task_id": item_id, "day": day.isoformat(), "kind": task["kind"]}
    overdue = is_overdue_intention(task, day)
    if field("day") != values["day"] or (not overdue and occurrence(task, day) != day):
        flash("That task is no longer on today's list.")
        return redirect("/today")

    action = field("done")
    if action not in {"yes", "no"}:
        abort(400, "Choose Mark done or Undo.")

    if overdue and action == "no":
        return redirect("/today")

    with db():
        if action == "yes":
            db().execute(
                """INSERT OR IGNORE INTO completions(task_id, day)
                SELECT :task_id, :day WHERE NOT EXISTS (
                    SELECT 1 FROM completions WHERE task_id=:task_id AND (:kind='once' OR day=:day)
                )""",
                values,
            )
        else:
            sql = "DELETE FROM completions WHERE task_id=:task_id AND (:kind='once' OR day=:day)"
            db().execute(sql, values)

    return redirect("/today")


if __name__ == "__main__":
    app.run()