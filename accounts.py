"""Player accounts: sign up, log in, emails, password resets and deletion.

An account is a username, an email address and a password. Passwords are
never stored, only a salted hash of them (werkzeug's scrypt), so nobody,
including us, can read them. Being logged in is a single value in the
session cookie.

Emails are checked with a link we send (verification), and the same
kind of signed, time-limited link resets a forgotten password. Players can
separately opt in to news and offers; that box is never ticked for them.
"""

import re
import time

from functools import wraps
from urllib.parse import quote
from urllib.parse import urlparse

from flask import Blueprint
from flask import current_app
from flask import g
from flask import redirect
from flask import render_template
from flask import request
from flask import session
from itsdangerous import BadSignature
from itsdangerous import SignatureExpired
from itsdangerous import URLSafeTimedSerializer
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash

import mailer
import online_store


bp = Blueprint("accounts", __name__)

USERNAME_RULE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
# Deliberately simple: the verification email is the real check
EMAIL_RULE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
MIN_PASSWORD = 8

VERIFY_DAYS = 3
RESET_MINUTES = 60

# Slow down password guessing: after this many wrong passwords from one
# address, wait LOCKOUT_SECONDS. Kept in memory, which is enough here.
MAX_FAILED_LOGINS = 8
LOCKOUT_SECONDS = 10 * 60
_failed_logins = {}

# Limit emails we send per address, so nobody can use us to spam people
MAX_EMAILS_PER_HOUR = 5
_emails_sent = {}

# Pages that need an email on the account first (online play)
EMAIL_NEEDED_FOR = ("/online", "/friends", "/challenge")


def init_accounts(app):

    app.register_blueprint(bp)

    @app.before_request
    def load_user():
        g.user = None
        g.email = None
        user_id = session.get("user_id")
        if user_id:
            try:
                g.user = online_store.get_user(user_id)
                if g.user:
                    g.email = online_store.get_email(user_id)
            except Exception:
                # Database unreachable: play on logged out rather than crash
                app.logger.exception("Couldn't load the logged in player")
                g.user = None
            if g.user is None:
                session.pop("user_id", None)

    @app.before_request
    def ask_for_email():
        """Accounts made before emails were added: ask for one first."""
        if g.get("user") and not g.get("email") and request.path.startswith(EMAIL_NEEDED_FOR):
            return redirect("/account/email?next=" + quote(request.full_path.rstrip("?")))

    @app.context_processor
    def current_user():
        return {"current_user": g.get("user"), "current_email": g.get("email")}


def login_required(view):

    @wraps(view)
    def wrapper(*args, **kwargs):
        if not g.get("user"):
            return redirect("/login?next=" + quote(request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapper


def _safe_next(target, fallback="/online"):
    """Only follow ?next= links back into this site."""

    target = target or ""
    parts = urlparse(target)

    if target.startswith("/") and not target.startswith("//") and not parts.netloc:
        return target

    return fallback


def _log_in(user_id):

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


def _may_send_email(key):
    """Allow MAX_EMAILS_PER_HOUR per key (an IP address or an account)."""

    now = time.time()
    recent = [t for t in _emails_sent.get(key, []) if now - t < 3600]

    if len(recent) >= MAX_EMAILS_PER_HOUR:
        _emails_sent[key] = recent
        return False

    _emails_sent[key] = recent + [now]
    return True


def _valid_email(email):

    return bool(EMAIL_RULE.match(email)) and len(email) <= 254


# ---------- signed links ----------

def _serializer(purpose):

    return URLSafeTimedSerializer(current_app.secret_key, salt=f"lineup-legends-{purpose}")


def _site():

    return (current_app.config.get("SITE_URL") or request.host_url).rstrip("/")


def send_verification(user, email):

    if not _may_send_email(f"user:{user['id']}"):
        return False

    token = _serializer("verify").dumps({"u": user["id"], "e": email.lower()})
    link = f"{_site()}/verify/{token}"

    return mailer.send(
        email,
        "Confirm your email for Lineup Legends",
        f"Hi {user['username']},\n\n"
        f"Tap this link to confirm your email address:\n{link}\n\n"
        f"It works for {VERIFY_DAYS} days. If you didn't make a Lineup Legends account, "
        "you can ignore this email.\n\n"
        "Lineup Legends\nhttps://lineuplegendsgame.com",
    )


def _send_reset(user, email):

    # Part of the password hash goes in the link, so it stops working once used
    token = _serializer("reset").dumps({"u": user["id"], "p": user["password_hash"][-16:]})
    link = f"{_site()}/reset/{token}"

    return mailer.send(
        email,
        "Reset your Lineup Legends password",
        f"Hi {user['username']},\n\n"
        f"Tap this link to choose a new password:\n{link}\n\n"
        f"It works for {RESET_MINUTES} minutes and only once. If you didn't ask for this, "
        "you can ignore this email and your password stays the same.\n\n"
        "Lineup Legends\nhttps://lineuplegendsgame.com",
    )


def unsubscribe_link(user_id):
    """For news and offers emails: one tap turns them off, no login needed."""

    token = _serializer("unsubscribe").dumps(user_id)

    return f"{_site()}/unsubscribe/{token}"


# ---------- sign up and log in ----------

@bp.route("/signup", methods=["GET", "POST"])
def signup():

    next_url = _safe_next(request.values.get("next"))
    error = ""
    form = {"username": "", "email": "", "marketing": False}

    if request.method == "POST":

        form["username"] = username = request.form.get("username", "").strip()
        form["email"] = email = request.form.get("email", "").strip()
        form["marketing"] = marketing = bool(request.form.get("marketing"))
        password = request.form.get("password", "")

        if not USERNAME_RULE.match(username):
            error = "Usernames are 3 to 20 letters, numbers or underscores."
        elif not _valid_email(email):
            error = "Please enter a real email address."
        elif len(password) < MIN_PASSWORD:
            error = f"Passwords need at least {MIN_PASSWORD} characters."
        elif password.lower() in (username.lower(), email.lower()):
            error = "Your password can't be your username or email."
        elif not request.form.get("age_ok"):
            error = "You need to be 13 or older to make an account."
        elif online_store.get_user_by_email(email):
            error = "That email already has an account. Try logging in."
        else:
            user_id = online_store.create_user(username, generate_password_hash(password))
            if user_id is None:
                error = "That username is taken. Try another."
            elif not online_store.set_email(user_id, email, marketing=marketing):
                online_store.delete_user(user_id)
                error = "That email already has an account. Try logging in."
            else:
                _log_in(user_id)
                send_verification(online_store.get_user(user_id), email)
                return redirect(next_url)

    return render_template(
        "account_form.html",
        signing_up=True,
        form=form,
        error=error,
        next_url=next_url,
    )


@bp.route("/login", methods=["GET", "POST"])
def login():

    next_url = _safe_next(request.values.get("next"))
    error = ""
    form = {"username": ""}

    if request.method == "POST":

        address = request.remote_addr or "?"
        form["username"] = name = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if _too_many_attempts(address):
            error = "Too many tries. Please wait 10 minutes and try again."
        else:
            user = None
            if "@" in name:
                user = online_store.get_user_by_email(name)
            elif name:
                user = online_store.get_user_by_name(name)
            if user and check_password_hash(user["password_hash"], password):
                _failed_logins.pop(address, None)
                _log_in(user["id"])
                return redirect(next_url)
            _record_failure(address)
            error = "That username or email and password don't match."

    return render_template(
        "account_form.html",
        signing_up=False,
        form=form,
        error=error,
        next_url=next_url,
    )


@bp.route("/logout", methods=["POST"])
def logout():

    session.pop("user_id", None)

    return redirect("/")


# ---------- forgotten passwords ----------

@bp.route("/forgot", methods=["GET", "POST"])
def forgot():

    sent = False
    error = ""

    if request.method == "POST":

        email = request.form.get("email", "").strip()

        if not _valid_email(email):
            error = "Please enter the email on your account."
        elif not _may_send_email(f"ip:{request.remote_addr}"):
            error = "Too many emails asked for. Please try again in an hour."
        else:
            user = online_store.get_user_by_email(email)
            if user and _may_send_email(f"user:{user['id']}"):
                _send_reset(user, email)
            # Same answer either way, so nobody can test which emails have accounts
            sent = True

    return render_template("forgot.html", sent=sent, error=error)


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):

    try:
        data = _serializer("reset").loads(token, max_age=RESET_MINUTES * 60)
    except SignatureExpired:
        return _message("Link expired", "That reset link has expired. Ask for a new one.", "/forgot", "Send a new link")
    except BadSignature:
        return _message("Link not valid", "That reset link isn't valid. Ask for a new one.", "/forgot", "Send a new link")

    user = online_store.get_user(data.get("u"))

    if not user or user["password_hash"][-16:] != data.get("p"):
        return _message("Link already used", "That reset link has already been used. Ask for a new one if you need it.", "/forgot", "Send a new link")

    error = ""

    if request.method == "POST":

        password = request.form.get("password", "")

        if len(password) < MIN_PASSWORD:
            error = f"Passwords need at least {MIN_PASSWORD} characters."
        elif password.lower() == user["username"].lower():
            error = "Your password can't be your username."
        else:
            online_store.set_password(user["id"], generate_password_hash(password))
            # Following the link proves they own the email too
            email = online_store.get_email(user["id"])
            if email and not email["verified_at"]:
                online_store.mark_email_verified(user["id"], email["email_key"])
            _log_in(user["id"])
            return _message("Password changed", "All done. You're logged in with your new password.", "/", "Play")

    return render_template("reset.html", username=user["username"], error=error)


# ---------- email verification and preferences ----------

@bp.route("/verify/<token>")
def verify(token):

    try:
        data = _serializer("verify").loads(token, max_age=VERIFY_DAYS * 24 * 3600)
    except SignatureExpired:
        return _message("Link expired", "That link has expired. Log in and tap Resend on your account page.", "/account", "Your account")
    except BadSignature:
        return _message("Link not valid", "That link isn't valid. Log in and tap Resend on your account page.", "/account", "Your account")

    if online_store.mark_email_verified(data.get("u"), data.get("e", "")):
        return _message("Email confirmed ✓", "Thanks, your email is confirmed.", "/", "Play")

    return _message("Email changed", "That email isn't on the account any more. Check your account page.", "/account", "Your account")


@bp.route("/unsubscribe/<token>", methods=["GET", "POST"])
def unsubscribe(token):

    try:
        user_id = _serializer("unsubscribe").loads(token)
    except BadSignature:
        return _message("Link not valid", "That link isn't valid. You can change emails on your account page.", "/account", "Your account")

    if request.method == "POST":
        online_store.set_marketing(user_id, False)
        return _message("Unsubscribed", "You won't get news and offers emails any more.", "/", "Play")

    return render_template("message.html", heading="Stop news and offers?",
                           text="You'll still get emails you need, like password resets.",
                           post_label="Unsubscribe")


@bp.route("/account/email", methods=["GET", "POST"])
@login_required
def account_email():

    next_url = _safe_next(request.values.get("next"), fallback="/account")
    error = ""
    current = g.get("email")
    email = current["email"] if current else ""
    marketing = bool(current and current["marketing_opt_in"])

    if request.method == "POST":

        email = request.form.get("email", "").strip()
        marketing = bool(request.form.get("marketing"))

        if not _valid_email(email):
            error = "Please enter a real email address."
        elif not online_store.set_email(g.user["id"], email, marketing=marketing):
            error = "That email is already on another account."
        else:
            if not current or current["email_key"] != email.lower():
                send_verification(g.user, email)
            return redirect(next_url)

    return render_template(
        "email_form.html",
        email=email,
        marketing=marketing,
        adding=not current,
        error=error,
        next_url=next_url,
    )


@bp.route("/account/resend", methods=["POST"])
@login_required
def resend_verification():

    email = g.get("email")

    if email and not email["verified_at"]:
        if not send_verification(g.user, email["email"]):
            return redirect("/account?note=resend_failed")

    return redirect("/account?note=resent")


@bp.route("/account/marketing", methods=["POST"])
@login_required
def account_marketing():

    if g.get("email"):
        online_store.set_marketing(g.user["id"], bool(request.form.get("marketing")))

    return redirect("/account")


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
        email=g.get("email"),
        games_played=online_store.count_finished_games(g.user["id"]),
        note=request.args.get("note", ""),
        mail_ready=mailer.configured(),
        error=error,
    )


def _message(heading, text, link, label):

    return render_template("message.html", heading=heading, text=text, link=link, link_label=label)
