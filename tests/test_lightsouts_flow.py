import asyncio
import base64
import inspect
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from main import app
from bluedart.core.config import settings as bd_s
from lt.core.config import settings as lt_s
from npci.core.config import settings as npci_s
from dmi.core.config import settings as dmi_s

from bluedart.services.anthropic_client import build_system_prompt as bd_sp, parse_llm_json
from lt.services.anthropic_client import build_system_prompt as lt_sp
from npci.services.anthropic_client import build_system_prompt as npci_sp
from dmi.services.anthropic_client import build_system_prompt as dmi_sp

from bluedart.services import insight_service as bd_is
from npci.services import insight_service as npci_is
from dmi.services import insight_service as dmi_is
from bluedart.services import batch_processor as bd_bp
from bluedart.api import routes as bd_routes
from lt.api import routes as lt_routes
from npci.api import routes as npci_routes
from dmi.api import routes as dmi_routes


def test_models_configured_to_haiku_5_5():
    for s in (bd_s, lt_s, npci_s, dmi_s):
        assert s.ANTHROPIC_MODEL == "claude-haiku-5-5"


def test_system_prompts_have_no_padding_block():
    for fn in (bd_sp, lt_sp, npci_sp, dmi_sp):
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

    res_pos = asyncio.run(bd_is.generate_insight("Very good service and fast delivery", "u2", nps_score=10))
    assert res_pos["sentiment"] == "Positive"
    assert res_pos["priority"] == "low"
    assert res_pos["status"] == "auto closed"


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
    with patch.object(bd_is, "load_categories_from_db", new=AsyncMock(return_value=["Service Related", "Generic"])), \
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
    for mod_is, touchpoint in ((npci_is, "npci_tp"), (dmi_is, "dmi_tp")):
        key = f"{touchpoint}:app is not great overall please fix it"
        with patch.object(mod_is, "load_categories_from_db", new=AsyncMock(return_value=["General Feedback", "Generic"])), \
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


def test_clear_cache_paths_fixed():
    for mod_name, mod_routes in (("bluedart", bd_routes), ("lt", lt_routes), ("npci", npci_routes), ("dmi", dmi_routes)):
        src = inspect.getsource(mod_routes.clear_cache)
        assert "app/**/__pycache__" not in src
        assert f"{mod_name}/**/__pycache__" in src


def test_fastapi_endpoints_and_auth():
    with TestClient(app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert r_root.json()["status"] == "online"

        assert client.get("/docs").status_code == 401
        auth = base64.b64encode(f"{dmi_s.DOCS_USERNAME}:{dmi_s.DOCS_PASSWORD}".encode()).decode()
        assert client.get("/docs", headers={"Authorization": f"Basic {auth}"}).status_code == 200

        assert client.get("/all-logs").status_code == 401
        assert client.get("/all-logs", headers={"X-API-Key": dmi_s.API_TOKEN}).status_code == 200

        for mod, s in (("bluedart", bd_s), ("lt", lt_s), ("npci", npci_s), ("dmi", dmi_s)):
            assert client.get(f"/{mod}/health").status_code == 401
            hr = client.get(f"/{mod}/health", headers={"X-API-Key": s.API_TOKEN})
            assert hr.status_code == 200
            assert hr.json()["status"] == "ok"
            lr = client.get(f"/{mod}/logs?lines=5", headers={"X-API-Key": s.API_TOKEN})
            assert lr.status_code == 200
