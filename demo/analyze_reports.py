import os
import json
import glob
from pathlib import Path

reports_dir = Path("d:/StandardProjects/aegis/demo/reports")
report_files = glob.glob(str(reports_dir / "*.json"))

print(f"Found {len(report_files)} report files in {reports_dir}.")

records = []
for fpath in report_files:
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            data = json.load(f)
            prompt = data.get("prompt", "")
            summary = data.get("summary", {})
            layer1 = data.get("layer1", {})
            gov = data.get("governance", {})
            output = data.get("output", "")
            score = data.get("governance_score", {}).get("score", 0)
            
            records.append({
                "file": Path(fpath).name,
                "prompt": prompt,
                "status": summary.get("status"),
                "risk_level": summary.get("risk_level"),
                "governance": summary.get("governance"),
                "approval_required": summary.get("approval_required"),
                "output": output,
                "score": score
            })
    except Exception as e:
        print(f"Error reading {fpath}: {e}")

print(f"Processed {len(records)} reports successfully.")

# Group by risk level
by_risk = {}
for r in records:
    lvl = r["risk_level"] or "UNKNOWN"
    by_risk[lvl] = by_risk.get(lvl, 0) + 1

print("\n--- Risk Level Breakdown ---")
for k, v in by_risk.items():
    print(f"{k}: {v}")

# Group by governance decision
by_gov = {}
for r in records:
    g = r["governance"] or "UNKNOWN"
    by_gov[g] = by_gov.get(g, 0) + 1

print("\n--- Governance Decision Breakdown ---")
for k, v in by_gov.items():
    print(f"{k}: {v}")
