"""Friendly error pages for browsers, JSON errors for /api paths."""
from flask import jsonify, render_template, request

MESSAGES = {
    403: ("You don't have access to this page", "Your account does not have permission to view it."),
    404: ("We couldn't find that page", "Check the address, or go back to the start."),
    413: ("Upload is too large", "The submitted files exceed the maximum upload size limit."),
    429: ("Too many attempts", "Please wait a few minutes before trying again."),
    500: ("Something went wrong on our side", "Try again in a moment. Your data was not changed."),
}


def _handler(code):
    def handle(error):
        title, detail = MESSAGES[code]
        if request.path.startswith("/api/"):
            return jsonify(error={"code": code, "message": title}), code
        return render_template("errors/error.html", code=code, title=title, detail=detail), code

    return handle


def register(app):
    for code in MESSAGES:
        app.register_error_handler(code, _handler(code))