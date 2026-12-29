"""Stage 1 redesign checks: shared shell, visual tokens, topbar notification bell, and 12h AM/PM formatting."""
import html as html_lib
import re
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import Visitor, VisitorNotification
from app.models.base import utcnow
from app.security.tenancy import visitor_context
from app.services.timefmt import format_date_readable, format_datetime_12h, format_time_12h
from tests.conftest import PASSWORD, login_staff


def _register_visitor(client, email="vis1@example.test", name="Vis One"):
    res = client.post(
        "/visitor/register",
        data={
            "full_name": name,
            "email": email,
            "phone": "+919876543210",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert res.status_code == 302


def _extract_nav_labels(html: str) -> list[str]:
    nav_block = html.split('id="workspace-nav"', 1)[1].split("</nav>", 1)[0]
    return [
        re.sub(r"\s+", " ", html_lib.unescape(label)).strip()
        for label in re.findall(r"<a\b[^>]*>(.*?)</a>", nav_block)
    ]


def test_timefmt_12h_ampm_and_timezone_conversion():
    assert format_time_12h(time(0, 5)) == "12:05 AM"
    assert format_time_12h(time(9, 0)) == "9:00 AM"
    assert format_time_12h(time(12, 0)) == "12:00 PM"
    assert format_time_12h(time(13, 30)) == "1:30 PM"
    assert format_time_12h("17:30") == "5:30 PM"
    assert format_date_readable(date(2026, 12, 26)) == "26 Dec 2026"

    utc_moment = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    assert format_datetime_12h(utc_moment, "Asia/Kolkata", include_tz=True) == "26 Dec 2026, 5:30 PM IST"
    assert format_datetime_12h(utc_moment, "America/New_York", include_tz=True) == "26 Dec 2026, 7:00 AM EST"


def test_visual_tokens_css_has_light_teal_visitor_and_responsive_900px(client):
    tokens_css = client.get("/static/css/tokens.css").get_data(as_text=True)
    layouts_css = client.get("/static/css/layouts.css").get_data(as_text=True)
    components_css = client.get("/static/css/components.css").get_data(as_text=True)

    assert "--role-visitor: #16756e;" in tokens_css
    assert "--role-platform: #12303a;" in tokens_css
    assert "--role-assistant: #5b4b8a;" in tokens_css
    assert "--teal: #0b5f58;" in tokens_css
    assert "#16756e" in layouts_css
    assert "@media (max-width: 900px)" in layouts_css
    assert "cursor: default" in components_css
    assert ".notif-bell-panel" in components_css


def test_shared_shell_topbar_single_active_nav_and_bell_across_all_portals(client, app, seed):
    co = seed.company("shell-co", status="active", name="Shell Co")
    seed.application(co, "approved")
    seed.staff(co, "admin@shell.test", "company_admin", name="Admin Shell")
    seed.staff(co, None, "receptionist", name="Rec Shell", login_id="recshell")
    mgr = seed.manager("plat@shell.test")

    # 1. Company Admin
    adm_c = app.test_client()
    login_staff(adm_c, "shell-co", "admin@shell.test")
    adm_html = adm_c.get("/c/shell-co/app/overview").get_data(as_text=True)
    assert 'class="workspace-topbar"' in adm_html
    assert 'id="notif-bell-btn"' in adm_html
    assert 'aria-label="Notifications (no unread notifications)"' in adm_html
    assert "You are all caught up." in adm_html
    assert adm_html.count('aria-current="page"') == 1

    # 2. Receptionist
    rec_c = app.test_client()
    login_staff(rec_c, "shell-co", login_id="recshell", login_role="receptionist")
    rec_html = rec_c.get("/c/shell-co/app/today").get_data(as_text=True)
    assert 'class="workspace-topbar"' in rec_html
    assert 'id="notif-bell-btn"' in rec_html
    assert "You are all caught up." in rec_html
    assert rec_html.count('aria-current="page"') == 1

    # 3. Platform Admin
    plat_c = app.test_client()
    assert plat_c.post("/platform/login", data={"email": "plat@shell.test", "password": PASSWORD}).status_code == 302
    assert mgr is not None
    plat_html = plat_c.get("/platform/").get_data(as_text=True)
    assert 'class="workspace-topbar"' in plat_html
    assert 'id="notif-bell-btn"' in plat_html
    assert "You are all caught up." in plat_html
    assert plat_html.count('aria-current="page"') == 1

    # 4. Visitor (preserves exact 5 sidebar items & order + live owner-only bell)
    v1_c = app.test_client()
    _register_visitor(v1_c, "v1@shell.test", "Visitor One")
    v2_c = app.test_client()
    _register_visitor(v2_c, "v2@shell.test", "Visitor Two")

    v1_empty = v1_c.get("/visitor/book").get_data(as_text=True)
    assert _extract_nav_labels(v1_empty) == [
        "Dashboard",
        "Book a visit",
        "Vacancies",
        "Find a company",
        "Profile & security",
    ]
    assert 'aria-label="Notifications (no unread notifications)"' in v1_empty
    assert 'class="notif-bell-badge num"' not in v1_empty
    assert "You are all caught up." in v1_empty
    assert v1_empty.count('aria-current="page"') == 1

    # Seed two notifications for Visitor 1
    v1_id = seed.read(lambda: db.session.scalar(select(Visitor.id).where(Visitor.email == "v1@shell.test")))
    with app.app_context(), visitor_context(v1_id):
        now_utc = utcnow()
        n1 = VisitorNotification(
            visitor_id=v1_id,
            company_id=co,
            category="appointment",
            title="First alert",
            message="Older message",
            created_at=now_utc - timedelta(minutes=5),
        )
        n2 = VisitorNotification(
            visitor_id=v1_id,
            company_id=co,
            category="appointment",
            title="Latest alert",
            message="Newest message",
            created_at=now_utc,
        )
        db.session.add_all([n1, n2])
        db.session.commit()
        n1_id = n1.id

    v1_unread_html = v1_c.get("/visitor/book").get_data(as_text=True)
    assert 'aria-label="Notifications (2 unread)"' in v1_unread_html
    assert '<span class="notif-bell-badge num" aria-hidden="true">2</span>' in v1_unread_html
    assert v1_unread_html.index("Latest alert") < v1_unread_html.index("First alert")

    # Visitor 2 cannot see or mark Visitor 1's notification
    v2_html = v2_c.get("/visitor/").get_data(as_text=True)
    assert "Latest alert" not in v2_html
    assert v2_c.post(f"/visitor/notifications/{n1_id}/read").status_code == 404

    # Visitor 1 marks one read then marks all read, staying on /visitor/book when next is provided
    assert v1_c.post(f"/visitor/notifications/{n1_id}/read", data={"next": "/visitor/book"}).status_code == 302
    v1_one_left = v1_c.get("/visitor/book").get_data(as_text=True)
    assert 'aria-label="Notifications (1 unread)"' in v1_one_left

    mark_all = v1_c.post("/visitor/notifications/read-all", data={"next": "/visitor/book"})
    assert mark_all.status_code == 302 and mark_all.headers["Location"].endswith("/visitor/book")
    v1_after_all = v1_c.get("/visitor/book").get_data(as_text=True)
    assert 'aria-label="Notifications (no unread notifications)"' in v1_after_all
    assert 'class="notif-bell-badge num"' not in v1_after_all


def test_phase1_friendly_datetimes_action_mapping_timezone_notice_and_nav_controls(client, app, seed):
    from app.models import Company
    from app.services.audit import humanize_audit_action
    from app.services.timefmt import (
        format_friendly_datetime,
        format_slot_window,
        format_time_range_12h,
        short_tz_label,
    )

    # 1. Phone-style friendly dates/times across zones & midnight boundaries; never raw "+0330" or "(UTC)"
    ref_utc = datetime(2026, 12, 27, 20, 0, tzinfo=UTC)  # 28 Dec 1:30 AM IST; 27 Dec 3:00 PM EST
    assert format_friendly_datetime(ref_utc, "Asia/Kolkata", reference_now=ref_utc) == "Today, 1:30 AM"
    assert format_friendly_datetime(datetime(2026, 12, 27, 17, 30, tzinfo=UTC), "Asia/Kolkata", reference_now=ref_utc) == "Yesterday, 11:00 PM"
    assert format_friendly_datetime(datetime(2026, 12, 25, 11, 30, tzinfo=UTC), "Asia/Kolkata", include_tz=True, reference_now=ref_utc) == "25 Dec, 5:00 PM IST"
    assert format_friendly_datetime(datetime(2026, 12, 28, 9, 30, tzinfo=UTC), "UTC", include_tz=True, reference_now=ref_utc) == "28 Dec, 9:30 AM"
    assert format_time_range_12h(time(9, 30), time(10, 0)) == "9:30 – 10:00 AM"
    assert format_slot_window(date(2026, 12, 28), time(9, 30), time(10, 0), tz_name="Asia/Kolkata", reference_now=ref_utc) == "Today, 9:30 – 10:00 AM"
    assert short_tz_label("Asia/Tehran") == "IRST"
    assert short_tz_label("Asia/Kolkata") == "IST"

    # 2. Action code humanization + safe unknown fallback
    assert humanize_audit_action("staff.login_succeeded") == "Staff signed in"
    assert humanize_audit_action("staff.logout") == "Staff signed out"
    assert humanize_audit_action("platform.login_succeeded") == "Platform admin signed in"
    assert humanize_audit_action("visitor.logout") == "Visitor signed out"
    fallback = humanize_audit_action("custom_module.weird_action_code")
    assert "." not in fallback and "_" not in fallback and "weird action code" in fallback

    # 3. Stored mismatched company timezone is NOT silently overwritten, but Hours shows a gentle notice
    co_id = seed.company("blr-co", status="active", name="Bengaluru Co")
    seed.application(co_id, status="approved")
    seed.staff(co_id, "admin@blr.test", "company_admin", name="Blr Admin")
    with app.app_context():
        co = db.session.get(Company, co_id)
        co.timezone = "Asia/Tehran"
        db.session.commit()

    adm = app.test_client()
    login_staff(adm, "blr-co", "admin@blr.test")
    hours_html = adm.get("/c/blr-co/app/hours").get_data(as_text=True)
    assert "Iran Standard Time (IRST" in hours_html or "Asia/Tehran" in hours_html
    assert "company country is India" in hours_html
    assert 'data-use-device-tz="timezone"' in hours_html
    assert seed.read(lambda: db.session.get(Company, co_id).timezone) == "Asia/Tehran"

    # 4. Company Admin overview feed & Platform audit render no raw action codes; back/forward arrows & spacing tokens present
    ov_html = adm.get("/c/blr-co/app/overview").get_data(as_text=True)
    assert "Staff signed in" in ov_html
    assert "staff.login_succeeded" not in ov_html
    assert 'aria-label="Go back"' in ov_html and 'aria-label="Go forward"' in ov_html

    tokens_css = client.get("/static/css/tokens.css").get_data(as_text=True)
    components_css = client.get("/static/css/components.css").get_data(as_text=True)
    assert "--gap-section: 34px;" in tokens_css
    assert "padding-bottom: 130px;" in components_css
    assert "min-width: 170px;" in components_css
