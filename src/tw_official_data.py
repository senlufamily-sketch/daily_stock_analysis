"""Free Taiwan official closing-data supplement (no API key required).

Data: TWSE and TPEx government open data. All units and dates are explicit.
The module supplies factual context; it does not override DSA's scores or guess
missing values. It is intended for current end-of-day reports, not backtests.
"""
from datetime import date, timedelta
from functools import lru_cache
import json
import logging
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)
TWSE = "https://openapi.twse.com.tw/v1"
TPEX = "https://www.tpex.org.tw/openapi/v1"
RWD = "https://www.twse.com.tw/rwd/zh"
_last_twse_rwd = 0.0


def day(value):
    """ROC YYYYMMDD or Gregorian YYYYMMDD / YYYY-MM-DD."""
    s = re.sub(r"[^0-9]", "", str(value or ""))
    try:
        if len(s) == 7:
            return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:]))
        if len(s) == 8:
            return date(int(s[:4]), int(s[4:6]), int(s[6:]))
    except ValueError:
        pass
    return None


def number(value):
    try:
        s = str(value).strip().replace(",", "").replace("%", "")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", s):
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def fmt(value, decimals=2):
    n = number(value)
    return "未提供" if n is None else f"{n:,.{decimals}f}"


@lru_cache(maxsize=48)
def fetch(url):
    """Cache market-wide responses for one process; fail open on HTTP errors."""
    global _last_twse_rwd
    try:
        if url.startswith(RWD + "/"):
            elapsed = time.monotonic() - _last_twse_rwd
            if elapsed < 1.8:
                time.sleep(1.8 - elapsed)
            _last_twse_rwd = time.monotonic()
        req = Request(url, headers={"User-Agent": "TaiwanStockResearch/1.0", "Accept": "application/json"})
        with urlopen(req, timeout=9) as r:
            return json.load(r)
    except Exception as exc:
        logger.warning("Taiwan official data unavailable (%s): %s", url, type(exc).__name__)
        return None


def api(path, target, **kwargs):
    return fetch(RWD + path + "?" + urlencode({"date": target.strftime("%Y%m%d"), "response": "json", **kwargs}))


def row(data, code, key):
    return next((r for r in data if isinstance(r, dict) and str(r.get(key, "")).strip() == code), {}) if isinstance(data, list) else {}


def dated_row(data, code, target, required):
    if not isinstance(data, dict) or data.get("stat") != "OK" or day(data.get("date")) != target:
        return {}
    for table in data.get("tables", [data]):
        fields = table.get("fields", [])
        if required not in fields:
            continue
        for values in table.get("data", []):
            if values and str(values[0]).strip() == code and len(values) == len(fields):
                return dict(zip(fields, values))
    return {}


def exact(row_, target, key="Date"):
    return row_ if row_ and day(row_.get(key)) == target else {}


def not_future(row_, target, key):
    d = day(row_.get(key)) if row_ else None
    return row_ if d and d <= target else {}


def snapshot(code, target_date):
    """Return verified date-stamped fields for one .TW or .TWO symbol."""
    m = re.fullmatch(r"(\d{4,6})\.(TW|TWO)", str(code).upper().strip())
    target = day(target_date)
    if not m or not target:
        return {}
    ticker, suffix = m.groups()
    result = {"symbol": str(code).upper(), "date": target.isoformat()}
    if suffix == "TW":
        q = dated_row(api("/afterTrading/MI_INDEX", target, type="ALLBUT0999"), ticker, target, "收盤價")
        basic = not_future(row(fetch(TWSE + "/opendata/t187ap03_L"), ticker, "公司代號"), target, "出表日期")
        shares = number(basic.get("已發行普通股數或TDR原股發行股數"))
        close, volume, amount = [number(q.get(k)) for k in ("收盤價", "成交股數", "成交金額")]
        diff = number(q.get("漲跌價差"))
        sign = re.sub(r"<[^>]+>", "", str(q.get("漲跌(+/-)", ""))).strip()
        change = -abs(diff) if diff is not None and sign == "-" else diff if sign in ("+", "-") or diff == 0 else None
        pe = number(q.get("本益比"))
        name = q.get("證券名稱")
        inst = dated_row(api("/fund/T86", target, selectType="ALLBUT0999"), ticker, target, "三大法人買賣超股數")
        ins_values = [inst.get(k) for k in ("外陸資買賣超股數(不含外資自營商)", "投信買賣超股數", "自營商買賣超股數", "三大法人買賣超股數")]
        rev = not_future(row(fetch(TWSE + "/opendata/t187ap05_L"), ticker, "公司代號"), target, "出表日期")
        eps = not_future(row(fetch(TWSE + "/opendata/t187ap06_L_ci"), ticker, "公司代號"), target, "出表日期")
        year, quarter = eps.get("年度"), eps.get("季別")
        margin = None
        # The TWSE margin OpenAPI rows have no trading date. Use the dated API only.
        for offset in range(4):
            d = target - timedelta(days=offset)
            if d.weekday() > 4:
                continue
            payload = api("/marginTrading/MI_MARGN", d, selectType="ALL")
            if not isinstance(payload, dict) or payload.get("stat") != "OK" or day(payload.get("date")) != d:
                continue
            for table in payload.get("tables", []):
                fields = table.get("fields", [])
                if fields[:2] != ["代號", "名稱"] or fields.count("今日餘額") != 2:
                    continue
                for vals in table.get("data", []):
                    if len(vals) == len(fields) and str(vals[0]).strip() == ticker:
                        indexes = [i for i, f in enumerate(fields) if f == "今日餘額"]
                        margin = {"date": d.isoformat(), "long_lots": number(vals[indexes[0]]), "short_lots": number(vals[indexes[1]])}
                        break
                if margin:
                    break
            if margin:
                break
        source = "TWSE（證交所）"
    else:
        q = exact(row(fetch(TPEX + "/tpex_mainboard_daily_close_quotes"), ticker, "SecuritiesCompanyCode"), target)
        pe_row = exact(row(fetch(TPEX + "/tpex_mainboard_peratio_analysis"), ticker, "SecuritiesCompanyCode"), target)
        close, volume, amount, change = [number(q.get(k)) for k in ("Close", "TradingShares", "TransactionAmount", "Change")]
        shares = number(q.get("Capitals"))
        pe = number(pe_row.get("PriceEarningRatio"))
        name = q.get("CompanyName")
        inst = exact(row(fetch(TPEX + "/tpex_3insti_daily_trading"), ticker, "SecuritiesCompanyCode"), target)
        ins_values = [inst.get(k) for k in ("Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference", "SecuritiesInvestmentTrustCompanies-Difference", "Dealers-Difference", "TotalDifference")]
        rev = not_future(row(fetch(TPEX + "/mopsfin_t187ap05_O"), ticker, "公司代號"), target, "出表日期")
        eps = not_future(row(fetch(TPEX + "/mopsfin_t187ap06_O_ci"), ticker, "SecuritiesCompanyCode"), target, "Date")
        year, quarter = eps.get("Year"), eps.get("Season")
        r = not_future(row(fetch(TPEX + "/tpex_mainboard_margin_balance"), ticker, "SecuritiesCompanyCode"), target, "Date")
        margin = {"date": day(r["Date"]).isoformat(), "long_lots": number(r.get("MarginPurchaseBalance")), "short_lots": number(r.get("ShortSaleBalance"))} if r else None
        source = "TPEx（櫃買中心）"
    result.update(source=source, name=name, close=close, volume_shares=volume, amount_twd=amount,
                  change=change, pe=pe, issued_shares=shares,
                  turnover_pct=round(volume / shares * 100, 4) if volume is not None and shares is not None and shares > 0 else None,
                  change_pct=round(change / (close - change) * 100, 4) if close is not None and change is not None and close - change > 0 else None,
                  institution_shares=[number(v) for v in ins_values], margin=margin,
                  revenue_month=rev.get("資料年月"), revenue_thousand_twd=number(rev.get("營業收入-當月營收")),
                  revenue_yoy_pct=number(rev.get("營業收入-去年同月增減(%)")),
                  eps_year=year, eps_quarter=quarter, eps_cumulative=number(eps.get("基本每股盈餘（元）")))
    return result


def build_official_context(code, target_date):
    s = snapshot(code, target_date)
    if not s:
        return ""
    m = s.get("margin")
    inst = s["institution_shares"]
    # Numeric values only; external free-text company remarks are not injected.
    lines = [f"台灣官方資料補充（{s['source']}；目標交易日 {s['date']}；{s['symbol']}）",
             f"正式收盤：{fmt(s['close'])} 元；漲跌幅：{fmt(s['change_pct'])}%；成交量：{fmt(s['volume_shares'], 0)} 股；成交金額：{fmt(s['amount_twd'], 0)} 元",
             f"發行普通股股數：{fmt(s['issued_shares'], 0)}；換手率（成交股數÷發行股數）：{fmt(s['turnover_pct'])}%；官方本益比：{fmt(s['pe'])} 倍",
             f"三大法人買賣超（股）：外資 {fmt(inst[0],0)}、投信 {fmt(inst[1],0)}、自營商 {fmt(inst[2],0)}、合計 {fmt(inst[3],0)}",
             f"月營收（民國年月 {s['revenue_month'] or '未提供'}）：{fmt(s['revenue_thousand_twd'],0)} 千元，年增率 {fmt(s['revenue_yoy_pct'])}%",
             f"累計EPS（民國 {s['eps_year'] or '未提供'} 年第 {s['eps_quarter'] or '未提供'} 季）：{fmt(s['eps_cumulative'])} 元"]
    if m:
        lines.append(f"融資融券（資料日 {m['date']}，非即時；張）：融資餘額 {fmt(m['long_lots'],0)}、融券餘額 {fmt(m['short_lots'],0)}")
    else:
        lines.append("融資融券：官方資料未提供或無法核對日期")
    lines.append("請優先採用同交易日官方收盤、成交量、估值及換手率；『未提供』不是零。EPS 為季度累計實際值，非當季或預估。三大法人及融資融券不等同於籌碼成本分布。")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Validate free TWSE / TPEx data")
    parser.add_argument("date", help="交易日期 YYYY-MM-DD")
    parser.add_argument("symbols", nargs="+", help="Yahoo 後綴股票代碼")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(build_official_context(symbol, args.date), "\n")
