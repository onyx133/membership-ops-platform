"""Local storefront, dashboard, and API."""

import csv
import hmac
import io
import os
import secrets
from pathlib import Path
from uuid import uuid4

from flask import Flask, Response, abort, flash, get_flashed_messages, jsonify
from flask import redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

from .analytics import build_insights
from .operations import ConflictError, Operations


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def money(amount_minor, currency="USD"):
    amount = int(amount_minor or 0)
    major, minor = divmod(abs(amount), 100)
    sign = "-" if amount < 0 else ""
    unit = "$" if currency == "USD" else f"{currency} "
    return f"{sign}{unit}{major:,}.{minor:02d}"


def integer(body, field):
    value = body.get(field)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{field} must be an integer.")
    try:
        result = int(value)
    except ValueError as error:
        raise ValueError(f"{field} must be an integer.") from error
    if not 0 <= result <= 2**63 - 1:
        raise ValueError(f"{field} is out of range.")
    return result


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        DATABASE=os.environ.get("MEMBEROPS_DB", Path(app.instance_path) / "memberops.sqlite3"),
        SEED_DEMO=os.environ.get("MEMBEROPS_SEED", "1") == "1",
        SECRET_KEY=os.environ.get("MEMBEROPS_SESSION_KEY") or secrets.token_bytes(32),
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=16384,
        MAX_FORM_MEMORY_SIZE=16384,
        MAX_FORM_PARTS=32,
    )
    if config is not None:
        app.config.update(config)
    database = Path(app.config["DATABASE"])
    database.parent.mkdir(parents=True, exist_ok=True)
    ops = Operations(database)
    ops.initialize()
    if app.config["SEED_DEMO"]:
        ops.seed_demo()
    app.extensions["memberops"] = ops
    app.jinja_env.globals["request_key"] = lambda: str(uuid4())
    app.jinja_env.filters["money"] = money

    @app.before_request
    def protect_writes():
        if request.method == "POST":
            token = request.headers.get("X-CSRF-Token", "") if request.is_json else request.form.get("csrf_token", "")
            expected = session.get("csrf")
            if not expected or not hmac.compare_digest(expected.encode(), token.encode()):
                abort(403, "Refresh the page or request a new API session before trying again.")

    @app.after_request
    def response_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.is_json or request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return error

    def common():
        return {
            "csrf_token": csrf_token(),
            "notice": next(iter(get_flashed_messages()), None),
            "plans": ops.list_plans(),
            "customers": ops.list_customers(),
            "orders": ops.list_orders(),
        }

    @app.get("/")
    def dashboard():
        return render_template(
            "dashboard.html", **common(), overview=ops.overview(), subscriptions=ops.list_subscriptions(),
            jobs=ops.list_jobs(), events=ops.list_events(), insights=build_insights(ops.export_sales()),
        )

    @app.get("/store")
    def storefront():
        context = common()
        focus = request.args.get("order", type=int)
        context["focus_order"] = next((item for item in context["orders"] if item["id"] == focus), None)
        return render_template("storefront.html", **context)

    @app.get("/health")
    def health():
        ops.overview()
        return jsonify(status="ready")

    @app.get("/api/session")
    def api_session():
        return jsonify(csrf_token=csrf_token())

    readers = {
        "summary": ops.overview, "customers": ops.list_customers, "plans": ops.list_plans,
        "orders": ops.list_orders, "subscriptions": ops.list_subscriptions,
        "jobs": ops.list_jobs, "activity": ops.list_events,
        "insights": lambda: build_insights(ops.export_sales()),
    }

    @app.get("/api/<resource>")
    def read_resource(resource):
        read = readers.get(resource)
        if read is None:
            abort(404, "Unknown API resource.")
        return jsonify(read())

    @app.get("/reports/sales.csv")
    def sales_report():
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(("date", "customer_id", "amount_minor"))
        for row in ops.export_sales():
            writer.writerow((row["date"], row["customer_id"], row["amount_minor"]))
        return Response(stream.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="memberops-sales.csv"'})

    def finish(action, message, *, focus_order=False, created=False):
        body = request.get_json() if request.is_json else request.form
        if request.is_json and not isinstance(body, dict):
            abort(400, "Send a JSON object.")
        endpoint = "storefront" if body.get("return_to") == "store" else "dashboard"
        try:
            value = action(body)
        except (ValueError, KeyError) as error:
            status = 400
            if isinstance(error, ConflictError):
                status = 409
            elif isinstance(error, KeyError):
                status = 404
            detail = "The requested record was not found." if status == 404 else str(error)
            if request.is_json:
                return jsonify(error=detail), status
            flash(detail)
            return redirect(url_for(endpoint), code=303)
        if request.is_json:
            return jsonify(value), 201 if created else 200
        flash(message(value) if callable(message) else message)
        query = {"order": value["id"]} if focus_order and endpoint == "storefront" else {}
        return redirect(url_for(endpoint, **query), code=303)

    @app.post("/customers")
    def customer_create():
        return finish(lambda body: ops.create_customer(body.get("name", "")), "Customer added.", created=True)

    @app.post("/plans")
    def plan_create():
        return finish(
            lambda body: ops.create_plan(
                body.get("name", ""), integer(body, "duration_days"), integer(body, "amount_minor")
            ),
            "Plan added to the storefront.", created=True,
        )

    @app.post("/orders")
    def checkout():
        return finish(
            lambda body: ops.create_order(integer(body, "customer_id"), integer(body, "plan_id"), body.get("request_id", "")),
            "Order saved. Use demo payment to activate the membership.", focus_order=True,
        )

    @app.post("/orders/<int:order_id>/payment")
    def demo_payment(order_id):
        return finish(
            lambda body: ops.record_payment(
                order_id, body.get("event_id", ""), integer(body, "amount_minor"), currency=body.get("currency", "USD")
            ),
            "Payment recorded. The membership is available in Operations.", focus_order=True,
        )

    @app.post("/subscriptions/<int:subscription_id>/renew")
    def renewal_create(subscription_id):
        return finish(
            lambda body: ops.queue_renewal(subscription_id, body.get("request_id", "")),
            "Renewal queued. Run a worker pass to apply it.",
        )

    @app.post("/jobs/run")
    def worker_run():
        return finish(
            lambda body: ops.run_worker(),
            lambda result: f"Worker finished. {result['applied']} applied, {result['expired']} expired.",
        )

    return app
