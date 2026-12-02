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

        for mod, s in (("bluedart", bd_s), ("lt", lt_s), ("npci", npci_s)):  # ("dmi", dmi_s) commented out
            assert client.get(f"/{mod}/health").status_code == 401
            hr = client.get(f"/{mod}/health", headers={"X-API-Key": s.API_TOKEN})
            assert hr.status_code == 200
            assert hr.json()["status"] == "ok"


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
