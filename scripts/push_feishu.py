#!/usr/bin/env python3
"""
Push a Markdown briefing file to a Feishu group via Custom Bot Webhook
using Interactive Card format (supports clickable [title](url) hyperlinks).
Automatically splits into multiple cards if content is long.
"""

import argparse
import json
import os
import re
import sys
import urllib.request
import urllib.error


DEFAULT_ENV_FILE = "/home/antigravity/.feishu_briefing.env"
MAX_CARD_CHARS = 7500  # Fits concise daily briefing in a single card well under Feishu's 30KB limit


def load_webhook_url():
    url = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    if url:
        return url
    if os.path.exists(DEFAULT_ENV_FILE):
        with open(DEFAULT_ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("FEISHU_WEBHOOK_URL="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val
    return ""


def split_markdown_chunks(text, max_chars=MAX_CARD_CHARS):
    """Split markdown text cleanly on item/section boundaries without detaching excerpts."""
    raw_lines = text.splitlines()
    blocks = []
    for line in raw_lines:
        if blocks and (line.startswith("   摘录：") or line.startswith("  摘录：")):
            blocks[-1] = blocks[-1] + "\n" + line
        else:
            blocks.append(line)

    chunks = []
    cur = []
    cur_len = 0
    for block in blocks:
        add_len = len(block) + 1
        if cur and cur_len + add_len > max_chars:
            chunks.append("\n".join(cur).strip())
            cur = [block]
            cur_len = add_len
        else:
            cur.append(block)
            cur_len += add_len
    if cur:
        chunks.append("\n".join(cur).strip())
    return [c for c in chunks if c]


def send_card(webhook_url, title, markdown_body, header_template="blue"):
    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {
                "wide_screen_mode": True,
                "enable_forward": True,
            },
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": title,
                },
                "template": header_template,
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": markdown_body,
                }
            ],
        },
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            res = json.loads(body)
            code = res.get("code", res.get("StatusCode"))
            if code != 0:
                raise RuntimeError(f"Feishu webhook returned error: {body}")
            return res
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {err_body}") from e


def strip_excerpts(text):
    """Remove indented '摘录：' lines to keep Feishu cards concise."""
    kept = []
    for line in text.splitlines():
        if line.lstrip().startswith("摘录："):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def strip_sentiment(text):
    """Remove all sentiment ('「舆情」') items and the '三、负面舆情' section from Feishu pushes,
    and renumber remaining items sequentially."""
    lines = text.splitlines()
    out = []
    in_sentiment_section = False
    skip_next_excerpt = False
    seq = 0

    for line in lines:
        stripped = line.strip()
        if re.match(r"^(\*\*)?三、负面舆情(\*\*)?$", stripped):
            in_sentiment_section = True
            continue
        if in_sentiment_section:
            if stripped.startswith("**剔除**") or stripped.startswith("剔除：") or stripped.startswith("**归档**") or stripped.startswith("归档："):
                in_sentiment_section = False
            else:
                continue

        if skip_next_excerpt and stripped.startswith("摘录："):
            skip_next_excerpt = False
            continue
        skip_next_excerpt = False

        if stripped.startswith("「舆情」"):
            skip_next_excerpt = True
            continue

        # Update note line if it mentions negative sentiment annotation
        if "负面舆情不单独检索，仅在入选项识别标注" in line:
            line = line.replace("负面舆情不单独检索，仅在入选项识别标注", "本飞书推送不含舆情相关内容")

        # Renumber surviving numbered items sequentially
        m_num = re.match(r"^(\d+)\.\s+(.*)$", line)
        if m_num:
            seq += 1
            line = f"{seq}. {m_num.group(2)}"

        out.append(line)

    # Collapse redundant blank lines
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return cleaned


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True, help="Feishu card title")
    ap.add_argument("--file", required=True, help="Path to Markdown content to send")
    ap.add_argument("--keep-excerpts", action="store_true", help="Keep '摘录：' lines (omitted by default)")
    ap.add_argument("--keep-sentiment", action="store_true", help="Keep sentiment items/section (omitted by default)")
    ap.add_argument("--dry-run", action="store_true", help="Print card chunks without sending")
    args = ap.parse_args()

    with open(args.file, "r", encoding="utf-8") as f:
        content = f.read().strip()

    if not args.keep_excerpts:
        content = strip_excerpts(content)
    if not args.keep_sentiment:
        content = strip_sentiment(content)

    chunks = split_markdown_chunks(content)
    if args.dry_run:
        print(f"[DRY RUN] Would send {len(chunks)} card(s):")
        for idx, ch in enumerate(chunks, 1):
            t = args.title if len(chunks) == 1 else f"{args.title}（{idx}/{len(chunks)}）"
            print(f"--- CARD {idx}: {t} ({len(ch)} chars) ---")
            print(ch)
        return

    webhook_url = load_webhook_url()
    if not webhook_url:
        print("ERROR: FEISHU_WEBHOOK_URL is not configured.", file=sys.stderr)
        sys.exit(1)

    for idx, ch in enumerate(chunks, 1):
        t = args.title if len(chunks) == 1 else f"{args.title}（{idx}/{len(chunks)}）"
        res = send_card(webhook_url, t, ch)
        print(f"Sent card {idx}/{len(chunks)} ({len(ch)} chars): {res}")


if __name__ == "__main__":
    main()
