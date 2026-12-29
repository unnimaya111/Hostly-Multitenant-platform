"""Deterministic offline fake provider for Stage 8.1+ and automated tests (zero Gemini calls)."""
import json
import re
from decimal import Decimal

from app.ai.actions import DEPARTMENT_ALIAS_GROUPS
from app.ai.gateway import ActionProposal, AssistantPrompt, GatewayResponse
from app.ai.multilingual import (
    localize_guide_content,
    localize_system_text,
    resolve_relative_date_hint,
    translate_to_canonical_query,
)

_STRUCTURED_ACTION_RE = re.compile(r"^action:([a-z0-9_]+)(?:\s+(\{.*\}))?\s*$", re.IGNORECASE)
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_TIME_24_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")
_TIME_AMPM_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE)
_REF_RE = re.compile(r"\b(APT-[A-Z0-9]{4,24})\b", re.IGNORECASE)
_COMPANY_RE = re.compile(r"(?:company|slug)\s*[:= ]\s*([a-z0-9-]+)", re.IGNORECASE)
_DEPT_PREFIX_RE = re.compile(
    r"(?:department|dept|ഡിപ്പാർട്ട്മെന്റ്)\s*[:= ]\s*([A-Za-z0-9 &_-]{2,60}?)"
    r"(?=\s+(?:on|at|for|date|time|slug|company|purpose)\b|$)"
    r"|\b([A-Za-z0-9 &_-]{2,40}?)\s+(?:department|dept)\b",
    re.IGNORECASE,
)
_PURPOSE_RE = re.compile(r"(?:purpose|reason|for visit)\s*[:=]\s*(.+)$", re.IGNORECASE)

_STATIC_DEPARTMENT_MAP: dict[str, str] = {
    "hr": "Human Resources",
    "h r": "Human Resources",
    "human resources": "Human Resources",
    "എച്ച്ആർ": "Human Resources",
    "എച്ച് ആർ": "Human Resources",
    "it": "IT & Security",
    "i t": "IT & Security",
    "it & security": "IT & Security",
    "information technology": "IT & Security",
    "ഐടി": "IT & Security",
    "finance": "Finance",
    "accounts": "Finance",
    "ഫിനാൻസ്": "Finance",
    "customer support": "Customer Support",
    "support": "Customer Support",
    "കസ്റ്റമർ സപ്പോർട്ട്": "Customer Support",
    "engineering": "Engineering",
    "എഞ്ചിനീയറിംഗ്": "Engineering",
    "sales": "Sales",
    "സെയിൽസ്": "Sales",
    "operations": "Operations",
    "ops": "Operations",
    "ഓപ്പറേഷൻസ്": "Operations",
    "administration": "Administration",
    "അഡ്മിനിസ്ട്രേഷൻ": "Administration",
    "legal": "Legal",
    "ലീഗൽ": "Legal",
    "marketing": "Marketing",
    "മാർക്കറ്റിംഗ്": "Marketing",
    "facilities": "Facilities",
    "ഫസിലിറ്റീസ്": "Facilities",
    "procurement": "Procurement",
    "പ്രൊക്യുർമെന്റ്": "Procurement",
}

_TERMINAL_ASSIST_RE = re.compile(
    r"(?:^Appointment request APT-|^അപ്പോയിന്റ്മെന്റ് അഭ്യർത്ഥന APT-|"
    r"cancelled\. No changes|റദ്ദാക്കി\.|"
    r"^Appointment APT-.*cancelled\.$|^APT-.*അപ്പോയിന്റ്മെന്റ് റദ്ദാക്കി)",
    re.IGNORECASE,
)

_BOOKING_FLOW_CUE_RE = re.compile(
    r"(?:appointment|appointments|\bslot\b|\bslots\b|\bbook\b|\bbooking\b|"
    r"\brequest\b|\bschedule\b|available slots|which department|which date|"
    r"അപ്പോയിന്റ്മെന്റ്|ഏത് ഡിപ്പാർട്ട്മെന്റ്|ലഭ്യമായ സമയങ്ങൾ|ഏത് തീയതി|"
    r"\bnaale\b|\bnale\b|\bvenam\b|\bvenum\b|\bundo\b|\bindo\b)",
    re.IGNORECASE,
)


def _extract_time_slot(text: str) -> str | None:
    m24 = _TIME_24_RE.search(text)
    if m24:
        hh, mm = m24.group(1).split(":")
        hour = int(hh)
        minute = int(mm)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    m_ampm = _TIME_AMPM_RE.search(text)
    if m_ampm:
        hour = int(m_ampm.group(1))
        minute = int(m_ampm.group(2) or 0)
        suffix = m_ampm.group(3).lower()
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            if suffix == "pm" and hour != 12:
                hour += 12
            elif suffix == "am" and hour == 12:
                hour = 0
            return f"{hour:02d}:{minute:02d}"
    return None


def _match_alias_in_text(text: str, *, allow_short_it: bool = False) -> str | None:
    stripped = re.sub(r"[.!?,]+", " ", text).strip()
    low = " ".join(stripped.lower().split())

    # Guard pronoun "it" ("book it", "cancel it") unless unambiguous ("IT", standalone "it", "IT dept", etc.).
    is_bare_short = low in {"it", "it please", "it dept", "it department", "it venam", "it aanu"}
    has_upper_it = bool(re.search(r"(?<![A-Za-z])IT(?![A-Za-z])", text))

    # Longest keys first
    for key in sorted(_STATIC_DEPARTMENT_MAP.keys(), key=len, reverse=True):
        if key == "it" and not (allow_short_it or is_bare_short or has_upper_it):
            continue
        if key.isascii():
            # Allow Manglish locative suffix like HRil or HR-il
            if re.search(rf"(?<![a-z0-9]){re.escape(key)}(?:il|ൽ|nte|kku)?(?![a-z0-9])", low):
                return _STATIC_DEPARTMENT_MAP[key]
        elif key in text:
            return _STATIC_DEPARTMENT_MAP[key]
    return None


def _extract_dept_name(
    text: str,
    company_departments: tuple[str, ...] = (),
    *,
    allow_short_reply: bool = False,
) -> str | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    low = " ".join(re.sub(r"[.!?,]+", " ", cleaned.lower()).split())

    # 1. Explicit key-value prefix or "<X> department"
    m_pref = _DEPT_PREFIX_RE.search(cleaned)
    if m_pref:
        picked = (m_pref.group(1) or m_pref.group(2) or "").strip()
        # Exclude question boilerplate like "Which department" / "a department" / "what department"
        if picked.lower() not in {"which", "what", "a", "the", "any", "some", "my", "this", "that"}:
            if picked.lower() in _STATIC_DEPARTMENT_MAP:
                return _STATIC_DEPARTMENT_MAP[picked.lower()]
            return picked

    # 2. Match against the company's actual active departments dynamically (exact or alias-mapped)
    if company_departments:
        for dept in sorted(company_departments, key=len, reverse=True):
            d_low = dept.lower()
            if re.search(rf"(?<![a-z0-9]){re.escape(d_low)}(?:il|ൽ)?(?![a-z0-9])", low):
                return dept
        alias_hit = _match_alias_in_text(cleaned, allow_short_it=allow_short_reply)
        if alias_hit:
            # Resolve to actual matching company department name if one matches by alias group
            cand_group = next(
                (grp for grp in DEPARTMENT_ALIAS_GROUPS if alias_hit.lower() in grp),
                (alias_hit.lower(),),
            )
            for dept in company_departments:
                if dept.lower() in cand_group or any(c in dept.lower() for c in cand_group):
                    return dept
            return alias_hit

    # 3. Fallback to standard known Hostly department names/abbreviations + Malayalam script names
    return _match_alias_in_text(cleaned, allow_short_it=allow_short_reply)


def _recent_workflow_turns(prompt: AssistantPrompt) -> list[tuple[str, str]]:
    """Slice prompt.history from after the latest completed action/refusal."""
    turns: list[tuple[str, str]] = []
    for turn in prompt.history:
        if turn.role != "user" and _TERMINAL_ASSIST_RE.search(turn.content):
            turns.clear()
            continue
        turns.append((turn.role, turn.content))
    return turns


def _reconstruct_booking_state(prompt: AssistantPrompt) -> dict[str, object]:
    recent = _recent_workflow_turns(prompt)
    hist_user_texts = [content for role, content in recent if role == "user"]
    all_recent_texts = [content for _role, content in recent]

    msg = prompt.user_message.strip()
    canon_msg = translate_to_canonical_query(msg).lower()
    hist_canon = translate_to_canonical_query(" ".join(all_recent_texts)).lower()

    in_booking = (
        ("cancel" not in canon_msg and "reschedule" not in canon_msg)
        and (
            bool(_BOOKING_FLOW_CUE_RE.search(msg))
            or bool(_BOOKING_FLOW_CUE_RE.search(canon_msg))
            or bool(_BOOKING_FLOW_CUE_RE.search(" ".join(all_recent_texts)))
            or bool(_BOOKING_FLOW_CUE_RE.search(hist_canon))
        )
    )

    # Latest explicit/relative date: current turn wins, then walk backwards through prior user turns.
    resolved_date = resolve_relative_date_hint(msg)
    if not resolved_date:
        for prev in reversed(hist_user_texts):
            resolved_date = resolve_relative_date_hint(prev)
            if resolved_date:
                break

    # Latest department: current turn wins (allows short "HR", "IT", "Finance", etc.), else prior turns.
    dept_name = _extract_dept_name(
        msg,
        prompt.company_departments,
        allow_short_reply=len(msg.split()) <= 4,
    )
    if not dept_name:
        for prev in reversed(hist_user_texts):
            dept_name = _extract_dept_name(
                prev,
                prompt.company_departments,
                allow_short_reply=len(prev.split()) <= 4,
            )
            if dept_name:
                break

    company_slug = prompt.company_slug
    if not company_slug:
        for src in [msg, *reversed(hist_user_texts)]:
            cm = _COMPANY_RE.search(src)
            if cm:
                company_slug = cm.group(1).lower()
                break

    purpose_m = _PURPOSE_RE.search(msg)
    purpose = purpose_m.group(1).strip() if purpose_m else None
    if not purpose:
        for prev in reversed(hist_user_texts):
            pm = _PURPOSE_RE.search(prev)
            if pm:
                purpose = pm.group(1).strip()
                break

    return {
        "in_booking": in_booking,
        "date": resolved_date,
        "department_name": dept_name,
        "company_slug": company_slug,
        "slot_time": _extract_time_slot(msg),
        "purpose": purpose or "Appointment visit",
        "hist_user_texts": hist_user_texts,
        "all_recent_texts": all_recent_texts,
    }


def _match_action(prompt: AssistantPrompt) -> ActionProposal | None:
    if not prompt.available_tools:
        return None
    msg = prompt.user_message.strip()
    lower = msg.lower()

    structured = _STRUCTURED_ACTION_RE.match(msg)
    if structured:
        name = structured.group(1)
        raw_json = structured.group(2)
        args: dict[str, object] = {}
        if raw_json:
            try:
                loaded = json.loads(raw_json)
            except json.JSONDecodeError:
                return ActionProposal(name=name, arguments={"_invalid_json": True})
            if isinstance(loaded, dict):
                args = loaded
            else:
                return ActionProposal(name=name, arguments={"_invalid_type": True})
        return ActionProposal(name=name, arguments=args)

    canon = translate_to_canonical_query(msg)
    canon_lower = canon.lower()

    # Preserve guide answers for general "How do I ..." / "What is ..." questions without APT refs or actions.
    if lower.startswith(("how ", "what is ", "where ", "who ")) and "apt-" not in lower:
        return None

    if (
        any(
            p in canon_lower
            for p in (
                "my appointments",
                "list appointments",
                "appointment status list",
                "status check list",
            )
        )
        and "cancel" not in canon_lower
        and "reschedule" not in canon_lower
    ):
        args = {}
        if "active" in canon_lower:
            args["status"] = "active"
        elif "history" in canon_lower or "past" in canon_lower:
            args["status"] = "history"
        return ActionProposal(name="list_my_appointments", arguments=args)

    ref_m = _REF_RE.search(msg)
    state = _reconstruct_booking_state(prompt)
    resolved_date = state["date"]
    dept_name = state["department_name"]
    company_slug = state["company_slug"]
    slot_time = state["slot_time"]

    if "cancel" in canon_lower and ref_m:
        return ActionProposal(
            name="cancel_appointment",
            arguments={"reference": ref_m.group(1).upper()},
        )

    if "reschedule" in canon_lower and ref_m and resolved_date and slot_time:
        args = {
            "reference": ref_m.group(1).upper(),
            "date": resolved_date,
            "slot_time": slot_time,
        }
        if dept_name:
            args["department_name"] = dept_name
        return ActionProposal(name="reschedule_appointment", arguments=args)

    # Check slots or follow-up department/date/slot in active appointment booking workflow
    if state["in_booking"] and resolved_date and dept_name:
        if slot_time:
            args = {
                "date": resolved_date,
                "slot_time": slot_time,
                "department_name": dept_name,
                "purpose": state["purpose"],
            }
            if company_slug:
                args["company_slug"] = company_slug
            return ActionProposal(name="request_appointment", arguments=args)

        args = {"date": resolved_date, "department_name": dept_name}
        if company_slug:
            args["company_slug"] = company_slug
        return ActionProposal(name="check_available_slots", arguments=args)

    if (
        any(k in canon_lower for k in ("available slots", "check slots", "open slots"))
        and resolved_date
        and dept_name
    ):
        args = {"date": resolved_date, "department_name": dept_name}
        if company_slug:
            args["company_slug"] = company_slug
        return ActionProposal(name="check_available_slots", arguments=args)

    return None


def _clarification_reply(prompt: AssistantPrompt) -> str | None:
    """Ask cleanly for missing parameters during booking/cancel/reschedule in target script."""
    if not prompt.available_tools:
        return None
    msg = prompt.user_message.strip()
    canon_low = translate_to_canonical_query(msg).lower()
    raw_low = msg.lower()
    if raw_low.startswith(("how ", "what is ", "where ", "who ")) and "apt-" not in raw_low:
        return None

    has_ref = bool(_REF_RE.search(msg))
    if "cancel" in canon_low and not has_ref:
        return localize_system_text("ask_cancel_ref", prompt.response_language)
    if "reschedule" in canon_low and (not has_ref or not _extract_time_slot(msg)):
        return localize_system_text("ask_reschedule_ref", prompt.response_language)

    state = _reconstruct_booking_state(prompt)
    if state["in_booking"]:
        if not state["company_slug"]:
            return localize_system_text(
                "ask_company",
                prompt.response_language,
            )

        if not state["department_name"]:
            has_tomorrow = any(
                w in (raw_low + " " + " ".join(state["hist_user_texts"]).lower())
                for w in ("naale", "nale", "tomorrow", "നാളെ")
            )
            date_note = (
                " നാളത്തേക്ക്"
                if (prompt.response_language == "ml" and has_tomorrow)
                else (" for tomorrow" if has_tomorrow else "")
            )
            dept_options = ""
            if prompt.company_departments:
                joined = ", ".join(prompt.company_departments)
                dept_options = (
                    f" (ലഭ്യമായവ: {joined})"
                    if prompt.response_language == "ml"
                    else f" (Available: {joined})"
                )
            return localize_system_text(
                "ask_department",
                prompt.response_language,
                date_note=date_note,
                dept_options=dept_options,
            )

        if not state["date"]:
            return localize_system_text(
                "ask_date",
                prompt.response_language,
                dept=state["department_name"],
            )

    return None


class FakeAIProvider:
    """Answers from server-filtered passages and deterministically proposes approved visitor actions."""

    def generate(self, prompt: AssistantPrompt) -> GatewayResponse:
        proposal = _match_action(prompt)
        if proposal is not None:
            return GatewayResponse(
                text="",
                sources=[],
                tool_call=proposal,
                response_language=prompt.response_language,
                input_tokens=0,
                output_tokens=0,
                cost_inr=Decimal("0.0000"),
                provider_name="fake",
            )

        clarify = _clarification_reply(prompt)
        if clarify is not None:
            return GatewayResponse(
                text=clarify,
                sources=[],
                response_language=prompt.response_language,
                input_tokens=0,
                output_tokens=0,
                cost_inr=Decimal("0.0000"),
                provider_name="fake",
            )

        if not prompt.retrieved_passages:
            return GatewayResponse(
                text=localize_system_text("no_match", prompt.response_language),
                sources=[],
                response_language=prompt.response_language,
                input_tokens=0,
                output_tokens=0,
                cost_inr=Decimal("0.0000"),
                provider_name="fake",
            )

        top = prompt.retrieved_passages[0]
        sources = [
            {"title": p.title, "visibility": p.visibility_label}
            for p in prompt.retrieved_passages[:2]
        ]
        if top.source_kind == "guide":
            answer = localize_guide_content(top.title, top.content, prompt.response_language)
        elif prompt.response_language == "ml" and not re.search(r"[\u0d00-\u0d7f]", top.content):
            answer = f"ലഭ്യമായ വിവരം ({top.title}): {top.content}"
        else:
            answer = top.content
        return GatewayResponse(
            text=answer,
            sources=sources,
            response_language=prompt.response_language,
            input_tokens=0,
            output_tokens=0,
            cost_inr=Decimal("0.0000"),
            provider_name="fake",
        )
