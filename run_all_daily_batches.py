import asyncio
import time
from loguru import logger

from bluedart.services.batch_processor import run_batch_pipeline as bd_run
from lt.services.batch_processor import run_batch_pipeline as lt_run
from npci.services.batch_processor import run_batch_pipeline as npci_run
# from dmi.services.batch_processor import run_batch_pipeline as dmi_run
from daily_report_mailer import generate_and_send_ds_report


async def run_all_and_notify():
    """Run active client batches sequentially, then email the DS team summary report."""
    pipelines = [
        ("BlueDart", bd_run),
        ("L&T", lt_run),
        ("NPCI", npci_run),
        # ("DMI", dmi_run),
    ]
    run_results = {}

    for client_name, fn in pipelines:
        start = time.time()
        try:
            logger.info(f"Starting daily batch for {client_name}...")
            await fn()
            run_results[client_name] = {
                "status": "SUCCESS",
                "error": None,
                "duration_sec": round(time.time() - start, 2),
            }
            logger.info(f"Completed daily batch for {client_name} in {run_results[client_name]['duration_sec']}s")
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"
            run_results[client_name] = {
                "status": "FAILED",
                "error": err_msg,
                "duration_sec": round(time.time() - start, 2),
            }
            logger.error(f"Daily batch failed for {client_name}: {err_msg}")

    report = await generate_and_send_ds_report(run_results=run_results)
    print("Daily Batch & DS Report Summary:", report["subject"], "| Email:", report["email_status"])


if __name__ == "__main__":
    asyncio.run(run_all_and_notify())
