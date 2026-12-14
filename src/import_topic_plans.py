"""One-off import of the local topic planner files into Supabase (TK-1531 Part B).

    python src/import_topic_plans.py            # dry run: shows what would be imported
    python src/import_topic_plans.py --apply    # writes to Supabase

Reads logs/topic_plans/<host>.json (or TOPIC_PLAN_DIR) and, for each file whose host is
a client in the registry, imports:
  - the site profile and the last crawl's post lists, unless Supabase already has them;
  - every plan, with its plan ID unchanged: "used" when its blog is COMPLETED, else "queued".
    A plan whose title or focus keyword repeats one already live for the client is imported
    as "dropped", so its ID is still kept;
  - the backlog ideas (a repeat of a live topic is left out).

Safe to run again: a plan ID already in Supabase is skipped. The JSON files are not
changed or deleted; after the import the planner no longer reads them for registry
clients. A file whose host is not a client is reported and left as it is.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import client_registry
import sheets_client  # noqa: F401 - loads .env, as every entry point does
from blog_status import WRITTEN
from client_registry import ClientRegistry, RegistryError
from site_crawler import host_key
from topic_planner import (
    PROFILE_VERSION,
    TopicPlan,
    _clean,
    default_plan_dir,
    is_plan_id,
    new_plan_id,
)


def topic_key(text: str) -> str:
    """Python twin of the database's public.topic_key: lower case, runs of non-letters -> one space."""
    return re.sub(r"[\W_]+", " ", (text or "").lower()).strip()


class _Taken:
    """The client's live titles and focus keywords, to predict repeats in a dry run."""

    def __init__(self, rows: list[dict]):
        self.keys: set[tuple[str, str]] = set()
        for r in rows:
            self.add(r.get("title", ""), r.get("focus_keyword", ""))

    def clash(self, title: str, keyword: str) -> bool:
        return any(k in self.keys for k in (("t", topic_key(title)), ("k", topic_key(keyword))) if k[1])

    def add(self, title: str, keyword: str) -> None:
        self.keys.update(k for k in (("t", topic_key(title)), ("k", topic_key(keyword))) if k[1])


def _host(url: str) -> str:
    return host_key(url) if "://" in (url or "") else ""


def import_file(reg: ClientRegistry, path: Path, apply: bool) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    host = str(data.get("host") or path.stem)
    client = reg.find_by_host(host)
    out = {"file": path.name, "host": host, "client": client.client_id if client else "",
           "profile": "", "crawl": "", "plans": 0, "used": 0, "dropped": 0, "already": 0,
           "backlog": 0, "backlog_repeats": 0}
    if client is None:
        out["profile"] = "skipped: no client in the registry for this host"
        return out
    cid = client.client_id

    existing = reg.get_site_profile(cid) or {}
    fields: dict = {}
    if isinstance(data.get("profile"), dict) and not existing.get("profile"):
        fields.update(profile=data["profile"], profile_version=int(data.get("profile_version") or 1),
                      profile_updated_at=data.get("profile_updated_at") or None)
        out["profile"] = "imported" if apply else "to import"
    else:
        out["profile"] = "kept (already in Supabase)" if existing.get("profile") else "none in the file"
    cache = data.get("crawl_cache")
    if isinstance(cache, dict) and not existing.get("crawl_cache"):
        fields.update(crawl_cache=cache, crawl_saved_at=cache.get("saved_at") or None)
        out["crawl"] = "imported" if apply else "to import"
    else:
        out["crawl"] = "kept (already in Supabase)" if existing.get("crawl_cache") else "none in the file"
    if fields and apply:
        reg.save_site_profile(cid, fields)

    done = reg.blog_statuses(cid)
    taken = _Taken(reg.list_topic_plans(client_id=cid, statuses=("backlog", "queued", "used"),
                                        columns="title,focus_keyword"))
    for raw in data.get("plans") or []:
        if not isinstance(raw, dict) or not is_plan_id(str(raw.get("plan_id") or "")):
            continue
        plan = TopicPlan.from_dict(raw)
        if reg.get_topic_plan(plan.plan_id):
            out["already"] += 1
            continue
        plan.client_id = cid
        blog_id = f"{cid}-{plan.plan_id}"
        if plan.blog_id not in ("", plan.plan_id, blog_id):
            plan.blog_id = blog_id
        # The blog was written (TK-1525 statuses; COMPLETED before the status flow).
        status = "used" if done.get(plan.plan_id) in WRITTEN | {"COMPLETED"} else "queued"
        row = {"plan_id": plan.plan_id, "client_id": cid, "title": plan.title[:300],
               "focus_keyword": plan.focus_keyword[:120], "status": status, "publish_host": _host(plan.website),
               "plan": plan.to_dict(), "blog_id": blog_id if plan.blog_id == blog_id else ""}
        if plan.created_at:
            row["created_at"] = plan.created_at
        if plan.sheet_row is not None:
            row["sheet_row"] = plan.sheet_row
        if not apply:
            if taken.clash(plan.title, plan.focus_keyword):
                out["dropped"] += 1
            else:
                taken.add(plan.title, plan.focus_keyword)
                out["plans"] += 1
                out["used"] += status == "used"
            continue
        if reg.insert_topic_plan(row):
            out["plans"] += 1
            out["used"] += status == "used"
        else:
            reg.insert_topic_plan({**row, "status": "dropped"})   # a repeat: the ID is still kept
            out["dropped"] += 1

    for entry in data.get("backlog") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("idea"), dict):
            continue
        idea = entry["idea"]
        pid = str(entry.get("plan_id") or "")
        pid = pid if is_plan_id(pid) else new_plan_id()
        title = _clean(idea.get("title"), 300, ellipsis=False)
        keyword = _clean(idea.get("focus_keyword"), 120, ellipsis=False).lower()
        if not apply:
            if taken.clash(title, keyword):
                out["backlog_repeats"] += 1
            else:
                taken.add(title, keyword)
                out["backlog"] += 1
            continue
        publish = str(entry.get("publish_host") or "")
        ok = reg.insert_topic_plan({
            "plan_id": pid, "client_id": cid, "status": "backlog",
            "title": title, "focus_keyword": keyword,
            "publish_host": publish if client_registry._HOST_RE.match(publish) else "",
            "plan": {k: v for k, v in entry.items() if k != "plan_id"}})
        out["backlog" if ok else "backlog_repeats"] += 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write to Supabase (default: dry run)")
    ap.add_argument("--dir", default="", help="folder with the <host>.json files (default: TOPIC_PLAN_DIR)")
    args = ap.parse_args(argv)
    if not client_registry.configured():
        print("error: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
        return 1
    root = Path(args.dir) if args.dir else default_plan_dir()
    files = sorted(root.glob("*.json"))
    if not files:
        print(f"Nothing to import: no .json files in {root}")
        return 0
    print(("Importing" if args.apply else "Dry run (nothing is written; add --apply)") + f": {len(files)} file(s) in {root}")
    reg = ClientRegistry()
    failed = 0
    for path in files:
        try:
            r = import_file(reg, path, args.apply)
        except (RegistryError, ValueError, OSError) as exc:
            failed += 1
            print(f"- {path.name}: FAILED: {exc}")
            continue
        if not r["client"]:
            print(f"- {r['file']}: {r['host']}: {r['profile']}")
            continue
        verb = "imported" if args.apply else "to import"
        print(f"- {r['file']} -> {r['client']}: profile {r['profile']}, crawl {r['crawl']}; "
              f"plans {verb} {r['plans']}" + (f" ({r['used']} used)" if r["used"] else "")
              + (f", {r['dropped']} repeat(s) kept as dropped" if r["dropped"] else "")
              + (f", {r['already']} already in Supabase" if r["already"] else "")
              + f"; backlog {verb} {r['backlog']}"
              + (f" ({r['backlog_repeats']} repeats left out)" if r["backlog_repeats"] else ""))
    print(f"Profile version in this code: {PROFILE_VERSION}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
