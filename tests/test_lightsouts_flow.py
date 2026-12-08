import asyncio
import base64
import inspect
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from main import app
from bluedart.core.config import settings as bd_s
from lt.core.config import settings as lt_s
from npci.core.config import settings as npci_s
# from dmi.core.config import settings as dmi_s

from bluedart.services.anthropic_client import build_system_prompt as bd_sp, parse_llm_json
from lt.services.anthropic_client import build_system_prompt as lt_sp
from npci.services.anthropic_client import build_system_prompt as npci_sp
# from dmi.services.anthropic_client import build_system_prompt as dmi_sp

from bluedart.services import insight_service as bd_is
from npci.services import insight_service as npci_is
# from dmi.services import insight_service as dmi_is
from bluedart.services import batch_processor as bd_bp
from bluedart.api import routes as bd_routes
from lt.api import routes as lt_routes
from npci.api import routes as npci_routes
# from dmi.api import routes as dmi_routes


def test_models_configured_to_haiku_5_5():
    for s in (bd_s, lt_s, npci_s):
        assert s.ANTHROPIC_MODEL == "claude-haiku-5-5"


def test_system_prompts_have_no_padding_block():
    for fn in (bd_sp, lt_sp, npci_sp):
        prompt = fn()
        assert "<padding>" not in prompt


def test_parse_llm_json_variants():
    assert parse_llm_json('{"category": "Delivery Issues"}') == {"category": "Delivery Issues"}
    assert parse_llm_json('```json\n{"category": "Fraud"}\n```') == {"category": "Fraud"}
    assert parse_llm_json("not json at all") is None


def test_heuristics_skip_llm():
    res_gib = asyncio.run(bd_is.generate_insight("asdfghjkl", "u1"))
    assert res_gib["is_gibberish"] == 1
    assert res_gib["status"] == "auto closed"

    # Positive-looking VOCs now go through the LLM rather than bypassing it
    mock_pos = {
        "voc_translated": "Very good service and fast delivery",
        "is_gibberish": 0,
        "category": "Service Related",
        "sub_category": "Good Service Quality",
        "sentiment": "Positive",
        "priority": "low",
        "observation": "Customer praised fast delivery.",
        "recommendations": "No action required.",
        "customer_response": "Thank you for your valuable feedback!",
        "confidence_score": "95%",
    }
    key = "tp10:very good service and fast delivery"
    with patch.object(bd_is, "get_configured_categories", new=AsyncMock(return_value=["Service Related", "Generic"])), \
         patch.object(bd_is, "call_anthropic_llm", new=AsyncMock(return_value=mock_pos)) as mock_llm, \
         patch.object(bd_is, "_save_cache"):
        bd_is._INFERENCE_CACHE.pop(key, None)
        res_pos = asyncio.run(bd_is.generate_insight("Very good service and fast delivery", "u2", touchpoint_name="tp10", nps_score=1))
        bd_is._INFERENCE_CACHE.pop(key, None)
    assert mock_llm.await_count == 1
    assert res_pos["sentiment"] == "Positive"
    assert res_pos["category"] == "Service Related"


def test_bluedart_postprocessing_and_translation_preserved():
    mock_resp = {
        "voc_translated": "My parcel has not arrived yet",
        "is_gibberish": 0,
        "category": "Generic",
        "sub_category": "Not Satisfied with Service",
        "sentiment": "Negative",
        "priority": "high",
        "observation": "Delayed delivery.",
        "recommendations": "Escalate.",
        "customer_response": "Should be cleared",
        "confidence_score": "92%",
    }
    with patch.object(bd_is, "get_configured_categories", new=AsyncMock(return_value=["Service Related", "Generic"])), \
         patch.object(bd_is, "call_anthropic_llm", new=AsyncMock(return_value=mock_resp)), \
         patch.object(bd_is, "_save_cache"):
        bd_is._INFERENCE_CACHE.pop("tp10:mera parcel abhi tak nahi aaya hai bhai", None)
        res = asyncio.run(bd_is.generate_insight("Mera parcel abhi tak nahi aaya hai bhai", "u3", touchpoint_name="tp10", nps_score=1))
        bd_is._INFERENCE_CACHE.pop("tp10:mera parcel abhi tak nahi aaya hai bhai", None)

    assert res["voc_translated"] == "My parcel has not arrived yet"
    assert res["category"] == "Service Related"
    assert res["status"] == "open"
    assert res["customer_response"] == ""


def test_npci_and_dmi_generic_mismatch_uses_general_feedback():
    mock_resp = {
        "voc_translated": "App is okayish",
        "is_gibberish": 0,
        "category": "Generic",
        "sub_category": "Vague Complaint",
        "sentiment": "Negative",
        "priority": "low",
        "observation": "Vague complaint.",
        "recommendations": "Monitor.",
        "customer_response": "Thank you for your feedback.",
        "confidence_score": "88%",
    }
    for mod_is, touchpoint in ((npci_is, "npci_tp"),):  # (dmi_is, "dmi_tp") commented out
        key = f"{touchpoint}:app is not great overall please fix it"
        with patch.object(mod_is, "get_configured_categories", new=AsyncMock(return_value=["General Feedback", "Generic"])), \
             patch.object(mod_is, "call_anthropic_llm", new=AsyncMock(return_value=dict(mock_resp))), \
             patch.object(mod_is, "_save_cache"):
            mod_is._INFERENCE_CACHE.pop(key, None)
            res = asyncio.run(mod_is.generate_insight("App is not great overall please fix it", "u4", touchpoint_name=touchpoint, nps_score=4))
            mod_is._INFERENCE_CACHE.pop(key, None)
        assert res["category"] == "General Feedback"
        assert res["sub_category"] == "Vague Complaint"


def test_batch_processor_no_limit_and_voc_translated():
    src = inspect.getsource(bd_bp.process_database_data)
    assert "LIMIT 20" not in src
    assert "result.get('voc_translated', verbatim)" in src


def test_no_duplicate_module_admin_endpoints():
    for mod_routes in (bd_routes, lt_routes, npci_routes):  # dmi_routes commented out
        paths = [r.path for r in mod_routes.router.routes]
        assert "/clear-cache" not in paths
        assert "/logs" not in paths
        assert "/health" not in paths


def test_fastapi_endpoints_and_auth():
    with TestClient(app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert r_root.json()["status"] == "online"

        assert client.get("/docs").status_code == 401
        auth = base64.b64encode(f"{bd_s.DOCS_USERNAME}:{bd_s.DOCS_PASSWORD}".encode()).decode()
        assert client.get("/docs", headers={"Authorization": f"Basic {auth}"}).status_code == 200

        assert client.get("/all-logs").status_code == 401
        assert client.get("/all-logs", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 200
        assert client.get("/all-logs?module=loguru", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 200

        assert client.post("/clear-logs").status_code == 401
        r_cl = client.post("/clear-logs?module=loguru", headers={"X-API-Key": bd_s.API_TOKEN})
        assert r_cl.status_code == 200
        assert r_cl.json()["status"] == "success"

        assert client.post("/clear-cache").status_code == 401
        assert client.post("/send-daily-report").status_code == 401
        assert client.get("/scheduler-status").status_code == 401
        sr = client.get("/scheduler-status", headers={"X-API-Key": bd_s.API_TOKEN})
        assert sr.status_code == 200
        assert sr.json()["scheduled_time"] == "06:00"
        assert sr.json()["timezone"] == "Asia/Kolkata"

        assert client.post("/run-all-daily-batches").status_code == 401
        with patch("main.execute_all_batches", new=AsyncMock()):
            rr = client.post("/run-all-daily-batches", headers={"X-API-Key": bd_s.API_TOKEN})
            assert rr.status_code == 200
            assert rr.json()["status"] == "started"

        assert client.post("/scheduler-config?enabled=false").status_code == 401
        sc_off = client.post("/scheduler-config?enabled=false", headers={"X-API-Key": bd_s.API_TOKEN})
        assert sc_off.status_code == 200
        assert sc_off.json()["scheduler"]["enabled"] is False

        sc_time = client.post("/scheduler-config?enabled=true&hour=7&minute=30", headers={"X-API-Key": bd_s.API_TOKEN})
        assert sc_time.status_code == 200
        assert sc_time.json()["scheduler"]["enabled"] is True
        assert sc_time.json()["scheduler"]["scheduled_time"] == "07:30"
        assert sc_time.json()["scheduler"]["scheduled_time_12h"] == "07:30 AM"

        sc_pm = client.post("/scheduler-config?enabled=true&hour=8&minute=15&ampm=PM", headers={"X-API-Key": bd_s.API_TOKEN})
        assert sc_pm.status_code == 200
        assert sc_pm.json()["scheduler"]["scheduled_time"] == "20:15"
        assert sc_pm.json()["scheduler"]["scheduled_time_12h"] == "08:15 PM"

        # Restore default 06:00 enabled state and test persistence
        client.post("/scheduler-config?enabled=true&hour=6&minute=0", headers={"X-API-Key": bd_s.API_TOKEN})
        import daily_scheduler
        import os
        assert os.path.exists(daily_scheduler.SCHEDULER_CONFIG_FILE)
        os.remove(daily_scheduler.SCHEDULER_CONFIG_FILE)

        assert client.get("/health").status_code == 401
        hr = client.get("/health", headers={"X-API-Key": bd_s.API_TOKEN})
        assert hr.status_code == 200
        hdata = hr.json()
        assert hdata["status"] == "ok"
        assert set(hdata["services"].keys()) == {"bluedart", "lt", "npci"}
        assert "scheduler" in hdata

        for mod in ("bluedart", "lt", "npci"):
            assert client.get(f"/{mod}/health").status_code == 404


def test_daily_report_email_builder_success_and_failure():
    from daily_report_mailer import build_report_email

    sample_rows = [
        {"client": "BlueDart", "status": "SUCCESS", "error": None, "total": 100, "critical_cnt": 10, "high_cnt": 30, "medium_cnt": 40, "low_cnt": 20, "neg_cnt": 85, "neu_cnt": 10, "pos_cnt": 5, "gib_cnt": 3},
        {"client": "L&T", "status": "FAILED", "error": "DB connection timeout", "total": 0, "critical_cnt": 0, "high_cnt": 0, "medium_cnt": 0, "low_cnt": 0, "neg_cnt": 0, "neu_cnt": 0, "pos_cnt": 0, "gib_cnt": 0},
    ]
    email = build_report_email(sample_rows, data_date="2026-11-30", processed_at="2026-12-01 09:05:00")
    assert "ISSUES DETECTED (1 Failed)" in email["subject"]
    assert "2026-11-30" in email["html"]
    assert "2026-12-01 09:05:00" in email["html"]
    assert "DB connection timeout" in email["html"]
    assert "100" in email["text"]


def test_daily_scheduler_timing_and_lock(tmp_path):
    from datetime import datetime
    from daily_scheduler import acquire_daily_run_lock, get_scheduler_timezone, seconds_until_next_run

    tz = get_scheduler_timezone("Asia/Kolkata")
    before_6am = datetime(2026, 12, 8, 5, 30, 0, tzinfo=tz)
    wait_before, next_before = seconds_until_next_run(6, 0, "Asia/Kolkata", now=before_6am)
    assert wait_before == 1800.0
    assert next_before.hour == 6 and next_before.minute == 0 and next_before.day == 8

    after_6am = datetime(2026, 12, 8, 6, 15, 0, tzinfo=tz)
    wait_after, next_after = seconds_until_next_run(6, 0, "Asia/Kolkata", now=after_6am)
    assert wait_after == (23 * 3600 + 45 * 60)
    assert next_after.hour == 6 and next_after.minute == 0 and next_after.day == 9

    assert acquire_daily_run_lock("2026-12-08", str(tmp_path)) is True
    assert acquire_daily_run_lock("2026-12-08", str(tmp_path)) is False


def test_scheduler_ampm_and_validation_edge_cases(tmp_path):
    import daily_scheduler

    orig_file = daily_scheduler.SCHEDULER_CONFIG_FILE
    orig_runtime = dict(daily_scheduler._runtime_config)
    daily_scheduler.SCHEDULER_CONFIG_FILE = str(tmp_path / "scheduler_config.json")
    try:
        with TestClient(app) as client:
            # 12:00 AM -> 00:00
            r_mid = client.post("/scheduler-config?enabled=true&hour=12&minute=0&ampm=AM", headers={"X-API-Key": bd_s.API_TOKEN})
            assert r_mid.status_code == 200
            assert r_mid.json()["scheduler"]["scheduled_time"] == "00:00"
            assert r_mid.json()["scheduler"]["scheduled_time_12h"] == "12:00 AM"

            # 12:00 PM -> 12:00
            r_noon = client.post("/scheduler-config?enabled=true&hour=12&minute=0&ampm=PM", headers={"X-API-Key": bd_s.API_TOKEN})
            assert r_noon.status_code == 200
            assert r_noon.json()["scheduler"]["scheduled_time"] == "12:00"
            assert r_noon.json()["scheduler"]["scheduled_time_12h"] == "12:00 PM"

            # Invalid AM/PM hours
            assert client.post("/scheduler-config?hour=13&ampm=PM", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 400
            assert client.post("/scheduler-config?hour=0&ampm=AM", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 400
            # Invalid 24h bounds
            assert client.post("/scheduler-config?minute=60", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 422
            assert client.post("/scheduler-config?hour=24", headers={"X-API-Key": bd_s.API_TOKEN}).status_code == 422

            # Verify persisted reload across simulated restart
            client.post("/scheduler-config?enabled=false&hour=7&minute=30&ampm=AM", headers={"X-API-Key": bd_s.API_TOKEN})
            daily_scheduler._runtime_config.update({"enabled": None, "hour": None, "minute": None, "timezone": None})
            daily_scheduler._load_persisted_config()
            reloaded = daily_scheduler.get_scheduler_status()
            assert reloaded["enabled"] is False
            assert reloaded["scheduled_time"] == "07:30"
    finally:
        daily_scheduler._runtime_config.update(orig_runtime)
        daily_scheduler.SCHEDULER_CONFIG_FILE = orig_file


def test_scheduler_exact_boundary_and_overlap_guard():
    from datetime import datetime
    import daily_scheduler

    tz = daily_scheduler.get_scheduler_timezone("Asia/Kolkata")
    exact_6am = datetime(2026, 12, 8, 6, 0, 0, tzinfo=tz)
    wait_exact, next_exact = daily_scheduler.seconds_until_next_run(6, 0, "Asia/Kolkata", now=exact_6am)
    assert wait_exact == 86400.0
    assert next_exact.day == 9

    async def _check_overlap():
        with patch.object(daily_scheduler, "run_all_and_notify", new=AsyncMock()) as mock_run:
            async with daily_scheduler._batch_lock:
                await daily_scheduler.execute_all_batches("overlap_test")
            assert mock_run.await_count == 0

    asyncio.run(_check_overlap())


def test_unified_health_degraded_when_pool_missing():
    from lt.core import database as lt_db

    with TestClient(app) as client:
        orig_pool = lt_db._pool
        lt_db._pool = None
        try:
            hr = client.get("/health", headers={"X-API-Key": bd_s.API_TOKEN})
            assert hr.status_code == 200
            data = hr.json()
            assert data["status"] == "degraded"
            assert data["services"]["lt"]["status"] == "degraded"
            assert data["services"]["lt"]["db_pool_initialized"] is False
            assert data["services"]["bluedart"]["status"] == "ok"
        finally:
            lt_db._pool = orig_pool
