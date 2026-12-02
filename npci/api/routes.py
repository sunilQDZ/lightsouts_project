import time
import asyncio
import os
import shutil
import glob
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from npci.models.schemas import InferenceRequest, InsightResponse, InsightPredictionItem
from npci.core.security import require_api_key
from npci.services.insight_service import generate_insight
from npci.core.config import settings
from npci.services.batch_processor import run_batch_pipeline

router = APIRouter()

import logging
from logging.handlers import RotatingFileHandler

log_file_path = "npci_app.log"
logger = logging.getLogger("npci_api")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = RotatingFileHandler(log_file_path, maxBytes=5000000, backupCount=2)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)


@router.get("/health", tags=["Health"], dependencies=[Depends(require_api_key)])
async def health():
    return {
        "status": "ok",
        "model_type": "claude_anthropic",
        "anthropic_model": settings.ANTHROPIC_MODEL,
        "version": "1.0.0",
    }



@router.post("/start-daily-analysis", tags=["ETL"], dependencies=[Depends(require_api_key)])
async def start_daily_analysis(background_tasks: BackgroundTasks):
    """
    Triggers the production daily ETL pipeline to fetch ALL day-1 detractors (NPS <= 6)
    from NPCI BHIM survey data (e.g. App Performance, Transactions),
    processes them through the AI pipeline, and saves results into both AI_Analyzed and voc_alerts.
    """
    background_tasks.add_task(run_batch_pipeline)
    return {
        "status": "success",
        "message": "Production NPCI BHIM daily detractor analysis started in background. Processing all day-1 detractors into AI_Analyzed and voc_alerts."
    }
