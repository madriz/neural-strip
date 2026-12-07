#!/usr/bin/env python3
"""
Publish a hand-made Ideogram image as a Neural Strip cartoon, in one command.

    python publish_manual.py                    today's joke (pending_post.json on daily-output)
    python publish_manual.py --date 2026-11-24  an earlier day, rebuilt from its "Cartoon ready" issue

What it does, stopping with a plain message at the first problem:
  1. Reads the joke: daily-output's pending_post.json, or with --date the
     pending_post.json block in that day's "Cartoon ready for DATE" issue.
  2. Finds the Ideogram download (*_cover.jpg/png/webp in Downloads) saved after the
     issue opened and not already on the site. Exactly one, or it stops and lists
     them (choose with --image PATH). Shows it and asks before going on.
  3. Makes it 1024x1024 JPEG quality 92, like the automated pipeline did.
  4. In a temporary git worktree (your checkout is never touched): writes
     website/images/DATE.jpg and inserts the entry into website/cartoons.json in
     date order, the same entry publish.py writes. Below the hero it is marked
     "backfilled". One commit, explicit paths, pushed to main.
  5. Watches the Pages deploy and re-runs it on the "No artifacts named
     github-pages" error, then checks the live cartoons.json and the live image.
     Only then does it report success and close the issue.

Other options: --replace (replace a date already published), --dry-run (everything up to
the commit, then discard), --branch NAME (push to a test branch: no deploy, no issue close),
--downloads DIR, --image PATH, --no-open (do not open the image before asking).

Needs: git, gh (logged in), Pillow (pip install pillow).
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date as Date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "pipeline"))
import ready_issue  # noqa: E402  (issue body format, shared with daily.yml)

SITE = "https://neuralstrip.com"
PAGES_WORKFLOW = "pages.yml"
IMAGE_SIZE = 1024
JPEG_QUALITY = 92
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
ARTIFACT_ERROR = 'No artifacts named "github-pages" were found'
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


class Fail(Exception):
    """A stop with a readable message. state says what was and was not changed."""


STATE = {"text": "Nothing was published: no commit was made, nothing was pushed."}


def say(msg=""):
    print(msg, flush=True)


def run(cmd, cwd=None, check=True, input_bytes=None):
    """Run a command; return stdout as text. On failure raise Fail with its stderr."""
    proc = subprocess.run(cmd, cwd=cwd or ROOT, capture_output=True, input=input_bytes,
                          env={**os.environ, "GH_PROMPT_DISABLED": "1", "MSYS_NO_PATHCONV": "1"})
    out = proc.stdout.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip() or out.strip()
        raise Fail(f"Command failed: {' '.join(cmd)}\n  {err}")
    return out


def gh_json(args):
    return json.loads(run(["gh", *args]) or "null")


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def blob_hash(data: bytes) -> str:
    """Git's blob id for these bytes, to compare with files on the site without a checkout."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# ── 1. The joke ─────────────────────────────────────────────────────────────

def find_issue(day):
    title = f"Cartoon ready for {day}"
    found = gh_json(["issue", "list", "--state", "all", "--limit", "20",
                     "--search", f'"{title}" in:title',
                     "--json", "number,title,state,createdAt"]) or []
    found = [i for i in found if i["title"] == title]
    if not found:
        return None
    # Prefer an open issue, then the newest one.
    found.sort(key=lambda i: (i["state"] == "OPEN", i["createdAt"]), reverse=True)
    return found[0]


def pending_from_issue(issue):
    """The newest pending_post block in the issue: a rerun comments a newer joke."""
    full = gh_json(["issue", "view", str(issue["number"]), "--json", "body,comments"])
    texts = [full.get("body", "")] + [c.get("body", "") for c in full.get("comments", [])]
    for text in reversed(texts):
        pending = ready_issue.extract(text)
        if pending:
            return pending
    return None


def load_pending(args):
    daily = json.loads(run(["git", "show", "origin/daily-output:pipeline/pending_post.json"]))
    if not args.date:
        day = daily.get("cartoon_date") or daily["generated_at"][:10]
        return daily, day, find_issue(day), "daily-output pending_post.json"

    day = args.date
    issue = find_issue(day)
    if issue:
        pending = pending_from_issue(issue)
        if pending:
            if pending.get("cartoon_date") != day:
                raise Fail(f"Issue #{issue['number']} holds a joke for {pending.get('cartoon_date')}, not {day}.")
            return pending, day, issue, f"issue #{issue['number']}"
    if daily.get("cartoon_date") == day:
        return daily, day, issue, "daily-output pending_post.json"
    where = f"Issue #{issue['number']}" if issue else f'No "Cartoon ready for {day}" issue found, and'
    raise Fail(f"{where} has no pending_post.json block, and daily-output holds "
               f"{daily.get('cartoon_date')}, not {day}. Cannot build a complete entry for {day}.")


# ── 2. The image ────────────────────────────────────────────────────────────

def process_image(path: Path) -> bytes:
    from PIL import Image
    try:
        im = Image.open(path)
        im.load()
    except Exception as e:
        raise Fail(f"Cannot read {path.name} as an image: {e}")
    w, h = im.size
    if abs(w - h) > 0.01 * max(w, h):
        raise Fail(f"{path.name} is {w}x{h}, not square. Ideogram aspect must be 1:1. Not cropping.")
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    if im.size != (IMAGE_SIZE, IMAGE_SIZE):
        im = im.resize((IMAGE_SIZE, IMAGE_SIZE), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def site_images(ref):
    """{blob id: path} for every image under website/images on ref."""
    out = run(["git", "ls-tree", "-r", ref, "--", "website/images"])
    blobs = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        blobs[meta.split()[2]] = path
    return blobs


def pick_image(args, day, since, published):
    """Return (path, processed bytes). Never guesses between several candidates."""
    if args.image:
        cands = [Path(args.image).expanduser()]
        if not cands[0].is_file():
            raise Fail(f"--image {cands[0]} does not exist.")
    else:
        folder = Path(args.downloads).expanduser()
        if not folder.is_dir():
            raise Fail(f"Downloads folder {folder} not found (use --downloads DIR).")
        cands = [p for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES and "_cover" in p.stem
                 and datetime.fromtimestamp(p.stat().st_mtime, timezone.utc) >= since]

    fresh, skipped = [], []
    for p in sorted(cands, key=lambda p: p.stat().st_mtime):
        data = process_image(p)
        raw = blob_hash(p.read_bytes())
        hit = published.get(raw) or published.get(blob_hash(data))
        if hit and not (args.replace and hit.endswith(f"/{day}.jpg")):
            skipped.append((p, hit))
        else:
            fresh.append((p, data))

    if args.image and skipped:
        raise Fail(f"{skipped[0][0].name} is already on the site as {skipped[0][1]}. "
                   "Publishing it again would change nothing.")
    if not fresh:
        msg = (f"No new Ideogram image in {args.downloads} for {day}: looked for *_cover.jpg/png/webp "
               f"saved after {since.astimezone():%Y-%m-%d %H:%M} that is not already on the site.")
        if skipped:
            msg += (f"\n  Skipped {len(skipped)} already on the site, newest: "
                    + "; ".join(f"{p.name[:40]}... = {hit.rsplit('/', 1)[-1]}" for p, hit in skipped[-3:]))
        raise Fail(msg + "\n  Save the image from Ideogram to Downloads, or pass --image PATH.")
    if len(fresh) > 1:
        listing = "\n".join(f"    {datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d %H:%M:%S}  {p}"
                            for p, _ in fresh)
        raise Fail(f"{len(fresh)} unpublished Ideogram images could belong to {day}; not guessing:\n"
                   f"{listing}\n  Choose one with --image PATH.")
    return fresh[0]


# ── 3. The entry ────────────────────────────────────────────────────────────

def build_entry(pending, day, old=None):
    path = f"/images/{day}.jpg"
    y, m, d = day.split("-")
    entry = {
        "id": day,
        "date": day,
        "date_display": f"{MONTHS[int(m)]} {int(d)}, {y}",
        "headline": pending.get("headline", ""),
        "setup": pending.get("setup", ""),
        "punchline": pending.get("punchline", ""),
        "caption": pending.get("instagram_caption", ""),
        "source_url": pending.get("source_url", ""),
        "image_prompt": pending.get("image_prompt", ""),
        "image": path,
        "image_url": path,
        "instagram_url": (old or {}).get("instagram_url", ""),
        "likes": (old or {}).get("likes", 0),
        "dislikes": (old or {}).get("dislikes", 0),
    }
    missing = [k for k in ("headline", "punchline", "image_prompt") if not entry[k]]
    if missing:
        raise Fail(f"The joke for {day} has no {', '.join(missing)}. Not publishing an incomplete entry.")
    return entry


def insert_entry(data, entry, replace):
    entries = data["cartoons"]
    day = entry["id"]
    old = next((c for c in entries if c.get("id") == day), None)
    if old and not replace:
        raise Fail(f"{day} is already published (\"{old.get('headline', '')[:70]}\"). "
                   "Use --replace to replace it.")
    if old:
        entries.remove(old)
    pos = next((i for i, c in enumerate(entries) if c.get("date", "") < day), len(entries))
    if pos > 0 or (old and old.get("backfilled")):
        entry["backfilled"] = True
    entries.insert(pos, entry)
    return pos, old


def check_cartoons(data, before_count, replaced):
    entries = data["cartoons"]
    ids = [c["id"] for c in entries]
    if len(ids) != len(set(ids)):
        raise Fail("cartoons.json would have duplicate ids. Nothing written.")
    if any(entries[i]["date"] < entries[i + 1]["date"] for i in range(len(entries) - 1)):
        raise Fail("cartoons.json would not be newest-first. Nothing written.")
    want = before_count if replaced else before_count + 1
    if len(entries) != want:
        raise Fail(f"cartoons.json would have {len(entries)} entries, expected {want}. Nothing written.")


# ── 5. Deploy and live check ────────────────────────────────────────────────

def watch_pages(sha, max_reruns=2):
    run_id = None
    for _ in range(24):  # the push event can take a little while to start a run
        runs = gh_json(["run", "list", "--workflow", PAGES_WORKFLOW, "--commit", sha,
                        "--json", "databaseId,status,conclusion"]) or []
        if runs:
            run_id = runs[0]["databaseId"]
            break
        time.sleep(5)
    if not run_id:
        raise Fail(f"No {PAGES_WORKFLOW} run started for {sha[:7]} within 2 minutes.")
    say(f"  Deploy run: https://github.com/madriz/neural-strip/actions/runs/{run_id}")

    reruns = 0
    while True:
        deadline = time.time() + 15 * 60
        while True:
            r = gh_json(["run", "view", str(run_id), "--json", "status,conclusion"])
            if r["status"] == "completed":
                break
            if time.time() > deadline:
                raise Fail(f"Deploy run {run_id} still not finished after 15 minutes.")
            time.sleep(10)
        if r["conclusion"] == "success":
            return run_id
        log = run(["gh", "run", "view", str(run_id), "--log-failed"], check=False)
        errors = [l.split("Z ", 1)[-1] for l in log.splitlines() if "##[error]" in l][-6:]
        if ARTIFACT_ERROR in log and reruns < max_reruns:
            reruns += 1
            say(f"  Deploy hit the artifact lookup error; re-running ({reruns}/{max_reruns})...")
            run(["gh", "run", "rerun", str(run_id), "--failed"])
            time.sleep(10)
            continue
        raise Fail(f"Website deploy {r['conclusion']} (run {run_id}):\n    " +
                   "\n    ".join(errors or ["(no error lines; see the run)"]) +
                   f"\n  Re-run it with: gh run rerun {run_id} --failed")


def fetch(url):
    req = urllib.request.Request(f"{url}?cb={int(time.time() * 1000)}",
                                 headers={"User-Agent": "neural-strip-publish", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except urllib.error.URLError:
        return 0, b""


def verify_live(entry, image_bytes, minutes=8):
    want_sha = hashlib.sha256(image_bytes).hexdigest()
    deadline = time.time() + minutes * 60
    seen = "nothing yet"
    while time.time() < deadline:
        status, body = fetch(f"{SITE}/cartoons.json")
        live = None
        if status == 200:
            try:
                live = next((c for c in json.loads(body)["cartoons"] if c.get("id") == entry["id"]), None)
            except (ValueError, KeyError):
                live = None
        istatus, ibody = fetch(f"{SITE}{entry['image']}")
        entry_ok = bool(live) and live.get("headline") == entry["headline"] and live.get("image") == entry["image"]
        image_ok = istatus == 200 and hashlib.sha256(ibody).hexdigest() == want_sha
        if entry_ok and image_ok:
            return
        seen = (f"cartoons.json {status}, entry {'matches' if entry_ok else 'missing or old'}; "
                f"image {istatus}, {'matches' if image_ok else 'missing or old'}")
        time.sleep(15)
    raise Fail(f"Deploy finished but after {minutes} minutes the live site still shows: {seen}.")


# ── Main ────────────────────────────────────────────────────────────────────

def confirm(question):
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main():
    ap = argparse.ArgumentParser(description="Publish an Ideogram image as a Neural Strip cartoon.")
    ap.add_argument("--date", type=lambda s: Date.fromisoformat(s).isoformat(),
                    help="publish this YYYY-MM-DD from its Cartoon ready issue (for missed days)")
    ap.add_argument("--image", help="use this file instead of searching Downloads")
    ap.add_argument("--downloads", default=str(Path.home() / "Downloads"), help="folder to search")
    ap.add_argument("--replace", action="store_true", help="replace a date that is already published")
    ap.add_argument("--dry-run", action="store_true", help="do everything except commit and push")
    ap.add_argument("--branch", default="main", help="push here instead of main (test runs only)")
    ap.add_argument("--no-open", action="store_true", help="do not open the image before asking")
    args = ap.parse_args()

    for tool in ("git", "gh"):
        if not shutil.which(tool):
            raise Fail(f"{tool} is not on PATH.")
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise Fail("Pillow is not installed: pip install pillow")
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        raise Fail("gh is not logged in: gh auth login")

    ref = f"origin/{args.branch}"
    say("Fetching main and daily-output...")
    run(["git", "fetch", "--quiet", "origin", "main", "daily-output"]
        + ([args.branch] if args.branch != "main" else []))

    pending, day, issue, source = load_pending(args)
    since = parse_time(issue["createdAt"]) if issue else parse_time(pending["generated_at"])
    if not args.date and day != Date.today().isoformat():
        say(f"Note: daily-output holds the joke for {day}, not today ({Date.today()}).")

    data = json.loads(run(["git", "show", f"{ref}:website/cartoons.json"]))
    before = len(data["cartoons"])
    old = next((c for c in data["cartoons"] if c.get("id") == day), None)
    if old and not args.replace:
        raise Fail(f"{day} is already published (\"{old.get('headline', '')[:70]}\"). "
                   "Use --replace to replace it.")

    img_path, img_bytes = pick_image(args, day, since, site_images(ref))
    entry = build_entry(pending, day, old)
    pos, _ = insert_entry(data, entry, args.replace)
    check_cartoons(data, before, bool(old))
    where = "the hero (newest)" if pos == 0 else f"the archive, after {data['cartoons'][pos - 1]['id']}, backfilled"
    old_blob = next((b for b, p in site_images(ref).items() if p == f"website/images/{day}.jpg"), None)
    if old and old_blob == blob_hash(img_bytes) and old == entry:
        raise Fail(f"{day} is already published with this exact image and text. Nothing to do.")

    mtime = datetime.fromtimestamp(img_path.stat().st_mtime)
    say("")
    say(f"  Date:      {day}   ({'REPLACES the current entry' if old else 'new'}; goes in {where})")
    say(f"  Joke from: {source}" + (f"; issue #{issue['number']} is {issue['state'].lower()}" if issue else ""))
    say(f"  Headline:  {entry['headline']}")
    say(f"  Setup:     {entry['setup']}")
    say(f"  Punchline: {entry['punchline']}")
    say(f"  Image:     {img_path}")
    say(f"             saved {mtime:%Y-%m-%d %H:%M:%S}, {img_path.stat().st_size:,} bytes"
        f" -> {IMAGE_SIZE}x{IMAGE_SIZE} JPEG q{JPEG_QUALITY}, {len(img_bytes):,} bytes")
    if args.branch != "main":
        say(f"  Branch:    {args.branch} (TEST: no deploy, issue left open)")
    say("")
    if not args.no_open and hasattr(os, "startfile"):
        try:
            os.startfile(str(img_path))
        except OSError:
            pass
    if not confirm(f"Publish this image as {day}? [y/N] "):
        raise Fail("Stopped at your answer.")

    work = Path(tempfile.mkdtemp(prefix="ns-publish-"))
    try:
        run(["git", "worktree", "add", "--quiet", "--detach", str(work), ref])
        (work / "website" / "images" / f"{day}.jpg").write_bytes(img_bytes)
        (work / "website" / "cartoons.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        run(["git", "add", "--", f"website/images/{day}.jpg", "website/cartoons.json"], cwd=work)
        stat = run(["git", "diff", "--cached", "--stat"], cwd=work).strip()
        if not stat:
            raise Fail("Nothing changed after writing the files. Not committing.")
        say(stat)
        if args.dry_run:
            say("\nDRY RUN: nothing committed or pushed.")
            return
        verb = "replace" if old else "add"
        msg = (f"publish: {verb} cartoon {day}{' (backfill)' if entry.get('backfilled') else ''}\n\n"
               f"Image {img_path.name}, {IMAGE_SIZE}x{IMAGE_SIZE} JPEG q{JPEG_QUALITY}. "
               f"Joke from {source}. Published with publish_manual.py.")
        run(["git", "commit", "--quiet", "-m", msg], cwd=work)
        sha = run(["git", "rev-parse", "HEAD"], cwd=work).strip()
        push = subprocess.run(["git", "push", "--quiet", "origin", f"HEAD:refs/heads/{args.branch}"],
                              cwd=work, capture_output=True, text=True)
        if push.returncode != 0:
            raise Fail(f"Push to {args.branch} was rejected (did it move meanwhile?):\n  "
                       f"{push.stderr.strip()}\n  Run the command again.")
    finally:
        run(["git", "worktree", "remove", "--force", str(work)], check=False)
        shutil.rmtree(work, ignore_errors=True)

    STATE["text"] = (f"Commit {sha[:7]} IS pushed to {args.branch}, but the cartoon is NOT confirmed live. "
                     "Do not publish it again; fix the deploy instead.")
    say(f"Pushed {sha[:7]} to {args.branch}.")
    if args.branch != "main":
        say(f"\nTEST BRANCH: pushed to {args.branch}, not deployed. No live check, issue left open.")
        return

    say("Watching the website deploy...")
    watch_pages(sha)
    say("Deploy finished. Checking the live site...")
    verify_live(entry, img_bytes)

    closed = ""
    if issue and issue["state"] == "OPEN":
        run(["gh", "issue", "close", str(issue["number"]), "--comment",
             f"Published with publish_manual.py ({sha[:7]}); live at {SITE}{entry['image']}"])
        closed = f"\n  Issue #{issue['number']} closed."
    say(f"\nPUBLISHED {day}, live and verified ({'hero' if pos == 0 else 'archive, backfilled'}).\n"
        f"  Site:  {SITE}/\n  Image: {SITE}{entry['image']}\n  Commit: {sha[:7]}{closed}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except Fail as e:
        say(f"\nPUBLISH FAILED: {e}\n  {STATE['text']}")
        sys.exit(1)
    except KeyboardInterrupt:
        say(f"\nInterrupted.\n  {STATE['text']}")
        sys.exit(1)
