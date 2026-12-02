import os
from dotenv import load_dotenv

# Load the master .env BEFORE importing anything else
load_dotenv(override=True)

from fastapi import FastAPI
from contextlib import asynccontextmanager
import uvicorn

# BlueDart imports
from bluedart.api.routes import router as bluedart_router
from bluedart.core.database import init_db_pool as bd_init_db, close_db_pool as bd_close_db, get_configured_categories as bd_load_cats
from bluedart.services.anthropic_client import close_anthropic_client as bd_close_llm

# L&T imports
from lt.api.routes import router as lt_router
from lt.core.database import init_db_pool as lt_init_db, close_db_pool as lt_close_db, get_configured_categories as lt_load_cats
from lt.services.anthropic_client import close_anthropic_client as lt_close_llm

# NPCI imports
from npci.api.routes import router as npci_router
from npci.core.database import init_db_pool as npci_init_db, close_db_pool as npci_close_db, get_configured_categories as npci_load_cats
from npci.services.anthropic_client import close_anthropic_client as npci_close_llm

# DMI imports (commented out)
# from dmi.api.routes import router as dmi_router
# from dmi.core.database import init_db_pool as dmi_init_db, close_db_pool as dmi_close_db, get_configured_categories as dmi_load_cats
# from dmi.services.anthropic_client import close_anthropic_client as dmi_close_llm

@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- STARTUP ---
    # BlueDart init
    print("Initializing Blue Dart...")
    await bd_init_db()
    await bd_load_cats(force_refresh=True)
    
    # L&T init
    print("Initializing L&T...")
    await lt_init_db()
    await lt_load_cats(force_refresh=True)
    
    # NPCI init
    print("Initializing NPCI...")
    await npci_init_db()
    await npci_load_cats(force_refresh=True)
    
    # DMI init (commented out)
    # print("Initializing DMI...")
    # await dmi_init_db()
    # await dmi_load_cats(force_refresh=True)
    
    print("=" * 80)
    print("CENTRALIZED LIGHTSOUTS API STARTED")
    print("API is running at: http://127.0.0.1:8000")
    print("Swagger Docs: http://127.0.0.1:8000/docs")
    print("=" * 80)
    
    yield
    
    # --- SHUTDOWN ---
    await bd_close_db()
    try:
        await bd_close_llm()
    except Exception:
        pass

    await lt_close_db()
    try:
        await lt_close_llm()
    except Exception:
        pass

    await npci_close_db()
    try:
        await npci_close_llm()
    except Exception:
        pass

    # await dmi_close_db()
    # try:
    #     await dmi_close_llm()
    # except Exception:
    #     pass


from fastapi import FastAPI, Depends
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html
from fastapi.openapi.utils import get_openapi
from bluedart.core.security import require_docs_web_lock

app = FastAPI(
    title="Centralized Lightsouts API",
    description="Unified FastAPI system running Blue Dart, L&T, and NPCI AI analysis logic.",
    version="3.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.include_router(bluedart_router, prefix="/bluedart")
app.include_router(lt_router, prefix="/lt")
app.include_router(npci_router, prefix="/npci")
# app.include_router(dmi_router, prefix="/dmi")

@app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(require_docs_web_lock)])
async def get_open_api_endpoint():
    return get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )

@app.get("/docs", include_in_schema=False, dependencies=[Depends(require_docs_web_lock)])
async def get_documentation():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title=app.title + " - Swagger UI",
    )

@app.get("/redoc", include_in_schema=False, dependencies=[Depends(require_docs_web_lock)])
async def get_redoc_documentation():
    return get_redoc_html(
        openapi_url="/openapi.json",
        title=app.title + " - ReDoc",
    )

@app.get("/")
async def root():
    return {
        "message": "Welcome to the Centralized Lightsouts API",
        "docs_url": "/docs",
        "status": "online"
    }

import glob
import shutil
from fastapi import Query
from loguru import logger as loguru_logger
from bluedart.core.security import require_api_key

LOGURU_LOG_FILE = "lightsouts_loguru.log"
loguru_logger.add(LOGURU_LOG_FILE, rotation="10 MB", retention="7 days", enqueue=True)

LOG_FILES = {
    "loguru": LOGURU_LOG_FILE,
    "bluedart": "bluedart_app.log",
    "lt": "lt_app.log",
    "npci": "npci_app.log",
    # "dmi": "dmi_app.log",
}

def _resolve_log_targets(module: str) -> list[str]:
    if not module or module == "all" or module not in LOG_FILES:
        return list(LOG_FILES.keys())
    return [module]

@app.get("/all-logs", tags=["Admin"], dependencies=[Depends(require_api_key)])
async def get_all_logs(
    module: str = Query("all", description="Module to fetch logs for: 'all', 'loguru', 'bluedart', 'lt', 'npci', 'dmi'"),
    level: str = Query("all", description="Filter log level: 'all', 'ERROR', 'WARNING', 'INFO'"),
    lines: int = Query(500, description="Number of log lines to retrieve per file")
):
    """
    Unified endpoint to fetch and inspect logs across Loguru and all services.
    """
    selected_modules = _resolve_log_targets(module)
    combined_logs = []
    level_filter = level.upper() if (level and level != "all") else None

    for mod in selected_modules:
        file_path = LOG_FILES[mod]
        if os.path.exists(file_path):
            with open(file_path, "r", encoding="utf-8") as f:
                raw_lines = f.readlines()[-lines:]
                for line in raw_lines:
                    if level_filter and (f"[{level_filter}]" not in line and level_filter not in line):
                        continue
                    combined_logs.append(f"[{mod.upper()}] {line.strip()}")
        else:
            combined_logs.append(f"[{mod.upper()}] Log file {file_path} not found.")

    return {
        "status": "success",
        "total_lines": len(combined_logs),
        "filter": {"module": module, "level": level, "requested_lines": lines},
        "logs": combined_logs
    }

@app.post("/clear-logs", tags=["Admin"], dependencies=[Depends(require_api_key)])
async def clear_logs(
    module: str = Query("all", description="Module logs to clear: 'all', 'loguru', 'bluedart', 'lt', 'npci', 'dmi'")
):
    """
    Clear Loguru and/or module log files by truncating them safely in place.
    """
    selected_modules = _resolve_log_targets(module)
    cleared = []
    for mod in selected_modules:
        file_path = LOG_FILES[mod]
        if os.path.exists(file_path):
            with open(file_path, "w", encoding="utf-8"):
                pass
            cleared.append(file_path)
    loguru_logger.info(f"Cleared logs via API for module={module}: {cleared}")
    return {"status": "success", "cleared_files": cleared}

@app.post("/clear-cache", tags=["Admin"], dependencies=[Depends(require_api_key)])
async def clear_all_cache(
    module: str = Query("all", description="Module cache to clear: 'all', 'bluedart', 'lt', 'npci', 'dmi'")
):
    """
    Clear in-memory inference cache, JSON cache file, and __pycache__ for all or a specific module.
    """
    from bluedart.services import insight_service as bd_is
    from lt.services import insight_service as lt_is
    from npci.services import insight_service as npci_is
    # from dmi.services import insight_service as dmi_is

    cache_map = {
        "bluedart": (bd_is._INFERENCE_CACHE, bd_is.CACHE_FILE),
        "lt": (lt_is._INFERENCE_CACHE, lt_is.CACHE_FILE_PATH),
        "npci": (npci_is._INFERENCE_CACHE, npci_is.CACHE_FILE),
        # "dmi": (dmi_is._INFERENCE_CACHE, dmi_is.CACHE_FILE),
    }
    targets = list(cache_map.keys()) if (not module or module == "all" or module not in cache_map) else [module]
    details = []

    for mod in targets:
        mem_cache, cache_file = cache_map[mod]
        mem_cache.clear()
        if os.path.exists(cache_file):
            os.remove(cache_file)
            details.append(f"{mod}: deleted {cache_file} and cleared memory cache")
        else:
            details.append(f"{mod}: cleared memory cache (no file on disk)")

        deleted_pycache = 0
        for pycache in glob.glob(f"{mod}/**/__pycache__", recursive=True):
            try:
                shutil.rmtree(pycache)
                deleted_pycache += 1
            except Exception:
                pass
        details.append(f"{mod}: removed {deleted_pycache} __pycache__ dirs")

    loguru_logger.info(f"Cleared cache via API for module={module}")
    return {"status": "success", "module": module, "details": details}

@app.post("/send-daily-report", tags=["Admin"], dependencies=[Depends(require_api_key)])
async def send_daily_report():
    """
    Collect today's processed metrics across all 4 clients and send the DS team summary email.
    """
    from daily_report_mailer import generate_and_send_ds_report
    return await generate_and_send_ds_report()

if __name__ == "__main__":
    should_reload = os.getenv("RELOAD", "false").lower() == "true"
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        log_level="info",
        reload=should_reload
    )
