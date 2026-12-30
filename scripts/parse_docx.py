#!/usr/bin/env python3
"""
Parse daily fund / fintech .docx reports (监管与行业*.docx & 广发基金每日报告*.docx),
extract every article with hyperlinks, merge & deduplicate by URL, check against the
30-day ledger, and tag items matching 排除规则.md v2.
"""

import argparse
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qs

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}

EXPLICIT_KEEP_PATTERNS = [
    ("明确保留①-基金份额发售公告", re.compile(r"基金份额发售公告|发售公告")),
    ("明确保留②-降费公告", re.compile(r"(下调|调低|降低|调整).{0,10}(管理费|托管费|销售服务费)|降费公告")),
    ("明确保留③-基金公司高管变更", re.compile(r"(董事长|总经理|副总经理|督察长|首席信息官|高管).{0,8}(变更|离任|履新|上任|辞任|滞留|被查)")),
]

HARD_EXCLUSION_PATTERNS = [
    (
        "规则1-代销/渠道类公告",
        re.compile(
            r"(新增|增加|变更|取消|调整|终止).{0,20}(代销|销售机构|一级交易商|主?流动性服务商?|主做市|做市商|申购赎回代办)"
            r"|流动性服务商.{0,8}(公告|终止)|提供主?做市服务|(开通|终止).{0,10}(定投|定期定额|转换)业务|转换转入起始日"
        ),
    ),
    (
        "规则2-募集期变动类",
        re.compile(r"延长募集期|募集期延长|延募|提前结束募集|提前结募|募集结束|募集期满未生效"),
    ),
    (
        "规则3-上市/生效/申赎日常公告",
        re.compile(
            r"上市交易公告书?|上市交易的公告|上市交易提示性公告|(?:深交所|上交所|北交所)上市交易|(?:于|）|\))\d{1,2}月\d{1,2}日(?:在.*)?上市|基金合同生效公告"
            r"|(开放|暂停|恢复).{0,12}(日常)?申购.{0,12}(赎回|转换|定期定额)"
            r"|开放日常申赎|\d{1,2}月\d{1,2}日起暂停申购"
        ),
    ),
    (
        "规则4-私募登记备案类",
        re.compile(r"私募基金管理人登记|注销.{0,8}私募基金管理人|私募.{0,8}登记及产品备案"),
    ),
    (
        "规则5-单产品清盘/终止风险",
        re.compile(
            r"(?:资产)?净值连续低于\s*5000\s*万"
            r"|基金合同终止|可能触发(?:基金)?合同终止|触发清盘|终止上市|基金清盘风险|基金清算公告|产品终清盘|亲管产品.*清盘|管到清盘|(?:混合|股票)基金清盘|混基清盘|优选价值清盘"
            r"|(单产品|旗下.{2,25}(基金|ETF|LOF)).{0,12}(清盘|终止上市|基金合同终止|触发终止|资产净值低于)"
        ),
    ),
]

# Exceptions: industry-wide statistics or regulatory system documents
RULE2_EXCEPTION = re.compile(r"年内\d+只基金提前结募|多只基金提前结募")
RULE5_EXCEPTION = re.compile(r"清盘机制|清盘制度|批量清盘|清盘数|洗牌|清盘预警.{0,6}(家|只)")

SENTIMENT_KEYWORDS = re.compile(
    r"处罚|罚单|立案|整改|通报|投诉|高管离任|滞留|爆雷|代销违规|违约|虚假宣传|警示函|市场禁入|行政监管措施|黑客|盗号|索赔|劳动争议|官司缠身|诉讼"
)


def extract_paragraph(p, rels):
    parts = []
    links = []
    instr_url = None
    for child in p:
        ctag = child.tag.split("}")[-1]
        if ctag == "hyperlink":
            rid = child.attrib.get(f"{{{NS['r']}}}id")
            url = rels.get(rid, "")
            txt = "".join(t.text or "" for t in child.findall(".//w:t", NS)).strip()
            if url:
                links.append((txt, url))
                parts.append(f"[{txt}]({url})")
            else:
                parts.append(txt)
        elif ctag == "r":
            instr = "".join(t.text or "" for t in child.findall(".//w:instrText", NS))
            if "HYPERLINK" in instr:
                m = re.search(r'HYPERLINK\s+"([^"]+)"', instr)
                if m:
                    instr_url = m.group(1).strip()
            txt = "".join(t.text or "" for t in child.findall(".//w:t", NS))
            if txt:
                if instr_url:
                    links.append((txt.strip(), instr_url))
                    parts.append(f"[{txt}]({instr_url})")
                    instr_url = None
                else:
                    parts.append(txt)
            for fc in child.findall(".//w:fldChar", NS):
                if fc.attrib.get(f"{{{NS['w']}}}fldCharType") == "end":
                    instr_url = None
    return "".join(parts).strip(), links


def read_docx_lines(path):
    with zipfile.ZipFile(path) as z:
        rels = {}
        if "word/_rels/document.xml.rels" in z.namelist():
            rels_xml = ET.fromstring(z.read("word/_rels/document.xml.rels"))
            for rel in rels_xml:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target")
                if rid and target:
                    rels[rid] = target
        doc = ET.fromstring(z.read("word/document.xml"))
        body = doc.find("w:body", NS)
        rows = []
        for elem in body:
            tag = elem.tag.split("}")[-1]
            if tag == "p":
                text, links = extract_paragraph(elem, rels)
                if text:
                    rows.append((text, links))
            elif tag == "tbl":
                for tr in elem.findall("w:tr", NS):
                    for tc in tr.findall("w:tc", NS):
                        for p in tc.findall(".//w:p", NS):
                            text, links = extract_paragraph(p, rels)
                            if text:
                                rows.append((text, links))
        return rows


def normalize_url(url):
    if not url:
        return ""
    url = url.strip()
    if url.startswith("http://mp.weixin.qq.com/"):
        url = "https://" + url[len("http://"):]
    # Strip volatile tracking params for xiaohongshu / weixin sph / sina
    parsed = urlparse(url)
    if "mp.weixin.qq.com" in parsed.netloc:
        qs = parse_qs(parsed.query)
        keep = {k: qs[k][0] for k in ("__biz", "mid", "idx", "sn") if k in qs}
        if keep:
            q = "&".join(f"{k}={keep[k]}" for k in ("__biz", "mid", "idx", "sn") if k in keep)
            return f"https://mp.weixin.qq.com/s?{q}"
    if "xiaohongshu.com" in parsed.netloc or "weixin.qq.com/sph/" in url:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if "iesdouyin.com" in parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return url.split("?from=")[0]


def infer_date(url, text, default_date):
    # Check URL patterns like 2026-12-22, 2026/1223, 20261222, /2026-12/23/
    for pattern in [
        r"(20\d{2})[-/](\d{2})[-/](\d{2})",
        r"(20\d{2})(\d{2})(\d{2})",
        r"(20\d{2})/(\d{2})(\d{2})",
    ]:
        m = re.search(pattern, url or "")
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                cand = f"{y:04d}-{mo:02d}-{d:02d}"
                if not default_date or cand <= default_date:
                    return cand
    # Check explicit date in text like 2026年12月22日 (ignore future effective dates)
    m = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", text or "")
    if m:
        cand = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        if not default_date or cand <= default_date:
            return cand
    return default_date


def parse_jianguan_doc(path, rows):
    items = []
    report_date = ""
    section = ""
    pending_text = None
    for text, links in rows:
        if re.fullmatch(r"20\d{6}", text):
            report_date = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
            continue
        if text in ("监管方面", "行业方面"):
            section = text
            pending_text = None
            continue
        if links and len(links) == 1 and links[0][1].startswith("http") and text.startswith("[http"):
            url = links[0][1]
            if pending_text:
                m = re.search(r"（([^（）]+)）\s*$", pending_text)
                source = m.group(1).strip() if m else ""
                summary = re.sub(r"（[^（）]+）\s*$", "", pending_text).strip()
                items.append({
                    "source_doc": os.path.basename(path),
                    "doc_section": section or "监管与行业",
                    "title": "",
                    "url": url,
                    "norm_url": normalize_url(url),
                    "media_source": source,
                    "date": infer_date(url, summary, report_date),
                    "summary": summary,
                    "tags": [],
                    "company": "",
                    "repost_count": 0,
                })
                pending_text = None
        else:
            pending_text = text
    return report_date, items


def parse_guangfa_doc(path, rows):
    items = []
    report_date = ""
    major_section = ""
    sub_section = ""
    current_company = ""

    MAJOR_HEADERS = {
        "监管动态", "行业监测", "行业重要新闻", "行业负面敏感新闻监测",
        "竞争组监测", "声誉风险方面", "主动曝光方面", "公司动态",
        "聚焦广发基金", "主动曝光", "赢得媒体", "基金公司微信视频号",
    }
    COMPANIES = {"易方达", "汇添富", "华夏", "富国", "南方", "嘉实", "中欧", "天弘", "招商"}

    for text, links in rows:
        m_date = re.search(r"报告日期[：:]\s*(\d{4})年(\d{1,2})月(\d{1,2})日", text)
        if m_date:
            report_date = f"{int(m_date.group(1)):04d}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"
            continue
        if text.startswith("负面与敏感报道"):
            major_section = "聚焦广发基金"
            sub_section = "负面与敏感报道"
            current_company = "广发"
            continue
        if text in MAJOR_HEADERS:
            if text in ("监管动态", "行业监测", "竞争组监测", "公司动态", "聚焦广发基金", "基金公司微信视频号"):
                major_section = text
                sub_section = text
                current_company = ""
            else:
                sub_section = text
                if major_section == "聚焦广发基金":
                    current_company = "广发"
            continue
        if text in COMPANIES:
            current_company = text
            sub_section = f"竞争组监测-{text}"
            continue
        if not links:
            continue
        # Skip footer link
        if "www.zhangyupai.net" in text:
            continue

        title, url = links[0]
        if not url.startswith("http"):
            continue
        rest = text.replace(f"[{title}]({url})", "", 1).strip()

        media_source = ""
        tags = []
        company = current_company
        repost_count = 0
        summary = ""

        # Pattern A: , 《媒体》 涉及公司:XX , 网络转载N条, 敏感度评级:★... 摘要
        m_neg = re.match(
            r"^[,，]\s*《([^》]+)》\s*(?:记者[^\s]+\s*)?(?:涉及公司:([^\s,，]+)\s*[,，]?\s*)?(?:网络转载(\d+)条[,，]?\s*)?(?:敏感度评级:[★\s]+)?(.*)$",
            rest,
        )
        if m_neg:
            media_source = m_neg.group(1).strip()
            if m_neg.group(2):
                company = m_neg.group(2).strip()
            if m_neg.group(3):
                repost_count = int(m_neg.group(3))
            summary = m_neg.group(4).strip()
            tags.append("行业负面敏感")
        else:
            # Pattern B: ( 主动曝光/赢得/敏感/负面 媒体 [网络转载N条] ) 摘要
            m_paren = re.match(r"^\(\s*([^)]+?)\s*\)\s*(.*)$", rest)
            if m_paren:
                meta = m_paren.group(1).strip()
                summary = m_paren.group(2).strip()
                m_rep = re.search(r"网络转载(\d+)条", meta)
                if m_rep:
                    repost_count = int(m_rep.group(1))
                    meta = re.sub(r"网络转载\d+条", "", meta).strip()
                meta = re.sub(r"点赞[：:]\d+\s*评论[：:]\d+", "", meta).strip()
                for tag_word in ("主动曝光", "赢得", "敏感", "负面"):
                    if meta.startswith(tag_word + " ") or meta == tag_word:
                        tags.append(tag_word)
                        meta = meta[len(tag_word):].strip()
                # Check again for second tag e.g. "敏感 负面 财看明白"
                for tag_word in ("主动曝光", "赢得", "敏感", "负面"):
                    if meta.startswith(tag_word + " ") or meta == tag_word:
                        tags.append(tag_word)
                        meta = meta[len(tag_word):].strip()
                media_source = meta.strip()
            else:
                summary = rest

        items.append({
            "source_doc": os.path.basename(path),
            "doc_section": sub_section or major_section,
            "title": title.strip(),
            "url": url.strip(),
            "norm_url": normalize_url(url),
            "media_source": media_source,
            "date": infer_date(url, f"{title} {summary}", report_date),
            "summary": summary,
            "tags": tags,
            "company": company,
            "repost_count": repost_count,
        })
    return report_date, items


def check_exclusion(item):
    clean_sum = re.sub(r"资料来源[：:][^【\n]+", "", item["summary"])
    haystack = f"{item['title']} {clean_sum}"
    # Check explicit keeps first
    for keep_name, pat in EXPLICIT_KEEP_PATTERNS:
        if pat.search(haystack):
            return False, keep_name
    for rule_name, pat in HARD_EXCLUSION_PATTERNS:
        if pat.search(haystack):
            if rule_name.startswith("规则2") and RULE2_EXCEPTION.search(haystack):
                continue
            if rule_name.startswith("规则5") and RULE5_EXCEPTION.search(haystack):
                continue
            return True, rule_name
    return False, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("docx_files", nargs="+", help="Paths to .docx files")
    ap.add_argument("--ledger", default="", help="Path to 已推送台账.json")
    ap.add_argument("--out", default="", help="Write JSON output to file")
    args = ap.parse_args()

    all_raw = []
    report_date = ""
    for path in args.docx_files:
        rows = read_docx_lines(path)
        fname = os.path.basename(path)
        m_fname_date = re.search(r"(20\d{2})(\d{2})(\d{2})", fname)
        fname_date = f"{m_fname_date.group(1)}-{m_fname_date.group(2)}-{m_fname_date.group(3)}" if m_fname_date else ""
        top_text = " ".join(r[0] for r in rows[:10])
        is_guangfa_fmt = (
            "广发基金" in fname
            or "广发基金每日报告" in top_text
            or "竞争组监测" in top_text
            or "监管动态" in top_text
        )
        if is_guangfa_fmt:
            d, items = parse_guangfa_doc(path, rows)
        else:
            d, items = parse_jianguan_doc(path, rows)
        effective_date = d or fname_date
        if effective_date:
            report_date = effective_date
            for it in items:
                if not it["date"]:
                    it["date"] = effective_date
        all_raw.extend(items)

    # Load 30-day ledger
    ledger_urls = set()
    ledger_titles = set()
    if args.ledger and os.path.exists(args.ledger):
        with open(args.ledger, "r", encoding="utf-8") as f:
            ledger = json.load(f)
        cutoff = None
        if report_date:
            cutoff = (datetime.strptime(report_date, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
        for entry in ledger.get("items", []):
            if cutoff and entry.get("pushed_date", "") < cutoff:
                continue
            if entry.get("norm_url"):
                ledger_urls.add(entry["norm_url"])
            if entry.get("title"):
                ledger_titles.add(entry["title"].strip())

    # Deduplicate by normalized URL across both docs (merge title/summary/section priority)
    SECTION_PRIORITY = {
        "监管动态": 10,
        "行业重要新闻": 9,
        "监管方面": 8,
        "行业方面": 8,
        "行业负面敏感新闻监测": 7,
        "聚焦广发基金": 5,
    }
    merged = {}
    url_dups = 0
    for item in all_raw:
        key = item["norm_url"] or item["title"]
        if key not in merged:
            merged[key] = item
        else:
            url_dups += 1
            cur = merged[key]
            # Merge missing title/summary/source/tags
            if not cur["title"] and item["title"]:
                cur["title"] = item["title"]
            if len(item["summary"]) > len(cur["summary"]):
                cur["summary"] = item["summary"]
            if not cur["media_source"] and item["media_source"]:
                cur["media_source"] = item["media_source"]
            if SECTION_PRIORITY.get(item["doc_section"], 0) > SECTION_PRIORITY.get(cur["doc_section"], 0):
                cur["doc_section"] = item["doc_section"]
            cur["tags"] = sorted(set(cur["tags"] + item["tags"]))
            cur["repost_count"] = max(cur["repost_count"], item["repost_count"])

    ledger_filtered = []
    excluded = []
    candidates = []

    for item in merged.values():
        if item["norm_url"] in ledger_urls or (item["title"] and item["title"] in ledger_titles):
            ledger_filtered.append(item)
            continue
        is_excl, rule = check_exclusion(item)
        item["exclusion_rule"] = rule
        item["has_sentiment_kw"] = bool(SENTIMENT_KEYWORDS.search(f"{item['title']} {item['summary']}"))
        if is_excl:
            excluded.append(item)
        else:
            candidates.append(item)

    result = {
        "report_date": report_date,
        "source_files": [os.path.basename(p) for p in args.docx_files],
        "stats": {
            "raw_total": len(all_raw),
            "url_deduped": url_dups,
            "unique_urls": len(merged),
            "ledger_filtered": len(ledger_filtered),
            "hard_excluded": len(excluded),
            "candidates": len(candidates),
        },
        "excluded": excluded,
        "ledger_filtered": ledger_filtered,
        "candidates": candidates,
    }

    out_str = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out_str)
        print(f"Wrote parsed output to {args.out}: {json.dumps(result['stats'], ensure_ascii=False)}")
    else:
        print(out_str)


if __name__ == "__main__":
    main()
