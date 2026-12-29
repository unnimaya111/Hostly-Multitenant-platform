"""Friendly error pages for browsers, JSON errors for /api paths and JSON fetch callers."""
from flask import jsonify, render_template, request
from flask_wtf.csrf import CSRFError

MESSAGES = {
    400: ("Invalid or expired request", "Refresh the page and try your request again."),
    403: ("You don't have access to this page", "Your account does not have permission to view it."),
    404: ("We couldn't find that page", "Check the address, or go back to the start."),
    413: ("Upload is too large", "The submitted files exceed the maximum upload size limit."),
    429: ("Too many attempts", "Please wait a few minutes before trying again."),
    500: ("Something went wrong on our side", "Try again in a moment. Your data was not changed."),
}


def _wants_json() -> bool:
    return (
        request.path.startswith("/api/")
        or request.is_json
        or "application/json" in (request.headers.get("Accept") or "").lower()
    )


def _json_error(code: int, title: str, detail: str, *, extra: dict | None = None):
    if request.path.startswith("/api/"):
        return jsonify(error={"code": code, "message": title}), code
    payload: dict[str, object] = {"error": f"{title}. {detail}" if detail else title, "code": code}
    if extra:
        payload.update(extra)
    return jsonify(payload), code


def _handler(code):
    def handle(error):
        title, detail = MESSAGES[code]
        if _wants_json():
            return _json_error(code, title, detail)
        return render_template("errors/error.html", code=code, title=title, detail=detail), code

    return handle


def _csrf_handler(_error):
    title = "Your security session expired"
    detail = "Refresh the page and try again."
    if _wants_json():
        return _json_error(400, title, detail, extra={"csrf_error": True})
    return render_template("errors/error.html", code=400, title=title, detail=detail), 400


def register(app):
    for code in MESSAGES:
        app.register_error_handler(code, _handler(code))
    app.register_error_handler(CSRFError, _csrf_handler)