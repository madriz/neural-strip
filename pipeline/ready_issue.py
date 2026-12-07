#!/usr/bin/env python3
"""
Body of the morning "Cartoon ready for YYYY-MM-DD" issue, and the reader for it.

The issue shows the joke and the image prompt for a person, and carries the
complete pending_post.json in a collapsed block so publish_manual.py --date can
rebuild a full cartoons.json entry from the issue alone (daily-output only keeps
the latest day).

    python pipeline/ready_issue.py pipeline/pending_post.json RUN_URL > ready.md
"""

import json
import re
import sys

FENCE = "````"  # four backticks, so a stray ``` in the prompt cannot break a block
MARKER = "<!-- pending_post.json -->"
_BLOCK = re.compile(re.escape(MARKER) + r"\s*" + FENCE + r"json\n(.*?)\n" + FENCE, re.S)


def render(p: dict, run_url: str = "") -> str:
    lines = [
        f"**Headline:** {p.get('headline', '')}",
        "",
        f"**Setup:** {p.get('setup', '')}",
        "",
        f"**Punchline:** {p.get('punchline', '')}",
        "",
        "**Image prompt** (Ideogram free tier: style Illustration, aspect 1:1):",
        "",
        FENCE,
        p.get("image_prompt", ""),
        FENCE,
        "",
        f"**Angle:** {p.get('angle', '')}",
        "",
        f"**Scene:** {p.get('scene', '')}",
        "",
        f"**Instagram caption:** {p.get('instagram_caption', '')}",
        "",
        f"Source: {p.get('source_url', '')}",
        "",
        "Then save the image from Ideogram to Downloads and run `python publish_manual.py`"
        " (for an earlier day: `python publish_manual.py --date "
        f"{p.get('cartoon_date', 'YYYY-MM-DD')}`). It publishes, checks the live site and"
        " closes this issue. publish.html still works as a fallback.",
        "",
    ]
    if run_url:
        lines += [f"Run: {run_url}", ""]
    lines += [
        "<details><summary>pending_post.json (read by publish_manual.py)</summary>",
        "",
        MARKER,
        FENCE + "json",
        json.dumps(p, indent=2, ensure_ascii=False),
        FENCE,
        "",
        "</details>",
    ]
    return "\n".join(lines) + "\n"


def extract(text: str):
    """The pending_post dict in an issue body or comment, or None."""
    m = _BLOCK.search((text or "").replace("\r\n", "\n"))
    return json.loads(m.group(1)) if m else None


if __name__ == "__main__":
    pending = json.load(open(sys.argv[1], encoding="utf-8"))
    run_url = sys.argv[2] if len(sys.argv) > 2 else ""
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(render(pending, run_url))
