"""Copy Claude Code session files into sessions/, redacting only API keys / passwords, then validate.

  python scripts/export_sessions.py            # re-run after the coding session ends for the final export
Copies every file in the Claude project folder(s) for this work: session transcripts (*.jsonl, including
subagent transcripts in subfolders) and the tool outputs the transcripts reference (tool-results/*.txt).
Nothing else in the content is changed. Afterwards every *.jsonl line must parse as JSON and no secret pattern
may remain; the script exits non-zero otherwise.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIRS = [p for p in (Path.home() / ".claude" / "projects").glob("*Harmony*") if p.is_dir()]
SECRET = re.compile(
    r"(gsk_[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_\-]{32,}"
    r"|(?<=GROQ_API_KEY=)[^\s\"'\]{8,}|(?<=password=)[^\s\"'\&]{4,})")


def main():
    if not SRC_DIRS:
        sys.exit("no Claude project folder found")
    out = ROOT / "sessions"
    total, problems, files = 0, [], 0
    for src in SRC_DIRS:
        for f in sorted(p for p in src.rglob("*") if p.is_file()):
            try:
                text = f.read_bytes().decode("utf-8")  # bytes: keep line endings exactly
            except UnicodeDecodeError:
                problems.append(f"skipped non-text file {f.name}")
                continue
            clean, n = SECRET.subn("[REDACTED]", text)
            dest = out / src.name / f.relative_to(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(clean.encode("utf-8"))
            total, files = total + n, files + 1
            lines = None
            if f.suffix == ".jsonl":
                lines = [ln for ln in clean.splitlines() if ln.strip()]
                for i, ln in enumerate(lines, 1):
                    try:
                        json.loads(ln)
                    except json.JSONDecodeError:
                        problems.append(f"{dest.name}: line {i} is not valid JSON")
            if SECRET.search(clean):
                problems.append(f"{dest.name}: secret pattern remains")
            print(f"{dest.relative_to(ROOT)}  ({len(text) // 1024} KB"
                  + (f", {len(lines)} JSON lines" if lines is not None else "") + f", {n} redacted)")
    print(f"done: {files} files, {total} redactions, {len(problems)} problems")
    for p in problems:
        print("  PROBLEM:", p)
    sys.exit(1 if any("not valid JSON" in p or "remains" in p for p in problems) else 0)


if __name__ == "__main__":
    main()
