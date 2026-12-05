"""Copy Claude Code session transcripts into sessions/, redacting only API keys / passwords.

  python scripts/export_sessions.py            # re-run after the coding session ends for the final export
Copies every *.jsonl (including subagent transcripts in subfolders) from the Claude project folder(s)
for this work. Nothing else in the content is changed.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIRS = [p for p in (Path.home() / ".claude" / "projects").glob("*Harmony*") if p.is_dir()]
SECRET = re.compile(
    r"(gsk_[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_\-]{32,}"
    r"|(?<=GROQ_API_KEY=)[^\s\"'\\]{8,}|(?<=password=)[^\s\"'\\&]{4,})")


def main():
    if not SRC_DIRS:
        sys.exit("no Claude project folder found")
    out = ROOT / "sessions"
    total = 0
    for src in SRC_DIRS:
        for f in sorted(src.rglob("*.jsonl")):
            text = f.read_bytes().decode("utf-8")  # bytes: keep line endings exactly
            clean, n = SECRET.subn("[REDACTED]", text)
            dest = out / src.name / f.relative_to(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(clean.encode("utf-8"))
            total += n
            print(f"{dest.relative_to(ROOT)}  ({len(text) // 1024} KB, {n} secrets redacted)")
    print(f"done, {total} redactions")


if __name__ == "__main__":
    main()
