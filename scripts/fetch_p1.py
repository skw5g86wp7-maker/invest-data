#!/usr/bin/env python3
"""Fetch NAV, dividends, and 1-year risk/performance for p1 配息分析
funds from invest.fubonlife.com.tw and write docs/data/p1.json.

Only the codes in p1_codes.txt are requested (currently ~11), so the
daily job stays short. A code is overwritten only after a successful
fetch; previous p1.json entries are kept if a run fails mid-way.

Usage:
  python3 scripts/fetch_p1.py
  python3 scripts/fetch_p1.py --codes ESC1,MLE24
"""
from __future__ import annotations

import argparse, json, ssl, sys, time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from collections import defaultdict

ROOT = Path(__file__).resolve().parent.parent
CODES_PATH = ROOT / "p1_codes.txt"
OUT = ROOT / "docs" / "data" / "p1.json"
API = "https://invest.fubonlife.com.tw/api"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
CTX = ssl.create_default_context()
TPE = timezone(timedelta(hours=8))


def now_tpe():
    return datetime.now(TPE)


def fmt_out(d: date | datetime) -> str:
    if isinstance(d, datetime):
        d = d.date()
    return d.strftime("%Y/%m/%d")


def parse_date(s):
    if not s:
        return None
    t = str(s).strip().replace("-", "/")
    for fmt in ("%Y/%m/%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def norm_date(s):
    d = parse_date(s)
    return fmt_out(d) if d else None


def compact(v, nd=6):
    try:
        x = round(float(v), nd)
    except (TypeError, ValueError):
        return None
    if x == int(x):
        return int(x)
    return x


def parse_num(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).replace("%", "").replace(",", "").strip()
    if not t or t.upper() in ("N/A", "NA", "-", "—"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def post(path, body, retries=3):
    data = json.dumps(body, ensure_ascii=False).encode()
    req = Request(API + "/" + path, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": UA,
        "Origin": "https://invest.fubonlife.com.tw",
        "Referer": "https://invest.fubonlife.com.tw/funds/overview",
    })
    last = None
    for i in range(retries):
        try:
            with urlopen(req, timeout=30, context=CTX) as r:
                raw = r.read()
            j = json.loads(raw.decode())
            if j.get("returnCode") != "0000":
                return None, j.get("message") or j.get("returnCode") or "bad returnCode"
            return j, None
        except Exception as e:
            last = e
            time.sleep(0.8 * (i + 1))
    return None, str(last)


def load_codes(only=None):
    codes = []
    if CODES_PATH.exists():
        for line in CODES_PATH.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                codes.append(line)
    if only:
        want = [c.strip() for c in only if c.strip()]
        codes = [c for c in want if c in set(codes)] or want
    # unique, keep order
    seen = set()
    out = []
    for c in codes:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def load_prev():
    if not OUT.exists():
        return {}
    try:
        j = json.loads(OUT.read_text(encoding="utf-8"))
        return j.get("funds") or {}
    except Exception:
        return {}


def fetch_navs(code):
    j, err = post("fund/getFundNavs", {"assetFbCode": code})
    if not j:
        j, err2 = post("etf/getEtfNavs", {"assetFbCode": code})
        if not j:
            return None, err or err2
    rows = j.get("data") or []
    pts = []
    for p in rows:
        if not isinstance(p, dict):
            continue
        d, n = norm_date(p.get("date")), parse_num(p.get("nav"))
        if d and n is not None:
            pts.append((d, n))
    # unique by date, oldest -> newest
    uniq = {}
    for d, n in pts:
        uniq[d] = n
    pts = [(d, uniq[d]) for d in sorted(uniq)]
    if not pts:
        return None, "no NAV points"
    return pts, None


def fetch_divs(code):
    body = {"assetFbCode": code, "startDate": "2000/01/01", "endDate": fmt_out(now_tpe())}
    j, err = post("fund/getFundDividends", body)
    if not j:
        j, err2 = post("etf/getEtfDividends", body)
        if not j:
            return None, err or err2
    rows = j.get("data") or []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if (r.get("status") or "配息") not in ("配息", "撥回"):
            continue
        pay = norm_date(r.get("dividendDate"))
        rec = norm_date(r.get("recordDate"))
        unit = parse_num(r.get("dividendPerUnit"))
        if unit is None:
            unit = parse_num(r.get("dividendAmount"))
        if not pay or unit is None:
            continue
        cur = (r.get("currencyCode") or r.get("currencyName") or "").strip()
        out.append({
            "dividendDate": pay,
            "recordDate": rec,
            "div": compact(unit),
            "currency": cur,
        })
    # newest first, unique by dividendDate
    uniq = {}
    for r in out:
        uniq[r["dividendDate"]] = r
    out = [uniq[d] for d in sorted(uniq, reverse=True)]
    if not out:
        return None, "no dividend rows"
    return out, None


def fetch_perf(code):
    j, err = post("fund/getFundPerformance", {"assetFbCode": code})
    if not j:
        return None, err
    d = j.get("data") or {}
    if not isinstance(d, dict) or not d:
        return None, "empty performance"
    return d, None


def fetch_info(code):
    j, err = post("fund/getFundInfo", {"assetFbCode": code})
    if not j:
        return None, err
    d = j.get("data") or {}
    if not isinstance(d, dict) or not d:
        return None, "empty info"
    return d, None


def yearly_perf(navs, divs):
    """(end NAV - start NAV + cash dividends in calendar year) / start NAV.
    start = previous year-end NAV when available. Only full calendar years."""
    by_year = defaultdict(list)
    for d, n in navs:
        dt = parse_date(d)
        if dt:
            by_year[dt.year].append((dt, n, d))
    div_by_year = defaultdict(list)
    for r in divs:
        dt = parse_date(r["dividendDate"])
        if dt:
            div_by_year[dt.year].append(r["div"] or 0)
    years = sorted(set(by_year) | set(div_by_year))
    perf = {}
    for y in years:
        yn = by_year.get(y) or []
        if not yn:
            continue
        last_d, last_v, last_raw = yn[-1]
        prev = by_year.get(y - 1)
        if not prev:
            continue
        start_v = prev[-1][1]
        if not start_v:
            continue
        if last_d.month != 12:
            continue
        divsum = sum(div_by_year.get(y) or [])
        ret = (last_v - start_v + divsum) / start_v * 100
        perf[str(y)] = compact(ret, 2)
    return perf


def max_dd(navs):
    if not navs:
        return None
    peak = navs[0][1]
    peak_d = navs[0][0]
    trough = navs[0][1]
    trough_d = navs[0][0]
    best = None
    for d, v in navs:
        if v > peak:
            peak, peak_d = v, d
            trough, trough_d = v, d
        if v < trough:
            trough, trough_d = v, d
        dd = (trough - peak) / peak * 100 if peak else 0
        if best is None or dd < best[0]:
            best = (dd, peak_d, peak, trough_d, trough)
    if not best:
        return None
    dd, peak_d, peak, trough_d, trough = best
    rec = None
    tr = parse_date(trough_d)
    for d, v in navs:
        if parse_date(d) and parse_date(d) > tr and v >= peak:
            rec = d
            break

    def ym(s):
        a, b, *_ = s.split("/")
        return f"{a}/{b}"

    return {
        "dd": compact(dd, 1),
        "ddPeriod": f"{ym(peak_d)}–{ym(trough_d)}",
        "ddRec": ym(rec) if rec else "尚未回復",
    }


def nav_on_or_before(navs, day):
    dt = parse_date(day)
    if not dt:
        return None, None
    hit = None
    for d, n in navs:  # oldest -> newest
        pd = parse_date(d)
        if not pd:
            continue
        if pd <= dt:
            hit = (d, n)
        else:
            break
    return hit if hit else (None, None)


def build_fund(code, navs, divs, perf, info):
    rec = {"code": code}
    latest_nav = navs[-1][1] if navs else None
    latest_date = navs[-1][0] if navs else None
    if perf:
        pnav = parse_num(perf.get("nav"))
        pdate = norm_date(perf.get("date"))
        # prefer performance snapshot if same day or newer
        if pnav is not None and pdate:
            if (not latest_date) or pdate >= latest_date:
                latest_nav, latest_date = pnav, pdate
        rec["sharpe"] = compact(parse_num(perf.get("sharpe1Year")), 2)
        rec["beta"] = compact(parse_num(perf.get("beta1Year")), 2)
        rec["stdev"] = compact(parse_num(perf.get("stdDev1Year")), 2)
        rec["riskPeriod"] = "1年"
    if latest_nav is not None:
        rec["nav"] = compact(latest_nav, 4)
        rec["navDate"] = latest_date
    if info:
        aum = (info.get("scaleMillion") or "").strip()
        if aum:
            rec["aum"] = aum
        inc = norm_date(info.get("inceptionDate"))
        if inc:
            rec["inception"] = inc
        cur = (info.get("pricingCurrency") or "").strip()
        if cur:
            rec["currency"] = cur
    hist = []
    if divs:
        rec["currency"] = rec.get("currency") or divs[0].get("currency") or ""
        rec["latestDiv"] = divs[0]["div"]
        rec["exDate"] = divs[0]["dividendDate"]
        rec["recordDate"] = divs[0].get("recordDate")
        # unique month from 除息日 (dividendDate), newest first
        seen_ym = set()
        for r in divs:
            ym = r["dividendDate"][:7]
            if ym in seen_ym:
                continue
            seen_ym.add(ym)
            hist.append({"ym": ym, "div": r["div"]})
        rec["hist"] = hist
        last12 = hist[:12]
        s12 = sum((x["div"] or 0) for x in last12)
        rec["div12sum"] = compact(s12, 6)
        rec["div12n"] = len(last12)
        if rec.get("nav") and last12:
            rec["annRate"] = compact(s12 / rec["nav"] * 100, 2)
        # 總存總領 start: first dividend date + NAV that day
        first = divs[-1]
        ns_d, ns_v = nav_on_or_before(navs, first["dividendDate"]) if navs else (None, None)
        if ns_v is None and navs:
            dt = parse_date(first["dividendDate"])
            for d, n in navs:
                pd = parse_date(d)
                if pd and (not dt or pd >= dt):
                    ns_d, ns_v = d, n
                    break
            if ns_v is None:
                ns_d, ns_v = navs[0]
        rec["divStart"] = first["dividendDate"]
        if ns_v is not None:
            rec["divStartNav"] = compact(ns_v, 4)
    if navs and divs:
        rec["perf"] = yearly_perf(navs, divs)
        dd = max_dd(navs)
        if dd:
            rec.update(dd)
    src_nav = rec.get("navDate") or "—"
    src_div = rec.get("exDate") or "—"
    rec["src"] = f"富邦人壽投資型保單網（淨值 {src_nav}；配息至 {src_div} 除息）"
    return rec


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="", help="comma-separated codes (default: p1_codes.txt)")
    args = ap.parse_args()
    only = [c.strip() for c in args.codes.split(",") if c.strip()] or None
    codes = load_codes(only)
    if not codes:
        print("no p1 codes", file=sys.stderr)
        return 1

    prev = load_prev()
    funds = dict(prev)
    ok = fail = 0
    errors = []
    t0 = time.time()
    print(f"Fetching p1 feed for {len(codes)} funds", flush=True)

    for code in codes:
        rec_err = []
        navs, e1 = fetch_navs(code)
        if e1:
            rec_err.append(f"nav:{e1}")
        divs, e2 = fetch_divs(code)
        if e2:
            rec_err.append(f"div:{e2}")
        perf, e3 = fetch_perf(code)
        if e3:
            rec_err.append(f"perf:{e3}")
        info, e4 = fetch_info(code)
        if e4:
            rec_err.append(f"info:{e4}")
        if not navs and not divs:
            fail += 1
            errors.append({"code": code, "error": "; ".join(rec_err) or "empty"})
            print(f"  FAIL {code} {rec_err}", flush=True)
            continue
        rec = build_fund(code, navs or [], divs or [], perf, info)
        if rec_err:
            rec["warnings"] = rec_err
        funds[code] = rec
        ok += 1
        print(
            f"  OK {code} nav={rec.get('nav')} {rec.get('navDate')} "
            f"div={rec.get('latestDiv')} {rec.get('exDate')} "
            f"ann={rec.get('annRate')} hist={len(rec.get('hist') or [])}",
            flush=True,
        )
        time.sleep(0.15)

    # Full run: drop codes no longer in p1_codes.txt.
    # Partial --codes run: keep previous entries for codes not fetched this time.
    if only:
        known = load_codes(None)
        funds = {c: funds[c] for c in (known if known else funds) if c in funds}
    else:
        funds = {c: funds[c] for c in codes if c in funds}

    now = now_tpe().strftime("%Y-%m-%dT%H:%M:%S+08:00")
    payload = {
        "generatedAt": now,
        "n": len(funds),
        "ok": ok,
        "fail": fail,
        "source": "https://invest.fubonlife.com.tw/api",
        "funds": funds,
    }
    if errors:
        payload["errors"] = errors[:20]
    write_json(OUT, payload)
    elapsed = round(time.time() - t0, 1)
    print(json.dumps({
        "generatedAt": now,
        "n": len(funds),
        "ok": ok,
        "fail": fail,
        "elapsedSec": elapsed,
        "path": str(OUT.relative_to(ROOT)),
        "bytes": OUT.stat().st_size,
    }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
