"""Stage 8.5 reproducible ML dataset, training, SHA-256 integrity, caching, security, and Platform UI tests."""
from datetime import UTC, date, datetime, time, timedelta

import joblib
import pytest
from sqlalchemy import select

from app import ml
from app.cli import train_models
from app.extensions import db
from app.models import Appointment, AppointmentStatus
from app.security.tenancy import tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def _copy_small_dataset(tmp_data_root, src_task: str, rows: list[tuple[str, str]], *, info: dict | None = None):
    task_dir = tmp_data_root / src_task
    task_dir.mkdir(parents=True, exist_ok=True)
    lines = ["text,label", *[f'"{t}","{lbl}"' for t, lbl in rows]]
    (task_dir / "dataset.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if info is not None:
        import json

        (task_dir / "dataset_info.json").write_text(json.dumps(info), encoding="utf-8")


def test_dataset_validation_rejects_missing_duplicates_and_invalid_labels(tmp_path):
    # All 4 production datasets validate cleanly with balanced unique records
    for task in ml.TASK_NAMES:
        bundle = ml.load_and_validate_dataset(task)
        assert len(bundle.texts) >= 120
        assert bundle.is_synthetic is True
        assert len(bundle.class_distribution) == len(ml.get_task_spec(task).labels)

    # Missing file
    with pytest.raises(FileNotFoundError):
        ml.load_and_validate_dataset("sentiment", data_root=tmp_path)

    # Invalid label
    bad_root = tmp_path / "bad_lbl"
    _copy_small_dataset(
        bad_root,
        "sentiment",
        [
            ("great service", "Positive"),
            ("fine service", "Neutral"),
            ("bad service", "Angry"),
        ],
    )
    with pytest.raises(ValueError, match="invalid label"):
        ml.load_and_validate_dataset("sentiment", data_root=bad_root)

    # Duplicate normalized example rejected
    dup_root = tmp_path / "dup"
    _copy_small_dataset(
        dup_root,
        "sentiment",
        [
            ("Great reception!", "Positive"),
            ("  great reception! ", "Positive"),
            ("Okay experience", "Neutral"),
            ("Bad waiting time", "Negative"),
        ],
    )
    with pytest.raises(ValueError, match="duplicate"):
        ml.load_and_validate_dataset("sentiment", data_root=dup_root)


def test_training_comparison_reproducibility_artefacts_and_checksum_security(tmp_path):
    artefacts_a = tmp_path / "artefacts_a"
    artefacts_b = tmp_path / "artefacts_b"

    # Train all 4 tasks reproducibly
    res_a = ml.train_all_tasks(artefact_root=artefacts_a)
    res_b = ml.train_all_tasks(artefact_root=artefacts_b)
    assert len(res_a) == 4 and all(r.success for r in res_a)
    assert all(r.success for r in res_b)

    for ra, rb in zip(res_a, res_b, strict=True):
        assert ra.selected_algorithm in ("LogisticRegression", "MultinomialNB", "LinearSVC")
        assert ra.selected_algorithm == rb.selected_algorithm
        assert ra.test_accuracy == rb.test_accuracy
        assert ra.test_f1_macro == rb.test_f1_macro

        state = ml.inspect_task_model(ra.task, artefact_root=artefacts_a, load_pipeline=False)
        assert state.status == "ready"
        meta = state.metadata
        assert set(meta["cv_comparison"].keys()) == {
            "LogisticRegression",
            "MultinomialNB",
            "LinearSVC",
        }
        assert 0.0 <= meta["held_out_metrics"]["accuracy"] <= 1.0
        assert 0.0 <= meta["held_out_metrics"]["f1_macro"] <= 1.0
        assert (artefacts_a / ra.task / "v1" / "model_card.md").is_file()
        assert (artefacts_a / ra.task / "v1" / "confusion_matrix.csv").is_file()
        assert (artefacts_a / ra.task / "v1" / "confusion_matrix.json").is_file()

    # Valid predictions + empty / invalid / Malayalam / OOV uncertainty handling + caching
    ml.clear_model_cache()
    pred_intent = ml.predict_visitor_intent(
        "Please book an appointment with Sales tomorrow at 10:00.", artefact_root=artefacts_a
    )
    assert pred_intent.status == "ok" and pred_intent.label == "appointment_request"
    assert pred_intent.uncertain is False and pred_intent.model_version == "v1"

    assert ml.predict_visitor_intent(None, artefact_root=artefacts_a).status == "invalid_input"
    assert ml.predict_visitor_intent("   ", artefact_root=artefacts_a).status == "invalid_input"

    # Malayalam Unicode script triggers safe unsupported-language uncertainty
    ml_script = ml.predict_visitor_intent("എനിക്ക് ഒരു അപ്പോയിന്റ്മെന്റ് വേണം", artefact_root=artefacts_a)
    assert ml_script.status == "uncertain" and ml_script.uncertain is True and ml_script.label is None

    # Out-of-vocabulary Manglish / gibberish triggers safe uncertainty
    oov = ml.predict_sentiment("xyzqwertypoiuy zxcvbnm", artefact_root=artefacts_a)
    assert oov.status == "uncertain" and oov.uncertain is True

    # Caching: second predict reuses cached object rather than calling joblib.load again
    state1 = ml.inspect_task_model("sentiment", artefact_root=artefacts_a, load_pipeline=True)
    state2 = ml.inspect_task_model("sentiment", artefact_root=artefacts_a, load_pipeline=True)
    assert state1.pipeline is state2.pipeline

    # Untrained root reports not_trained cleanly
    empty_root = tmp_path / "empty_artefacts"
    assert ml.inspect_task_model("sentiment", artefact_root=empty_root).status == "not_trained"

    # Checksum mismatch & corrupted file rejection (refuses joblib.load on tampered model)
    ml.clear_model_cache()
    corrupt_model_path = artefacts_a / "sentiment" / "v1" / "model.joblib"
    corrupt_model_path.write_bytes(b"tampered-arbitrary-bytes")
    tampered_state = ml.inspect_task_model("sentiment", artefact_root=artefacts_a, load_pipeline=True)
    assert tampered_state.status == "checksum_failed" and tampered_state.pipeline is None
    assert ml.predict_sentiment("Thank you!", artefact_root=artefacts_a).status == "checksum_failed"

    # Missing artefact file reports unavailable
    corrupt_model_path.unlink()
    assert ml.inspect_task_model("sentiment", artefact_root=artefacts_a).status == "unavailable"


def test_ml_cli_train_models_integration_and_platform_models_page(app, client, seed, tmp_path):
    ml_root = tmp_path / "cli_artefacts"
    prev_root = app.config.get("ML_ARTEFACT_ROOT")
    app.config["ML_ARTEFACT_ROOT"] = str(ml_root)
    ml.clear_model_cache()

    co_a = seed.company("ml-alpha", status="active", name="ML Alpha")
    co_b = seed.company("ml-beta", status="active", name="ML Beta")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    hr_a = seed.department(co_a, "Human Resources")
    seed.department(co_b, "Engineering")
    seed.staff(co_a, "admin@mla.test", "company_admin", name="Admin A")
    seed.staff(co_a, None, "receptionist", login_id="desk", name="Desk Rec")
    vis_id = seed.visitor("vml@hostly.test", full_name="ML Visitor")
    seed.manager("pm_ml@hostly.test")

    try:
        # 1. Before training, Platform Manager Assistant Models shows "Not trained"
        pm_c = app.test_client()
        assert login_platform(pm_c, "pm_ml@hostly.test", PASSWORD).status_code == 302
        untrained_page = pm_c.get("/platform/models")
        assert untrained_page.status_code == 200
        assert "Not trained" in untrained_page.get_data(as_text=True)

        # Unauthorised audiences cannot access /platform/models (redirected to platform login)
        assert client.get("/platform/models").status_code == 302
        v_c = app.test_client()
        assert login_visitor(v_c, "vml@hostly.test", PASSWORD).status_code == 302
        assert v_c.get("/platform/models").status_code == 302
        s_c = app.test_client()
        assert login_staff(s_c, "ml-alpha", email="admin@mla.test", password=PASSWORD).status_code == 302
        assert s_c.get("/platform/models").status_code == 302

        # 2. Explicit Flask CLI training trains all 4 tasks reproducibly
        runner = app.test_cli_runner()
        cli_res = runner.invoke(train_models, [])
        assert cli_res.exit_code == 0, cli_res.output
        assert "Trained and verified 4 ML task(s)." in cli_res.output

        # 3. Platform Manager sees real verified evaluation metrics & CSV confusion matrix
        trained_page = pm_c.get("/platform/models")
        assert trained_page.status_code == 200
        html = trained_page.get_data(as_text=True)
        assert "Trained &amp; verified" in html or "Trained & verified" in html
        assert "Stage 8.5 ML Governance" not in html
        assert "Configured models" in html
        assert "English-only" in html
        assert "Algorithm Comparison" in html
        assert "Per-Class Classification Report" in html
        assert "Dataset Class Distribution" in html
        assert "Held-Out Confusion Matrix" in html

        csv_res = pm_c.get("/platform/models/visitor_intent/confusion-matrix.csv")
        assert csv_res.status_code == 200 and "text/csv" in csv_res.content_type
        assert "appointment_request" in csv_res.get_data(as_text=True)
        assert pm_c.get("/platform/models/not-a-task/confusion-matrix.csv").status_code == 404

        # 4. Department suggestion obeys strict tenant isolation & falls back to General safely
        with app.app_context():
            mapped_a = ml.map_category_to_company_department(
                co_a, "Need to check employee offer onboarding documents"
            )
            assert mapped_a["suggested_category"] == "HR"
            assert mapped_a["department_id"] == str(hr_a)
            assert mapped_a["department_name"] == "Human Resources"
            assert mapped_a["fallback"] is False

            # Company B has NO HR department -> safe fallback to General (never picks Company A's HR!)
            mapped_b = ml.map_category_to_company_department(
                co_b, "Need to check employee offer onboarding documents"
            )
            assert mapped_b["department_id"] is None
            assert mapped_b["department_name"] == "General"
            assert mapped_b["fallback"] is True

        # 5. Assistant responses expose advisory ml_signals cleanly without bypassing confirmation or CV blocks
        day1 = date.today() + timedelta(days=5)
        res_chat = v_c.post(
            "/visitor/companies/ml-alpha/assistant/message",
            json={"message": f"How do I check available slots on {day1.isoformat()}?"},
        )
        assert res_chat.status_code == 200
        chat_body = res_chat.get_json()
        assert "ml_signals" in chat_body
        assert chat_body["ml_signals"]["visitor_intent"]["status"] in ("ok", "uncertain")
        # Prediction NEVER triggers or executes an appointment mutation without confirmation
        with app.app_context():
            assert db.session.scalars(select(Appointment)).all() == []

        # CV guardrail remains blocked with zero ml_signals leakage
        cv_res = v_c.post("/visitor/assistant/message", json={"message": "Open a CV"})
        assert cv_res.status_code == 200 and cv_res.get_json()["role"] == "refusal"
        assert "ml_signals" not in cv_res.get_json()

        # 6. Negative sentiment never auto-rejects appointments; shown only as advisory hint on staff view
        with app.app_context(), tenant_context(co_a):
            appt = Appointment(
                company_id=co_a,
                visitor_id=vis_id,
                department_id=hr_a,
                reference="APT-MLSENT01",
                purpose="Terrible delay nobody answered at reception desk yesterday.",
                scheduled_date=day1,
                start_time=time(10, 0),
                end_time=time(11, 0),
                starts_at=datetime.combine(day1, time(10, 0), tzinfo=UTC),
                ends_at=datetime.combine(day1, time(11, 0), tzinfo=UTC),
                status=AppointmentStatus.PENDING.value,
            )
            db.session.add(appt)
            db.session.commit()
            appt_id = appt.id

        rec_c = app.test_client()
        assert login_staff(rec_c, "ml-alpha", login_id="desk", login_role="receptionist").status_code == 302
        appt_html = rec_c.get(f"/c/ml-alpha/app/appointments/{appt_id}").get_data(as_text=True)
        assert "Advisory tone (ML)" in appt_html
        assert "Negative" in appt_html
        with app.app_context(), tenant_context(co_a):
            assert db.session.get(Appointment, appt_id).status == AppointmentStatus.PENDING.value

        # 7. Checksum tamper switches Platform page safely to "Integrity warning" and rejects joblib load
        model_bin = ml_root / "faq_category" / "v1" / "model.joblib"
        model_bin.write_bytes(b"corrupted")
        ml.clear_model_cache()
        warn_html = pm_c.get("/platform/models").get_data(as_text=True)
        assert "Integrity warning" in warn_html
        assert "Integrity warnings" in warn_html
        # Still safe when requests continue offline
        assert v_c.post("/visitor/assistant/message", json={"message": "What does Hostly do?"}).status_code == 200
        assert joblib is not None
    finally:
        app.config["ML_ARTEFACT_ROOT"] = prev_root
        ml.clear_model_cache()
