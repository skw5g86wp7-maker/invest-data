#!/usr/bin/env python3
"""Fetch 台灣銀行牌告 USD 即期賣出 and write fx/usd-twd.json.

Source order:
1. Official BOT CSV endpoints (rate.bot.com.tw). GitHub-hosted runners are
   sometimes challenge-blocked by BOT, so this may fail in Actions.
2. HaoRate open-data API v3 (app.haotool.org), which republishes the BOT
   board about every 5 minutes. Attribution per its terms is written into
   the payload source field.

Validation before writing: rate in a sane range, sell > buy when both are
known, source date is today (Asia/Taipei) for the HaoRate path, and the move
versus the previous file is at most 2%. If every source fails or fails
validation, leave the existing file untouched and exit non-zero.
Never write a fake rate.
"""
from __future__ import annotations
import csv, io, json, sys, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fx" / "usd-twd.json"
UA = "Mozilla/5.0 (compatible; invest-data-fx/1.0; +https://github.com/skw5g86wp7-maker/invest-data)"
TZ = timezone(timedelta(hours=8))
HAORATE_URL = "https://app.haotool.org/ratewise/api/v3/latest.json"
HAORATE_ATTRIBUTION = "資料整理：HaoRate 匯率好工具（https://app.haotool.org/ratewise/）"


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

    # Current BOT day CSV (Chinese):
    # USD,本行買入,<cash buy>,<spot buy>,...,本行賣出,<cash sell>,<spot sell>,...
    for row in rows[1:]:
        cells = [c.strip() for c in row]
        if cells and cells[0].upper() == "USD" and "本行賣出" in cells:
            i = cells.index("本行賣出")
            if i + 2 < len(cells):
                rate = float(cells[i + 2])
                if rate > 0:
                    return rate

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


def parse_haorate(payload: dict, now=None):
    """Return (rate, buy, published_at_taipei) for BOT USD spot sell."""
    now = now or datetime.now(TZ)
    for q in payload.get("quotes", []):
        sq = q.get("sourceQuote") or {}
        if (
            q.get("providerId") == "bot"
            and sq.get("subjectCurrency") == "USD"
            and sq.get("priceCurrency") == "TWD"
            and sq.get("deliveryMethod") == "account"
            and sq.get("channel") == "online"
            and sq.get("originalSellField") == "spot.sell"
        ):
            rate = float(sq["providerSellPrice"])
            buy = float(sq["providerBuyPrice"])
            published = datetime.fromisoformat(
                sq["sourcePublishedAt"].replace("Z", "+00:00")
            ).astimezone(TZ)
            if published.date() != now.date():
                raise RuntimeError(
                    f"HaoRate BOT board date {published.date()} is not today {now.date()}"
                )
            return rate, buy, published
    raise RuntimeError("HaoRate v3: BOT USD spot quote not found")


def validate(rate: float, buy, prev) -> None:
    if not (25.0 < rate < 40.0):
        raise RuntimeError(f"rate {rate} outside sane range 25-40")
    if buy is not None and not (0 < buy < rate):
        raise RuntimeError(f"spot buy {buy} not below sell {rate}")
    if prev and isinstance(prev.get("rate"), (int, float)) and prev["rate"] > 0:
        move = abs(rate - prev["rate"]) / prev["rate"]
        if move > 0.02:
            raise RuntimeError(
                f"rate {rate} moved {move:.2%} vs previous {prev['rate']}, refusing"
            )


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv,application/json,text/plain,*/*"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8-sig", errors="replace")


def load_prev():
    if OUT.exists():
        try:
            return json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def write_payload(rate: float, timestamp: datetime, source: str, source_url: str, prev) -> int:
    today = datetime.now(TZ).date()
    if prev and prev.get("rate") == rate:
        prev_ts = str(prev.get("timestamp", ""))
        if prev_ts.startswith(today.isoformat()):
            print(f"already current: rate={rate} date={today}, no rewrite")
            return 0
    payload = {
        "currencyPair": "USD/TWD",
        "rateType": "台灣銀行牌告 即期賣出",
        "rate": rate,
        "timestamp": timestamp.isoformat(timespec="seconds"),
        "source": source,
        "sourceUrl": source_url,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} rate={rate} time={payload['timestamp']} source={source}")
    return 0

def update_history():
    """Best-effort: merge recent Yahoo USD/TWD daily closes into fx/history.json.
    Market-rate history for the trial site's fx-history page. Never raises."""
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/TWD=X?range=1mo&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
        result = data["chart"]["result"][0]
        closes = result["indicators"]["quote"][0]["close"]
        hist_path = ROOT / "fx" / "history.json"
        hist = json.loads(hist_path.read_text()) if hist_path.exists() else {"rates": []}
        rows = {d: v for d, v in hist.get("rates", [])}
        for ts, close in zip(result["timestamp"], closes):
            if close:
                day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
                if 25 < close < 40:
                    rows[day] = round(close, 3)
        hist["source"] = "Yahoo Finance USD/TWD market rate daily close"
        hist["updated"] = max(rows)
        hist["rates"] = [[d, rows[d]] for d in sorted(rows)]
        hist_path.write_text(json.dumps(hist, separators=(",", ":")))
        print(f"history updated to {hist['updated']} ({len(rows)} rows)")
    except Exception as e:
        print(f"history update skipped: {e}", file=sys.stderr)


def main():
    prev = load_prev()
    errors = []

    for url, label in official_urls():
        try:
            rate = parse_bot_csv(fetch(url))
            validate(rate, None, prev)
        except Exception as e:
            errors.append(f"{label}: {e}")
            continue
        update_history()
        return write_payload(
            rate,
            datetime.now(TZ),
            f"台灣銀行牌告匯率（即期賣出）快照 · {label}",
            url,
            prev,
        )

    try:
        rate, buy, published = parse_haorate(json.loads(fetch(HAORATE_URL)))
        validate(rate, buy, prev)
    except Exception as e:
        errors.append(f"HaoRate v3: {e}")
    else:
        update_history()
        return write_payload(
            rate,
            published,
            f"台灣銀行牌告匯率（即期賣出）· {HAORATE_ATTRIBUTION}",
            HAORATE_URL,
            prev,
        )

    print("all FX sources failed; existing file left untouched:", file=sys.stderr)
    for e in errors:
        print(f"  - {e}", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())
