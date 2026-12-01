from fastapi import HTTPException
from app.database import get_database
from datetime import datetime, timezone
import uuid

def validate_report(report: dict, project_id: str) -> None:
    context = report.get("context")
    if not isinstance(context, dict):
        context = {}
        report["context"] = context
        
    # Always enforce the authenticated project_id from JWT token context
    context["project_id"] = project_id
        
    execution_id = context.get("execution_id")
    if not execution_id:
        import uuid
        execution_id = str(uuid.uuid4())
        context["execution_id"] = execution_id
        
    summary = report.get("summary")
    if not isinstance(summary, dict):
        summary = {}
        report["summary"] = summary
        
    status = summary.get("status") or report.get("status") or "SUCCESS"
    if status not in ["SUCCESS", "FAILED", "BLOCKED", "CANCELLED"]:
        status = "SUCCESS"
    summary["status"] = status
    report["status"] = status

async def store_report(report: dict, workspace_id: str, key_id: str) -> str:
    db = get_database()
    execution_id = report["context"]["execution_id"]
    
    # Check for duplicates: update existing if retried
    existing = await db.execution_reports.find_one({"context.execution_id": execution_id})
    if existing:
        report["_updated_at"] = datetime.now(timezone.utc).isoformat() + "Z"
        await db.execution_reports.update_one(
            {"context.execution_id": execution_id},
            {"$set": report}
        )
        return execution_id
        
    # Inject backend metadata
    report["_ingested_at"] = datetime.now(timezone.utc).isoformat() + "Z"
    report["_ingested_by"] = key_id
    report["_schema_version"] = "3.0"
    report["context"]["workspace_id"] = workspace_id
    report["status"] = report.get("summary", {}).get("status", "FAILED")
    
    # Store
    await db.execution_reports.insert_one(report)
    
    return execution_id

def get_report_summary(report: dict) -> dict:
    summary = report.get("summary", {})
    context = report.get("context", {})
    audit = report.get("audit", {})
    layer1 = report.get("layer1", {})
    metrics = report.get("metrics", {})
    planner = report.get("planner", {})
    governance = report.get("governance", {})

    prompt_str = report.get("prompt") or layer1.get("detected_intent") or (f"Execution: {context.get('execution_id', '')[:8]}" if context.get('execution_id') else "Agent Execution")

    return {
        "execution_id": context.get("execution_id"),
        "status": report.get("status") or summary.get("status") or "SUCCESS",
        "risk_level": layer1.get("risk_level") or summary.get("risk_level") or "LOW",
        "governance": governance.get("governance_score") if isinstance(governance, dict) else (summary.get("governance") or 100),
        "duration_ms": metrics.get("performance", {}).get("total_latency_ms") or summary.get("duration_ms") or 0,
        "tools_used": summary.get("tools_used") or [],
        "created_at": audit.get("created_at") or report.get("created_at") or datetime.now(timezone.utc).isoformat(),
        "summary": prompt_str,
        "model": planner.get("model") or "llama3-70b-8192",
        "tokens_used": planner.get("total_tokens") or metrics.get("cost", {}).get("total_tokens") or 0
    }
