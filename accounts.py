"""Player accounts: sign up, log in, log out and delete your account.

Accounts are just a username and a password. Passwords are never stored,
only a salted hash of them (werkzeug's scrypt), so nobody, including us,
can read them. Being logged in is a single value in the session cookie.
"""

import re
import time

from functools import wraps
from urllib.parse import urlparse

from flask import Blueprint
from flask import g
from flask import redirect
from flask import render_template
from flask import request
from flask import session
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash

import online_store


bp = Blueprint("accounts", __name__)

USERNAME_RULE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
MIN_PASSWORD = 8

# Slow down password guessing: after this many wrong passwords from one
# address, wait LOCKOUT_SECONDS. Kept in memory, which is enough here.
MAX_FAILED_LOGINS = 8
LOCKOUT_SECONDS = 10 * 60
_failed_logins = {}


def init_accounts(app):

    app.register_blueprint(bp)

    @app.before_request
    def load_user():
        g.user = None
        user_id = session.get("user_id")
        if user_id:
            try:
                g.user = online_store.get_user(user_id)
            except Exception:
                # Database unreachable: play on logged out rather than crash
                app.logger.exception("Couldn't load the logged in player")
                g.user = None
            if g.user is None:
                session.pop("user_id", None)

    @app.context_processor
    def current_user():
        return {"current_user": g.get("user")}


def login_required(view):

    @wraps(view)
    def wrapper(*args, **kwargs):
        if not g.get("user"):
            return redirect("/login?next=" + request.full_path.rstrip("?"))
        return view(*args, **kwargs)

    return wrapper


def _safe_next(target):
    """Only follow ?next= links back into this site."""

    target = target or ""
    parts = urlparse(target)

    if target.startswith("/") and not target.startswith("//") and not parts.netloc:
        return target

    return "/online"


def _log_in(user_id):

    # Keep any game in progress, but drop the old login
    session.pop("user_id", None)
    session["user_id"] = user_id
    session.permanent = True


def _too_many_attempts(address):

    count, since = _failed_logins.get(address, (0, 0))

    if time.time() - since > LOCKOUT_SECONDS:
        _failed_logins.pop(address, None)
        return False

    return count >= MAX_FAILED_LOGINS


def _record_failure(address):

    count, since = _failed_logins.get(address, (0, time.time()))
    _failed_logins[address] = (count + 1, since)


@bp.route("/signup", methods=["GET", "POST"])
def signup():

    next_url = _safe_next(request.values.get("next"))
    error = ""
    username = ""

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if not USERNAME_RULE.match(username):
            error = "Usernames are 3 to 20 letters, numbers or underscores."
        elif len(password) < MIN_PASSWORD:
            error = f"Passwords need at least {MIN_PASSWORD} characters."
        elif password.lower() == username.lower():
            error = "Your password can't be your username."
        elif not request.form.get("age_ok"):
            error = "You need to be 13 or older to make an account."
        else:
            user_id = online_store.create_user(
                username, generate_password_hash(password)
            )
            if user_id is None:
                error = "That username is taken. Try another."
            else:
                _log_in(user_id)
                return redirect(next_url)

    return render_template(
        "account_form.html",
        signing_up=True,
        username=username,
        error=error,
        next_url=next_url,
    )


@bp.route("/login", methods=["GET", "POST"])
def login():

    next_url = _safe_next(request.values.get("next"))
    error = ""
    username = ""

    if request.method == "POST":

        address = request.remote_addr or "?"
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if _too_many_attempts(address):
            error = "Too many tries. Please wait 10 minutes and try again."
        else:
            user = online_store.get_user_by_name(username) if username else None
            if user and check_password_hash(user["password_hash"], password):
                _failed_logins.pop(address, None)
                _log_in(user["id"])
                return redirect(next_url)
            _record_failure(address)
            error = "That username and password don't match."

    return render_template(
        "account_form.html",
        signing_up=False,
        username=username,
        error=error,
        next_url=next_url,
    )


@bp.route("/logout", methods=["POST"])
def logout():

    session.pop("user_id", None)

    return redirect("/")


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():

    error = ""

    if request.method == "POST":

        password = request.form.get("password", "")

        if check_password_hash(g.user["password_hash"], password):
            online_store.delete_user(g.user["id"])
            session.pop("user_id", None)
            session.pop("online_code", None)
            return redirect("/?deleted=1")

        error = "That password isn't right, so nothing was deleted."

    return render_template(
        "account.html",
        user=g.user,
        games_played=online_store.count_finished_games(g.user["id"]),
        error=error,
    )
