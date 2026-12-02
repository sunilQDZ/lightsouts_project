import asyncio
import os
import smtplib
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Dict, List, Optional

import aiomysql
from dotenv import load_dotenv
from loguru import logger

from bluedart.services.batch_processor import DB_CONFIG as BD_DB
from lt.services.batch_processor import DB_CONFIG as LT_DB
from npci.services.batch_processor import DB_CONFIG as NPCI_DB
# from dmi.services.batch_processor import DB_CONFIG as DMI_DB

load_dotenv(override=True)

CLIENT_DB_CONFIGS = {
    "BlueDart": BD_DB,
    "L&T": LT_DB,
    "NPCI": NPCI_DB,
    # "DMI": DMI_DB,
}

SUMMARY_SQL = """
    SELECT
        COUNT(*) AS total,
        COALESCE(SUM(CASE WHEN LOWER(priority) = 'critical' THEN 1 ELSE 0 END), 0) AS critical_cnt,
        COALESCE(SUM(CASE WHEN LOWER(priority) = 'high' THEN 1 ELSE 0 END), 0) AS high_cnt,
        COALESCE(SUM(CASE WHEN LOWER(priority) = 'medium' THEN 1 ELSE 0 END), 0) AS medium_cnt,
        COALESCE(SUM(CASE WHEN LOWER(priority) = 'low' THEN 1 ELSE 0 END), 0) AS low_cnt,
        COALESCE(SUM(CASE WHEN LOWER(sentiment) = 'negative' THEN 1 ELSE 0 END), 0) AS neg_cnt,
        COALESCE(SUM(CASE WHEN LOWER(sentiment) = 'neutral' THEN 1 ELSE 0 END), 0) AS neu_cnt,
        COALESCE(SUM(CASE WHEN LOWER(sentiment) = 'positive' THEN 1 ELSE 0 END), 0) AS pos_cnt,
        COALESCE(SUM(CASE WHEN is_gibberish = 1 THEN 1 ELSE 0 END), 0) AS gib_cnt
    FROM AI_Analyzed
    WHERE DATE(created_at) = CURDATE()
"""


async def fetch_client_metrics(client_name: str, db_cfg: Dict) -> Dict:
    """Query today's processed metrics from a client's AI_Analyzed table."""
    empty = {
        "total": 0, "critical_cnt": 0, "high_cnt": 0, "medium_cnt": 0, "low_cnt": 0,
        "neg_cnt": 0, "neu_cnt": 0, "pos_cnt": 0, "gib_cnt": 0, "db_error": None,
    }
    try:
        pool = await aiomysql.create_pool(**db_cfg, minsize=1, maxsize=2)
        try:
            async with pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(SUMMARY_SQL)
                    row = await cur.fetchone()
                    if row:
                        for k in empty:
                            if k != "db_error":
                                empty[k] = int(row.get(k) or 0)
        finally:
            pool.close()
            await pool.wait_closed()
    except Exception as e:
        empty["db_error"] = str(e)
    return empty


async def collect_all_client_metrics(run_results: Optional[Dict[str, Dict]] = None) -> List[Dict]:
    """Collect DB metrics and merge with batch execution statuses for all 4 clients."""
    run_results = run_results or {}
    rows = []
    for client_name, db_cfg in CLIENT_DB_CONFIGS.items():
        metrics = await fetch_client_metrics(client_name, db_cfg)
        exec_info = run_results.get(client_name, {})
        error_msg = exec_info.get("error") or metrics.get("db_error")
        status = "FAILED" if error_msg else exec_info.get("status", "SUCCESS")
        rows.append({
            "client": client_name,
            "status": status,
            "error": error_msg,
            "duration_sec": exec_info.get("duration_sec"),
            **metrics,
        })
    return rows


def build_report_email(
    client_rows: List[Dict],
    data_date: Optional[str] = None,
    processed_at: Optional[str] = None,
) -> Dict[str, str]:
    """Build subject, HTML body, and plain-text body for the DS team summary email."""
    now = datetime.now()
    data_date = data_date or (now - timedelta(days=1)).strftime("%Y-%m-%d")
    processed_at = processed_at or now.strftime("%Y-%m-%d %H:%M:%S")

    failed_clients = [r for r in client_rows if r["status"] != "SUCCESS"]
    overall_status = "SUCCESS" if not failed_clients else f"ISSUES DETECTED ({len(failed_clients)} Failed)"

    totals = {
        k: sum(r.get(k, 0) for r in client_rows)
        for k in ("total", "critical_cnt", "high_cnt", "medium_cnt", "low_cnt", "neg_cnt", "neu_cnt", "pos_cnt", "gib_cnt")
    }

    subject = f"[Lightsouts VOC] Daily Batch {overall_status} | Data Date: {data_date} | Total: {totals['total']}"

    # Plain-text summary
    text_lines = [
        f"Lightsouts AI VOC - Daily Batch Report ({overall_status})",
        f"Data Date Processed : {data_date}",
        f"Processed Timestamp : {processed_at}",
        "",
        "Client Summary:",
    ]
    for r in client_rows:
        err_note = f" | Issue: {r['error']}" if r.get("error") else ""
        text_lines.append(
            f"- {r['client']}: {r['status']} | Total={r['total']} "
            f"(Crit={r['critical_cnt']}, High={r['high_cnt']}, Med={r['medium_cnt']}, Low={r['low_cnt']}, "
            f"Neg={r['neg_cnt']}, Neu={r['neu_cnt']}, Pos={r['pos_cnt']}, Gib={r['gib_cnt']}){err_note}"
        )
    text_lines.append(
        f"\nOVERALL TOTAL: {totals['total']} "
        f"(Crit={totals['critical_cnt']}, High={totals['high_cnt']}, Med={totals['medium_cnt']}, Low={totals['low_cnt']}, "
        f"Neg={totals['neg_cnt']}, Neu={totals['neu_cnt']}, Pos={totals['pos_cnt']}, Gib={totals['gib_cnt']})"
    )
    text_lines.extend([
        "",
        "Note: This is a system-generated email. Please do not reply to this email.",
        "Regards,",
        "DS Team Automation",
    ])

    # HTML summary
    badge_color = "#16a34a" if not failed_clients else "#dc2626"
    table_rows_html = ""
    for r in client_rows:
        st_color = "#16a34a" if r["status"] == "SUCCESS" else "#dc2626"
        issue_html = f"<span style='color:#dc2626;'>{r['error']}</span>" if r.get("error") else "None"
        table_rows_html += (
            f"<tr>"
            f"<td><b>{r['client']}</b></td>"
            f"<td style='color:{st_color};font-weight:bold;'>{r['status']}</td>"
            f"<td align='right'><b>{r['total']}</b></td>"
            f"<td align='right'>{r['critical_cnt']}</td>"
            f"<td align='right'>{r['high_cnt']}</td>"
            f"<td align='right'>{r['medium_cnt']}</td>"
            f"<td align='right'>{r['low_cnt']}</td>"
            f"<td align='right'>{r['neg_cnt']}</td>"
            f"<td align='right'>{r['neu_cnt']}</td>"
            f"<td align='right'>{r['pos_cnt']}</td>"
            f"<td align='right'>{r['gib_cnt']}</td>"
            f"<td>{issue_html}</td>"
            f"</tr>"
        )

    html = f"""
    <html>
      <body style="font-family: Arial, sans-serif; color: #1e293b; font-size: 13px;">
        <h2 style="margin-bottom:4px;">Lightsouts AI VOC — Daily Processing Summary</h2>
        <p style="margin-top:0;">
          <b>Status:</b> <span style="color:{badge_color};font-weight:bold;">{overall_status}</span><br/>
          <b>Data Date Processed:</b> {data_date}<br/>
          <b>Processed At:</b> {processed_at}
        </p>
        <table border="1" cellpadding="6" cellspacing="0" style="border-collapse:collapse;border-color:#cbd5e1;width:100%;">
          <thead style="background:#f1f5f9;">
            <tr>
              <th align="left">Client</th>
              <th align="left">Status</th>
              <th align="right">Total</th>
              <th align="right">Critical</th>
              <th align="right">High</th>
              <th align="right">Medium</th>
              <th align="right">Low</th>
              <th align="right">Negative</th>
              <th align="right">Neutral</th>
              <th align="right">Positive</th>
              <th align="right">Gibberish</th>
              <th align="left">Issues / Errors</th>
            </tr>
          </thead>
          <tbody>
            {table_rows_html}
            <tr style="background:#f8fafc;font-weight:bold;">
              <td>TOTAL</td>
              <td>{overall_status}</td>
              <td align="right">{totals['total']}</td>
              <td align="right">{totals['critical_cnt']}</td>
              <td align="right">{totals['high_cnt']}</td>
              <td align="right">{totals['medium_cnt']}</td>
              <td align="right">{totals['low_cnt']}</td>
              <td align="right">{totals['neg_cnt']}</td>
              <td align="right">{totals['neu_cnt']}</td>
              <td align="right">{totals['pos_cnt']}</td>
              <td align="right">{totals['gib_cnt']}</td>
              <td>{"See errors above" if failed_clients else "All clients processed cleanly"}</td>
            </tr>
          </tbody>
        </table>
        <p style="margin-top:14px;color:#64748b;font-size:12px;">
          <i>Note: This is a system-generated email. Please do not reply to this email.</i>
        </p>
        <p style="margin-top:8px;">
          Regards,<br/>
          <b>DS Team Automation</b>
        </p>
      </body>
    </html>
    """
    return {"subject": subject, "text": "\n".join(text_lines), "html": html}


def _parse_recipients() -> List[str]:
    import json
    import re
    raw = (os.getenv("DS_TEAM_EMAILS") or os.getenv("RECIPIENT_EMAILS") or "").strip()
    if raw == "[" or (raw.startswith("[") and not raw.endswith("]")):
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                m = re.search(r"^(?:DS_TEAM_EMAILS|RECIPIENT_EMAILS)\s*=\s*(\[.*?\])", f.read(), re.MULTILINE | re.DOTALL)
                if m:
                    raw = m.group(1)
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            return [str(e).strip() for e in parsed if str(e).strip()]
        except Exception:
            return [e.strip(" []\"'\r\n\t") for e in raw.split(",") if "@" in e]
    return [e.strip(" \"'\r\n\t") for e in raw.split(",") if e.strip(" \"'\r\n\t")]


def send_smtp_email(subject: str, text_body: str, html_body: str) -> Dict:
    """Send email to DS team recipients using SMTP settings from .env."""
    smtp_host = (os.getenv("SMTP_HOST") or os.getenv("SMTP_SERVER") or "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = (os.getenv("SMTP_USER") or os.getenv("SMTP_EMAIL") or "").strip()
    smtp_pass = (os.getenv("SMTP_PASSWORD") or "").strip()
    use_tls = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    email_from = (os.getenv("EMAIL_FROM") or smtp_user).strip()
    recipients = _parse_recipients()

    if not smtp_host or not recipients:
        msg = "Email skipped: SMTP_SERVER/SMTP_HOST or RECIPIENT_EMAILS/DS_TEAM_EMAILS not configured in .env."
        logger.warning(msg)
        return {"sent": False, "reason": msg}

    mime_msg = MIMEMultipart("alternative")
    mime_msg["Subject"] = subject
    mime_msg["From"] = email_from or smtp_user
    mime_msg["To"] = ", ".join(recipients)
    mime_msg.attach(MIMEText(text_body, "plain", "utf-8"))
    mime_msg.attach(MIMEText(html_body, "html", "utf-8"))

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.sendmail(mime_msg["From"], recipients, mime_msg.as_string())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
            if use_tls:
                server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.sendmail(mime_msg["From"], recipients, mime_msg.as_string())

    logger.info(f"DS daily summary email sent to {recipients}")
    return {"sent": True, "recipients": recipients, "subject": subject}


async def generate_and_send_ds_report(run_results: Optional[Dict[str, Dict]] = None) -> Dict:
    """Collect client metrics, build the report email, and send it to the DS team."""
    rows = await collect_all_client_metrics(run_results=run_results)
    email_content = build_report_email(rows)
    send_status = send_smtp_email(email_content["subject"], email_content["text"], email_content["html"])
    return {
        "email_status": send_status,
        "subject": email_content["subject"],
        "clients": rows,
    }


if __name__ == "__main__":
    result = asyncio.run(generate_and_send_ds_report())
    print(result["subject"])
    print("Email status:", result["email_status"])
