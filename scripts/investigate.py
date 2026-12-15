"""Run the AI investigation on a ticket and approve or reject its proposal from the command line.

    python scripts/investigate.py run TCK-1004                    # 4 agents -> proposal (changes nothing)
    python scripts/investigate.py show 1                          # print an investigation again
    python scripts/investigate.py approve 1 --by "Your Name"      # apply fix + re-run + verify
    python scripts/investigate.py reject 1 --by "Your Name" --reason "wrong part"
"""
import argparse
import json
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import syncora" when run as a script
from syncora.ai import investigation  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")


def _short(text, width: int = 160) -> str:
    return textwrap.shorten(str(text).replace("\n", " "), width=width, placeholder=" ...")


def show(investigation_id: int) -> None:
    inv = investigation.get_investigation(investigation_id)
    print(f"\n=== Investigation #{inv['investigation_id']} for {inv['ticket_id']}  status: {inv['status']}  "
          f"model: {inv['model']}  tokens: {inv['tokens_used']}")
    print("\nAgent steps:")
    for step in inv["steps"] or []:
        if step["kind"] == "tool_call":
            print(f"  [{step['agent']}] -> {step['tool']}({_short(step['content'], 120)})")
            print(f"  {'':>20}<- {_short(step.get('result') or '(no result)', 140)}")
        elif step["kind"] == "refused":
            print(f"  [{step['agent']}] REFUSED: {step['content']}")
        else:
            print(f"  [{step['agent']}] done")
    if inv["triage"]:
        t = inv["triage"]
        print(f"\nTRIAGE      {t['priority']} / {t['feature']} - {t['reason']}")
    if inv["findings"]:
        print(f"\nFINDINGS    {inv['findings']['summary']}")
        for e in inv["findings"]["evidence"]:
            print(f"  - {_short(e['finding'], 170)}")
    if inv["root_cause"]:
        r = inv["root_cause"]
        print(f"\nROOT CAUSE  [{r['root_cause_type']}, confidence {r['confidence']}] {r['root_cause']}")
        print(f"  why this type: {r['type_reasoning']}")
    if inv["proposal"]:
        p = inv["proposal"]
        print(f"\nPROPOSED FIX  {p['fix_id']} {json.dumps({x['name']: x['value'] for x in p['params']})}")
        print(f"  preview (written by the platform, not the AI): {inv['fix_preview']}")
        print(f"  prevention: {p['prevention']}")
        if p["bug_report"]:
            print(f"  bug report: {p['bug_report']['title']}")
        print("\nCUSTOMER REPLY (sent only after approval):\n" + textwrap.indent(p["customer_reply"], "  | "))
    if inv["verification"]:
        print(f"\nRESULT  {inv['status']}: {inv['verification']['detail']}")
    if inv["error"]:
        print(f"\nERROR  {inv['error']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="AI ticket investigation")
    parser.add_argument("action", choices=["run", "show", "approve", "reject"])
    parser.add_argument("target", help="ticket id for 'run', investigation number otherwise")
    parser.add_argument("--by", default="support.engineer", help="who approves / rejects")
    parser.add_argument("--reason", default="", help="why it was rejected")
    args = parser.parse_args()

    if args.action == "run":
        inv_id = investigation.run_investigation(args.target, progress=lambda m: print("  ..", _short(m, 200)))
        show(inv_id)
        print(f"\nNothing has been changed yet. Approve with: python scripts/investigate.py approve {inv_id} --by \"Your Name\"")
    elif args.action == "show":
        show(int(args.target))
    elif args.action == "approve":
        result = investigation.approve(int(args.target), args.by)
        print(f"{'VERIFIED' if result['ok'] else 'VERIFICATION FAILED'}: {result['detail']}")
        if "change" in result:
            print(f"Change applied: {result['change']}")
            print("Nightly re-run:", result["nightly"])
        for doc, where in result.get("docs", {}).items():
            print(f"Documentation  {doc:<11} {where}")
    else:
        if not args.reason:
            parser.error("--reason is required to reject")
        investigation.reject(int(args.target), args.by, args.reason)
        print("Rejected.")


if __name__ == "__main__":
    main()
