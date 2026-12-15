"""Inject or reset Syncora's failure scenarios from the command line.

    python scripts/scenario.py list          # which scenarios exist and which are active
    python scripts/scenario.py inject 3      # break something (runs the nightly job)
    python scripts/scenario.py reset 3       # put it back
    python scripts/scenario.py reset all
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import syncora" when run as a script
from syncora import scenarios  # noqa: E402
from syncora.db import query_df  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")   # so characters like "Ø" print correctly on Windows
pd.set_option("display.width", 220)
pd.set_option("display.max_colwidth", 140)


def show_new_problems(after_run_id: int) -> None:
    """Print the WARN/ERROR log lines written by the jobs that just ran."""
    logs = query_df("SELECT job_name, level, error_code, message FROM app_logs "
                    "WHERE run_id > ? AND level IN ('WARN', 'ERROR') ORDER BY log_id", (after_run_id,))
    print("\nWhat the nightly job logged:" if len(logs) else "\nNightly job logged no warnings or errors.")
    if len(logs):
        print(logs.to_string(index=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Inject or reset Syncora failure scenarios")
    parser.add_argument("action", choices=["list", "inject", "reset"])
    parser.add_argument("target", nargs="?", help="scenario number 1-6, or 'all' for reset")
    args = parser.parse_args()

    if args.action == "list":
        print(scenarios.status().to_string(index=False))
        return
    if not args.target:
        parser.error("give a scenario number (or 'all' for reset)")

    last_run = int(query_df("SELECT COALESCE(MAX(run_id), 0) AS r FROM job_runs").r[0])
    if args.action == "reset" and args.target == "all":
        for message in scenarios.reset_all() or ["Nothing to reset."]:
            print(message)
    elif args.action == "inject":
        print(scenarios.inject(int(args.target)))
        show_new_problems(last_run)
    else:
        print(scenarios.reset(int(args.target)))
        show_new_problems(last_run)


if __name__ == "__main__":
    main()
