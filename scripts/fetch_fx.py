#!/usr/bin/env python3
"""Fetch 台灣銀行牌告 USD 即期賣出 and write fx/usd-twd.json.

Tries official BOT CSV endpoints only. If every response is a challenge page
or unparsable, leave the existing file untouched and exit non-zero.
Never write a fake rate.
"""
from __future__ import annotations
import csv, io, json, sys, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fx" / "usd-twd.json"
UA = "Mozilla/5.0 (compatible; invest-data-fx/1.0; +https://github.com/skw5g86wp7-maker/invest-data)"
TZ = timezone(timedelta(hours=8))


def official_urls(now=None):
    now = now or datetime.now(TZ)
    today = now.strftime("%Y-%m-%d")
    yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return [
        ("https://rate.bot.com.tw/xrt/flcsv/0/day", "BOT flcsv 當日"),
        (f"https://rate.bot.com.tw/xrt/flcsv/0/{today}", f"BOT flcsv {today}"),
        (f"https://rate.bot.com.tw/xrt/flcsv/0/{yday}", f"BOT flcsv {yday}"),
        ("https://rate.bot.com.tw/xrt/flcsv/0/L6M/USD/1", "BOT USD 近半年歷史"),
    ]


def parse_bot_csv(text: str) -> float:
    text = text.lstrip("\ufeff")
    if text.lstrip().startswith("<") or "challenge" in text.lower() or "captcha" in text.lower():
        raise RuntimeError("BOT returned a challenge/HTML page, not CSV")
    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        raise RuntimeError("empty CSV")
    head = [h.strip() for h in rows[0]]

    # Chinese header: 即期賣出 column
    i_ccy = next((i for i, h in enumerate(head) if "幣別" in h or h.lower() == "currency"), 0)
    i_spot_sell = next((i for i, h in enumerate(head) if "即期" in h and "賣出" in h), None)
    if i_spot_sell is not None:
        candidates = []
        for row in rows[1:]:
            if i_ccy >= len(row) or i_spot_sell >= len(row):
                continue
            ccy = row[i_ccy].strip().upper()
            if ccy == "USD" or ccy.startswith("USD"):
                rate = float(row[i_spot_sell].strip())
                if rate > 0:
                    candidates.append((row[0].strip() if row else "", rate))
        if candidates:
            return candidates[0][1]

    # English / bilingual flcsv and L6M history:
    # USD,Buying,<cash buy>,<spot buy>,...,Selling,<cash sell>,<spot sell>,...
    # 20261201,USD,Buying,...,Selling,<cash sell>,<spot sell>
    dated = []
    for row in rows[1:]:
        cells = [c.strip() for c in row]
        up = [c.upper() for c in cells]
        if "USD" not in up:
            continue
        if "SELLING" in up:
            i = up.index("SELLING")
            # cash sell then spot sell
            if i + 2 < len(cells):
                rate = float(cells[i + 2])
                if rate > 0:
                    dated.append((cells[0], rate))
    if dated:
        # L6M is newest-first; current-day file has one USD row
        return dated[0][1]
    raise RuntimeError("USD 即期賣出 not found")


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv,text/plain,*/*"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8-sig", errors="replace")


def main():
    errors = []
    for url, label in official_urls():
        try:
            text = fetch(url)
        except Exception as e:
            errors.append(f"{label}: fetch failed ({e})")
            continue
        try:
            rate = parse_bot_csv(text)
        except Exception as e:
            errors.append(f"{label}: {e}")
            continue
        now = datetime.now(TZ)
        payload = {
            "currencyPair": "USD/TWD",
            "rateType": "台灣銀行牌告 即期賣出",
            "rate": rate,
            "timestamp": now.isoformat(timespec="seconds"),
            "source": f"台灣銀行牌告匯率（即期賣出）快照 · {label}",
            "sourceUrl": url,
        }
        OUT.parent.mkdir(parents=True, exist_ok=True)
        prev = None
        if OUT.exists():
            try:
                prev = json.loads(OUT.read_text(encoding="utf-8"))
            except Exception:
                prev = None
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {OUT} rate={rate} via {label} time={payload['timestamp']}")
        if prev and prev.get("rate") == rate:
            print("rate unchanged")
        return 0

    print("all official BOT endpoints failed:", file=sys.stderr)
    for e in errors:
        print(f"  - {e}", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())
