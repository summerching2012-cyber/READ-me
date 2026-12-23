#!/usr/bin/env python3
"""
Append newly pushed briefing items to 台账/已推送台账.json (strictly excluding hard-filtered items)
and retain entries within a rolling 30-day window.
"""

import argparse
import json
import os
from datetime import datetime, timedelta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True, help="Path to 台账/已推送台账.json")
    ap.add_argument("--items-json", required=True, help="Path to JSON list of pushed items")
    ap.add_argument("--pushed-date", required=True, help="YYYY-MM-DD")
    args = ap.parse_args()

    if os.path.exists(args.ledger):
        with open(args.ledger, "r", encoding="utf-8") as f:
            ledger = json.load(f)
    else:
        ledger = {"version": "2.0", "updated_at": "", "items": []}

    with open(args.items_json, "r", encoding="utf-8") as f:
        new_items = json.load(f)

    cutoff = (datetime.strptime(args.pushed_date, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
    existing = [it for it in ledger.get("items", []) if it.get("pushed_date", "") >= cutoff]
    seen_urls = {it.get("norm_url") for it in existing if it.get("norm_url")}
    seen_titles = {it.get("title") for it in existing if it.get("title")}

    added = 0
    for it in new_items:
        norm_url = it.get("norm_url", "").strip()
        title = it.get("title", "").strip()
        if (norm_url and norm_url in seen_urls) or (title and title in seen_titles):
            continue
        existing.append({
            "pushed_date": args.pushed_date,
            "pub_date": it.get("pub_date", ""),
            "section": it.get("section", ""),
            "bucket": it.get("bucket", ""),
            "source": it.get("source", ""),
            "title": title,
            "url": it.get("url", ""),
            "norm_url": norm_url,
            "is_sentiment": bool(it.get("is_sentiment", False)),
        })
        if norm_url:
            seen_urls.add(norm_url)
        if title:
            seen_titles.add(title)
        added += 1

    ledger["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ledger["items"] = existing
    with open(args.ledger, "w", encoding="utf-8") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=2)

    print(f"Ledger updated: +{added} new items, total active (<=30d): {len(existing)}")


if __name__ == "__main__":
    main()
