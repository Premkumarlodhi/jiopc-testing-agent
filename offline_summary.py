#offline_summary.py
import json
import sys
import argparse
from pathlib import Path

# ANSI Escape Codes for Terminal UI
class Color:
    GREEN = '\033[92m'
    RED = '\033[91m'
    YELLOW = '\033[93m'
    BLUE = '\033[94m'
    BOLD = '\033[1m'
    RESET = '\033[0m'

def analyze_logs(log_path):
    print(f"\n{Color.BLUE}{Color.BOLD}=== JioPC Telemetry Analysis Report ==={Color.RESET}")
    print(f"Source Log: {log_path}\n")
    
    failures = []
    blocked = []
    summary_metrics = None
    latencies = []
    
    try:
        with open(log_path, 'r') as f:
            for line in f:
                line = line.strip()
                if not line: continue
                
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                
                if record.get("summary"):
                    summary_metrics = record.get("metrics")
                    continue
                
                # Track latencies for successful runs
                if "duration_ms" in record and record.get("result") == "PASS":
                    latencies.append(record["duration_ms"])
                    
                # Collect anomalies — BLOCKED kept separate (inconclusive, not confirmed failure)
                if record.get("result") in ["FAIL", "DEGRADED", "MISSING", "MISPLACED"]:
                    failures.append(record)
                elif record.get("result") == "BLOCKED":
                    blocked.append(record)
                    
        if not summary_metrics:
            print(f"{Color.RED}ERROR: Log file is incomplete or corrupted. No summary block found.{Color.RESET}")
            return

        total_tests = summary_metrics['total']
        pass_rate = (summary_metrics['pass'] / total_tests * 100) if total_tests > 0 else 0.0
        avg_latency = sum(latencies) / len(latencies) if latencies else 0

        # --- High-Level Overview ---
        print(f"{Color.BOLD}[SYSTEM HEALTH]{Color.RESET}")
        print(f"Total Evaluated : {total_tests}")
        
        # Colorize pass rate
        pr_color = Color.GREEN if pass_rate == 100.0 else Color.YELLOW
        print(f"Pass Rate       : {pr_color}{pass_rate:.1f}%{Color.RESET}")
        print(f"Avg Latency     : {avg_latency:.1f} ms\n")
        
        # --- Diagnostic Details ---
        print(f"{Color.BOLD}[DIAGNOSTICS]{Color.RESET}")
        if not failures and not blocked:
            print(f"{Color.GREEN}✔ All components passed perfectly. No anomalies detected.{Color.RESET}")
        else:
            if blocked:
                print(f"{Color.YELLOW}⚠ Inconclusive — requires manual re-check (BLOCKED):{Color.RESET}")
                for rec in blocked:
                    comp = rec.get("component", "UNKNOWN")
                    target = rec.get("test_name", "UNKNOWN")
                    detail = rec.get("detail", "No diagnostic detail provided.")
                    duration = rec.get("duration_ms", 0)
                    print(f"  -> {Color.YELLOW}[{comp}]{Color.RESET} {target} ({duration}ms) : {detail}")
            if failures:
                print(f"{Color.RED}✖ Confirmed Failures:{Color.RESET}")
                for fail in failures:
                    comp = fail.get("component", "UNKNOWN")
                    target = fail.get("test_name", "UNKNOWN")
                    detail = fail.get("detail", "No diagnostic detail provided.")
                    duration = fail.get("duration_ms", 0)
                    print(f"  -> {Color.RED}[{comp}]{Color.RESET} {target} ({duration}ms) : {detail}")
        print(f"\n{Color.BLUE}[TREND ANALYSIS]{Color.RESET}")
        check_regressions(log_path)        
        print(f"\n{Color.BLUE}======================================={Color.RESET}\n")

    except FileNotFoundError:
        print(f"{Color.RED}ERROR: Log file not found at {log_path}{Color.RESET}")
        sys.exit(1)

def check_regressions(log_path):
    """Compares current run to the previous run using run_history.json."""
    history_file = Path(log_path).parent / "run_history.json"

    if not history_file.exists():
        print(f"{Color.YELLOW}No run history found — this is the first recorded run.{Color.RESET}")
        return

    try:
        with open(history_file) as f:
            history = json.load(f)
    except (json.JSONDecodeError, IOError):
        print(f"{Color.YELLOW}Could not read run history — skipping regression check.{Color.RESET}")
        return

    if len(history) < 2:
        print(f"{Color.YELLOW}Only one run in history — nothing to compare against yet.{Color.RESET}")
        return

    prev = history[-2]["metrics"]["components"]
    curr = history[-1]["metrics"]["components"]
    prev_ts = history[-2].get("timestamp", "previous run")

    regressions = []
    improvements = []
    for part in ["PART_A", "PART_B", "PART_C"]:
        prev_fail = prev.get(part, {}).get("fail", 0)
        curr_fail = curr.get(part, {}).get("fail", 0)
        if curr_fail > prev_fail:
            regressions.append(
                f"{part}: failures increased {prev_fail} → {curr_fail} vs {prev_ts}"
            )
        elif curr_fail < prev_fail:
            improvements.append(
                f"{part}: failures decreased {prev_fail} → {curr_fail} vs {prev_ts}"
            )

    if regressions:
        print(f"{Color.RED}{Color.BOLD}[REGRESSION DETECTED]{Color.RESET}")
        for r in regressions:
            print(f"  ⚠  {r}")
    if improvements:
        print(f"{Color.GREEN}[IMPROVEMENT vs PREVIOUS RUN]{Color.RESET}")
        for i in improvements:
            print(f"  ✔  {i}")
    if not regressions and not improvements:
        print(f"{Color.GREEN}✔ No regressions vs {prev_ts}.{Color.RESET}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="JioPC Log Analyzer")
    parser.add_argument('--log', type=str, required=True, help='Path to the JSONL log file')
    args = parser.parse_args()
    
    analyze_logs(args.log)
