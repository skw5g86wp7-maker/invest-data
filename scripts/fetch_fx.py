#!/usr/bin/env python3
"""Fetch 台灣銀行牌告 USD 即期賣出 and write fx/usd-twd.json.

If the response is a challenge page or unparsable, leave the existing file
untouched and exit non-zero so a scheduler can alert. Never write a fake rate.
"""
from __future__ import annotations
import csv, io, json, sys, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

BOT_CSV = "https://rate.bot.com.tw/xrt/flcsv/0/day"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fx" / "usd-twd.json"
UA = "Mozilla/5.0 (compatible; invest-data-fx/1.0; +https://github.com/skw5g86wp7-maker/invest-data)"

def parse_bot_csv(text: str) -> float:
    text = text.lstrip("\ufeff")
    if text.lstrip().startswith("<") or "challenge" in text.lower() or "captcha" in text.lower():
        raise RuntimeError("BOT returned a challenge/HTML page, not CSV")
    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        raise RuntimeError("empty CSV")
    head = [h.strip() for h in rows[0]]
    def find(*cands):
        for i,h in enumerate(head):
            for c in cands:
                if c in h:
                    return i
        return None
    i_ccy = find("幣別", "Currency")
    i_sell = find("即期賣出")
    if i_sell is None:
        for i,h in enumerate(head):
            if "Spot" in h and "Sell" in h:
                i_sell = i
                break
    if i_ccy is None: i_ccy = 0
    if i_sell is None: i_sell = 5  # BOT flcsv common layout
    for row in rows[1:]:
        if i_ccy >= len(row) or i_sell >= len(row):
            continue
        ccy = row[i_ccy].strip().upper()
        if ccy == "USD" or ccy.startswith("USD"):
            rate = float(row[i_sell].strip())
            if rate > 0:
                return rate
    raise RuntimeError("USD 即期賣出 not found")

def main():
    req = urllib.request.Request(BOT_CSV, headers={"User-Agent": UA, "Accept": "text/csv,text/plain,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            text = raw.decode("utf-8-sig", errors="replace")
    except Exception as e:
        print(f"fetch failed: {e}", file=sys.stderr)
        return 2
    try:
        rate = parse_bot_csv(text)
    except Exception as e:
        Path("/tmp/bot-fx-failed-head.txt").write_text(text[:500], encoding="utf-8")
        print(f"parse failed: {e}", file=sys.stderr)
        return 3
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz)
    payload = {
        "currencyPair": "USD/TWD",
        "rateType": "台灣銀行牌告 即期賣出",
        "rate": rate,
        "timestamp": now.isoformat(timespec="seconds"),
        "source": "台灣銀行牌告匯率（即期賣出）快照",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    prev = None
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            prev = None
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} rate={rate} time={payload['timestamp']}")
    if prev and prev.get("rate") == rate:
        print("rate unchanged")
    return 0

if __name__ == "__main__":
    sys.exit(main())
