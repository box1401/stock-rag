import os
import csv
import time
import json
import math
import requests
import threading
from ddgs import DDGS
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

# ================= 設定區塊 =================
OLLAMA_URL   = "http://localhost:11434/api/chat"
OLLAMA_MODEL = "qwen2.5:14b"   # 可改 "qwen2.5:32b" 提升品質（速度較慢）
STOCK_LIST = ["2330 台積電", "2454 聯發科", "2317 鴻海", "0050 元大台灣50", "3711 日月光投控", "2345 智邦", "2357 華碩", "3231 緯創", "6770 力積電", "2408 南亞科", "2303 聯電", "3483 辛耘", "2308 台達電", "3416 融程電", "2356 英業達", "1802 台玻", "2485 兆赫", "2367 耀華", "6285 啟碁", "3491 昇達科", "2313 華通"]
NEWS_WORKERS  = 3
JINA_WORKERS  = 4
# ============================================

BLOCKED_DOMAINS = ('yahoo.com', 'yahoo.co', 'finance.yahoo')
TWSE_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
print_lock = threading.Lock()
twse_lock = threading.Lock()   # TWSE 呼叫節流鎖


def safe_print(*args, **kwargs):
    with print_lock:
        print(*args, **kwargs)


def twse_get(url, timeout=10):
    """所有 TWSE 呼叫統一經過此函式做節流（避免被封 IP）"""
    with twse_lock:
        resp = requests.get(url, headers=TWSE_HEADERS, timeout=timeout)
        time.sleep(0.4)
    return resp


# ================= 日期工具 =================

def _prev_trading_date(date_str: str) -> str:
    d = datetime.strptime(date_str, "%Y%m%d") - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def _last_n_trading_dates(date_str: str, n: int) -> list:
    """回傳最近 n 個交易日（不含當日），由近到遠"""
    dates = []
    d = datetime.strptime(date_str, "%Y%m%d")
    while len(dates) < n:
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        dates.append(d.strftime("%Y%m%d"))
    return dates


# ================= TWSE API 抓取 =================

def _fetch_t86(date_str: str) -> dict:
    url = (f"https://www.twse.com.tw/rwd/zh/fund/T86"
           f"?date={date_str}&selectType=ALLBUT0999&response=json")
    data = twse_get(url).json()
    if data.get("stat") == "OK" and data.get("data"):
        return data
    return {}


def _fetch_margn(date_str: str) -> dict:
    url = (f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
           f"?date={date_str}&selectType=ALL&response=json")
    data = twse_get(url).json()
    tables = data.get("tables", [])
    if len(tables) >= 2 and tables[1].get("data"):
        return data
    return {}


def _fetch_mi_index(date_str: str) -> dict:
    url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
           f"?date={date_str}&type=ALLBUT0999&response=json")
    data = twse_get(url, timeout=15).json()
    if data.get("stat") == "OK":
        return data
    return {}


def _fetch_bwibbu(date_str: str) -> dict:
    """全市場 PBR / 殖利率 / 本益比"""
    url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d"
           f"?date={date_str}&selectType=ALL&response=json")
    data = twse_get(url).json()
    if data.get("stat") == "OK" and data.get("data"):
        return data
    return {}


def _fetch_stock_day(stock_code: str, date_str: str) -> list:
    """取得單股單月日 K（TWSE 上市股）"""
    url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
           f"?date={date_str}&stockNo={stock_code}&response=json")
    try:
        data = twse_get(url, timeout=15).json()
        if data.get("stat") != "OK":
            return []
        rows = []
        for row in data.get("data", []):
            try:
                parts = row[0].split("/")
                y = int(parts[0]) + 1911
                date = f"{y}/{parts[1]}/{parts[2]}"
                rows.append({
                    'date': date,
                    'volume': int(row[1].replace(",", "")),
                    'open': float(row[3].replace(",", "")),
                    'high': float(row[4].replace(",", "")),
                    'low': float(row[5].replace(",", "")),
                    'close': float(row[6].replace(",", "")),
                    'change': float(row[7].replace(",", "")),
                })
            except (ValueError, IndexError):
                continue
        return rows
    except Exception:
        return []


def _fetch_stock_day_finmind(stock_code: str) -> list:
    """用 FinMind 取得近 3 個月日 K（上櫃股 fallback）"""
    now = datetime.now()
    start = (now - timedelta(days=90)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params={
            "dataset": "TaiwanStockPrice",
            "data_id": stock_code,
            "start_date": start,
            "end_date": end,
        }, timeout=10)
        data = resp.json()
        if data.get("status") != 200:
            return []
        rows = []
        for r in data.get("data", []):
            rows.append({
                'date': r['date'],
                'volume': r['Trading_Volume'],
                'open': r['open'],
                'high': r['max'],
                'low': r['min'],
                'close': r['close'],
                'change': r['spread'],
            })
        return rows
    except Exception:
        return []


def _fetch_revenue(stock_code: str) -> list:
    """FinMind 近 14 個月營收"""
    now = datetime.now()
    start = (now - timedelta(days=420)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params={
            "dataset": "TaiwanStockMonthRevenue",
            "data_id": stock_code,
            "start_date": start,
            "end_date": end,
        }, timeout=10)
        data = resp.json()
        if data.get("status") == 200:
            return data.get("data", [])
    except Exception:
        pass
    return []


def _fetch_financial_statements(stock_code: str) -> list:
    """FinMind 近 8 季損益表（含 EPS、毛利率、營益率）"""
    now = datetime.now()
    start = (now - timedelta(days=750)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params={
            "dataset": "TaiwanStockFinancialStatements",
            "data_id": stock_code,
            "start_date": start,
            "end_date": end,
        }, timeout=15)
        data = resp.json()
        if data.get("status") == 200:
            return data.get("data", [])
    except Exception:
        pass
    return []


def _fetch_pe_history(stock_code: str) -> list:
    """FinMind 近 1 年 PE/PBR 日資料（建立估值區間）"""
    now = datetime.now()
    start = (now - timedelta(days=365)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params={
            "dataset": "TaiwanStockPER",
            "data_id": stock_code,
            "start_date": start,
            "end_date": end,
        }, timeout=15)
        data = resp.json()
        if data.get("status") == 200:
            return data.get("data", [])
    except Exception:
        pass
    return []


def _fetch_dividend_history(stock_code: str) -> list:
    """FinMind 股利歷史（近 5 年）"""
    now = datetime.now()
    start = (now - timedelta(days=1825)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params={
            "dataset": "TaiwanStockDividendResult",
            "data_id": stock_code,
            "start_date": start,
            "end_date": end,
        }, timeout=15)
        data = resp.json()
        if data.get("status") == 200:
            return data.get("data", [])
    except Exception:
        pass
    return []


# ================= 技術指標計算 =================

def calc_technicals(history: list) -> dict:
    """從日K歷史計算技術指標"""
    if len(history) < 5:
        return {}

    closes = [d['close'] for d in history]
    volumes = [d['volume'] for d in history]
    highs = [d['high'] for d in history]
    lows = [d['low'] for d in history]

    result = {}

    # 均線
    for n in [5, 10, 20, 60]:
        if len(closes) >= n:
            result[f'MA{n}'] = round(sum(closes[-n:]) / n, 2)

    # 均線多空排列
    if all(k in result for k in ['MA5', 'MA10', 'MA20']):
        if result['MA5'] > result['MA10'] > result['MA20']:
            result['ma_trend'] = "多頭排列（MA5 > MA10 > MA20）"
        elif result['MA5'] < result['MA10'] < result['MA20']:
            result['ma_trend'] = "空頭排列（MA5 < MA10 < MA20）"
        else:
            result['ma_trend'] = "糾結整理"

    # 乖離率（收盤 vs MA20）
    if 'MA20' in result:
        bias = ((closes[-1] - result['MA20']) / result['MA20']) * 100
        result['bias_20'] = round(bias, 2)

    # RSI(14)
    if len(closes) >= 15:
        gains, losses = [], []
        for i in range(-14, 0):
            diff = closes[i] - closes[i - 1]
            gains.append(max(diff, 0))
            losses.append(max(-diff, 0))
        avg_gain = sum(gains) / 14
        avg_loss = sum(losses) / 14
        if avg_loss == 0:
            result['RSI14'] = 100.0
        else:
            rs = avg_gain / avg_loss
            result['RSI14'] = round(100 - (100 / (1 + rs)), 2)

    # 量比（當日量 / 5日均量）
    if len(volumes) >= 6:
        avg_vol_5 = sum(volumes[-6:-1]) / 5
        if avg_vol_5 > 0:
            result['volume_ratio'] = round(volumes[-1] / avg_vol_5, 2)
            result['avg_vol_5'] = int(avg_vol_5)

    # 近 20 日最高 / 最低
    if len(history) >= 20:
        recent_20 = history[-20:]
        result['high_20d'] = max(d['high'] for d in recent_20)
        result['low_20d'] = min(d['low'] for d in recent_20)

    # 近 5 日漲跌幅
    if len(closes) >= 6:
        pct_5d = ((closes[-1] - closes[-6]) / closes[-6]) * 100
        result['pct_5d'] = round(pct_5d, 2)

    return result


# ================= 資料快取建立 =================

def build_market_cache(date_str: str) -> dict:
    cache = {
        't86': {}, 'margn': {}, 'price': {}, 'revenue': {},
        'history': {}, 'valuation': {}, 't86_5d': {}, 'market': {},
        't86_date': '', 'margn_date': '', 'price_date': '',
        'financials': {}, 'pe_history': {}, 'dividends': {},
    }

    # ── 1. 三大法人 (T86 當日) ──
    safe_print("  [1/7] 三大法人（當日）...")
    try:
        t86_data = _fetch_t86(date_str)
        t86_date = date_str
        if not t86_data:
            t86_date = _prev_trading_date(date_str)
            t86_data = _fetch_t86(t86_date)
        cache['t86_date'] = t86_date
        if t86_data:
            for row in t86_data.get("data", []):
                cache['t86'][str(row[0]).strip()] = row
        safe_print(f"    OK: {len(cache['t86'])} 筆")
    except Exception as e:
        safe_print(f"    FAIL: {e}")

    # ── 2. 三大法人（近 5 日累計） ──
    safe_print("  [2/7] 三大法人（5日累計）...")
    try:
        base = cache['t86_date'] or _prev_trading_date(date_str)
        past_dates = _last_n_trading_dates(base, 4)  # 加上 base 共 5 天
        all_dates = [base] + past_dates
        t86_multi = {}  # {code: {foreign: [], trust: [], dealer: [], total: []}}

        for d in past_dates:  # base 已抓過，只需抓其餘 4 天
            data = _fetch_t86(d)
            if data:
                for row in data.get("data", []):
                    code = str(row[0]).strip()
                    if code not in t86_multi:
                        t86_multi[code] = {'foreign': [], 'trust': [], 'dealer': [], 'total': []}
                    try:
                        t86_multi[code]['foreign'].append(int(str(row[4]).replace(",", "")))
                        t86_multi[code]['trust'].append(int(str(row[10]).replace(",", "")))
                        t86_multi[code]['dealer'].append(int(str(row[11]).replace(",", "")))
                        t86_multi[code]['total'].append(int(str(row[18]).replace(",", "")))
                    except (ValueError, IndexError):
                        pass

        # 加入當日的 T86 資料
        for code, row in cache['t86'].items():
            if code not in t86_multi:
                t86_multi[code] = {'foreign': [], 'trust': [], 'dealer': [], 'total': []}
            try:
                t86_multi[code]['foreign'].append(int(str(row[4]).replace(",", "")))
                t86_multi[code]['trust'].append(int(str(row[10]).replace(",", "")))
                t86_multi[code]['dealer'].append(int(str(row[11]).replace(",", "")))
                t86_multi[code]['total'].append(int(str(row[18]).replace(",", "")))
            except (ValueError, IndexError):
                pass

        for code, data in t86_multi.items():
            cache['t86_5d'][code] = {
                'foreign_5d': sum(data['foreign']),
                'trust_5d': sum(data['trust']),
                'dealer_5d': sum(data['dealer']),
                'total_5d': sum(data['total']),
                'days': len(data['total']),
            }
        safe_print(f"    OK: {len(cache['t86_5d'])} 筆，{len(all_dates)} 天")
    except Exception as e:
        safe_print(f"    FAIL: {e}")

    # ── 3. 融資融券 ──
    safe_print("  [3/7] 融資融券...")
    try:
        margn_data = _fetch_margn(date_str)
        margn_date = date_str
        if not margn_data:
            margn_date = _prev_trading_date(date_str)
            margn_data = _fetch_margn(margn_date)
        cache['margn_date'] = margn_date
        if margn_data:
            tables = margn_data.get("tables", [])
            if len(tables) >= 2:
                for row in tables[1].get("data", []):
                    cache['margn'][str(row[0]).strip()] = row
        safe_print(f"    OK: {len(cache['margn'])} 筆")
    except Exception as e:
        safe_print(f"    FAIL: {e}")

    # ── 4. 股價行情 + 大盤資訊 (MI_INDEX) ──
    safe_print("  [4/7] 股價行情 + 大盤...")
    try:
        mi_data = _fetch_mi_index(date_str)
        price_date = date_str
        if not mi_data:
            price_date = _prev_trading_date(date_str)
            mi_data = _fetch_mi_index(price_date)
        cache['price_date'] = price_date

        if mi_data:
            for table in mi_data.get("tables", []):
                fields = table.get("fields", [])
                rows = table.get("data", [])
                # Table 8: 個股行情（16 欄位）
                if len(fields) >= 16:
                    for row in rows:
                        cache['price'][str(row[0]).strip()] = row
                # Table 7: 漲跌家數（3 欄位，5 rows）
                if len(fields) == 3 and len(rows) == 5:
                    try:
                        cache['market'] = {
                            'up': rows[0][1] if rows else '',
                            'up_limit': rows[0][0].split("(")[1].rstrip(")") if "(" in str(rows[0][0]) else '',
                            'down': rows[1][1] if len(rows) > 1 else '',
                            'down_limit': rows[1][0].split("(")[1].rstrip(")") if len(rows) > 1 and "(" in str(rows[1][0]) else '',
                            'unchanged': rows[2][1] if len(rows) > 2 else '',
                        }
                    except Exception:
                        pass
        safe_print(f"    OK: {len(cache['price'])} 筆")
    except Exception as e:
        safe_print(f"    FAIL: {e}")

    # ── 5. 估值指標 (BWIBBU_d) ──
    safe_print("  [5/7] 估值指標（PBR/殖利率）...")
    try:
        bw_data = _fetch_bwibbu(date_str)
        if not bw_data:
            bw_data = _fetch_bwibbu(_prev_trading_date(date_str))
        if bw_data:
            for row in bw_data.get("data", []):
                code = str(row[0]).strip()
                cache['valuation'][code] = {
                    'yield_pct': row[3],      # 殖利率(%)
                    'pe': row[5],             # 本益比
                    'pbr': row[6],            # 股價淨值比
                    'report_period': row[7],  # 財報年/季
                }
        safe_print(f"    OK: {len(cache['valuation'])} 筆")
    except Exception as e:
        safe_print(f"    FAIL: {e}")

    # ── 6. 歷史日 K（STOCK_DAY，3 個月） ──
    safe_print(f"  [6/7] 歷史日K（{len(STOCK_LIST)} 股 x 3 月）...")
    stock_codes = [s.split()[0] for s in STOCK_LIST]
    now = datetime.strptime(date_str, "%Y%m%d")
    # 產生 3 個月的月初日期
    months = []
    for i in range(3):
        d = now.replace(day=1) - timedelta(days=i * 28)
        months.append(d.replace(day=1).strftime("%Y%m%d"))

    def _fetch_history(code):
        all_rows = []
        for m in months:
            rows = _fetch_stock_day(code, m)
            all_rows.extend(rows)
        # TWSE 抓不到 → FinMind fallback（上櫃股）
        if not all_rows:
            all_rows = _fetch_stock_day_finmind(code)
        # 去重 + 排序
        seen = set()
        unique = []
        for r in all_rows:
            if r['date'] not in seen:
                seen.add(r['date'])
                unique.append(r)
        unique.sort(key=lambda x: x['date'])
        return code, unique

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(_fetch_history, c) for c in stock_codes]
        for future in as_completed(futures):
            code, rows = future.result()
            if rows:
                cache['history'][code] = rows

    safe_print(f"    OK: {len(cache['history'])} 筆")

    # ── 7. 月營收 (FinMind) ──
    safe_print(f"  [7/7] 月營收（{len(STOCK_LIST)} 股）...")

    def _fetch_rev(code):
        return code, _fetch_revenue(code)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_fetch_rev, c) for c in stock_codes]
        for future in as_completed(futures):
            code, rows = future.result()
            if rows:
                cache['revenue'][code] = rows

    safe_print(f"    OK: {len(cache['revenue'])} 筆")

    # ── 8. 季度財報 (FinMind) ──
    safe_print(f"  [+1] 季度財報（{len(STOCK_LIST)} 股）...")

    def _fetch_fin(code):
        return code, _fetch_financial_statements(code)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_fetch_fin, c) for c in stock_codes]
        for future in as_completed(futures):
            code, rows = future.result()
            if rows:
                cache['financials'][code] = rows

    safe_print(f"    OK: {len(cache['financials'])} 筆")

    # ── 9. PE 歷史區間 (FinMind) ──
    safe_print(f"  [+2] PE 歷史區間（{len(STOCK_LIST)} 股）...")

    def _fetch_pe(code):
        return code, _fetch_pe_history(code)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_fetch_pe, c) for c in stock_codes]
        for future in as_completed(futures):
            code, rows = future.result()
            if rows:
                cache['pe_history'][code] = rows

    safe_print(f"    OK: {len(cache['pe_history'])} 筆")

    # ── 10. 股利歷史 (FinMind) ──
    safe_print(f"  [+3] 股利歷史（{len(STOCK_LIST)} 股）...")

    def _fetch_div(code):
        return code, _fetch_dividend_history(code)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_fetch_div, c) for c in stock_codes]
        for future in as_completed(futures):
            code, rows = future.result()
            if rows:
                cache['dividends'][code] = rows

    safe_print(f"    OK: {len(cache['dividends'])} 筆")

    return cache


# ================= 資料格式化 =================

def format_market_summary(cache: dict) -> str:
    """大盤概況"""
    mkt = cache.get('market', {})
    if not mkt:
        return "【大盤概況】\n  無資料"
    lines = [
        "【大盤概況】",
        f"  上漲家數: {mkt.get('up', '?')}（漲停: {mkt.get('up_limit', '?')}）",
        f"  下跌家數: {mkt.get('down', '?')}（跌停: {mkt.get('down_limit', '?')}）",
        f"  持平家數: {mkt.get('unchanged', '?')}",
    ]
    return "\n".join(lines)


def format_price_data(stock_code: str, cache: dict) -> str:
    price_date = cache['price_date']
    row = cache['price'].get(stock_code)
    if not row:
        return f"【股價行情 — {stock_code}】\n  無資料"

    date_label = f"{price_date[:4]}/{price_date[4:6]}/{price_date[6:]}"
    direction_html = str(row[9])
    sign = "+" if "red" in direction_html else ("-" if "green" in direction_html else "")

    lines = [
        f"【股價行情 — {stock_code}】（{date_label}）",
        f"  開盤價  : {row[5]:>10}",
        f"  最高價  : {row[6]:>10}",
        f"  最低價  : {row[7]:>10}",
        f"  收盤價  : {row[8]:>10}",
        f"  漲跌    : {sign}{row[10]:>9}",
        f"  成交量  : {row[2]:>10} 股",
    ]

    try:
        close = float(str(row[8]).replace(",", ""))
        change = float(str(row[10]).replace(",", ""))
        pct = (change / (close - change)) * 100 if close != change else 0
        prefix = "+" if sign == "+" else ("-" if sign == "-" else "")
        lines.append(f"  漲跌幅  : {prefix}{abs(pct):.2f}%")
    except Exception:
        pass

    return "\n".join(lines)


def format_valuation(stock_code: str, cache: dict) -> str:
    val = cache['valuation'].get(stock_code)
    if not val:
        return f"【估值指標 — {stock_code}】\n  無資料"
    lines = [
        f"【估值指標 — {stock_code}】",
        f"  本益比 (PE)     : {val['pe']:>8}",
        f"  股價淨值比 (PBR): {val['pbr']:>8}",
        f"  殖利率          : {val['yield_pct']:>7}%",
        f"  財報基準        : {val['report_period']}",
    ]
    return "\n".join(lines)


def format_technicals(stock_code: str, cache: dict) -> str:
    history = cache['history'].get(stock_code, [])
    if not history:
        return f"【技術面 — {stock_code}】\n  無歷史資料"

    tech = calc_technicals(history)
    if not tech:
        return f"【技術面 — {stock_code}】\n  資料不足，無法計算"

    close = history[-1]['close']
    lines = [f"【技術面 — {stock_code}】（近 {len(history)} 個交易日）"]

    # 均線
    for n in [5, 10, 20, 60]:
        key = f'MA{n}'
        if key in tech:
            diff_pct = ((close - tech[key]) / tech[key]) * 100
            pos = "在上" if close > tech[key] else "在下"
            lines.append(f"  {key:>4}  : {tech[key]:>10.2f}（股價{pos} {diff_pct:+.2f}%）")

    if 'ma_trend' in tech:
        lines.append(f"  排列    : {tech['ma_trend']}")

    if 'bias_20' in tech:
        lines.append(f"  乖離率(20MA): {tech['bias_20']:+.2f}%")

    if 'RSI14' in tech:
        rsi = tech['RSI14']
        level = "超買區" if rsi > 70 else ("超賣區" if rsi < 30 else "中性區")
        lines.append(f"  RSI(14) : {rsi:.2f}（{level}）")

    if 'volume_ratio' in tech:
        vr = tech['volume_ratio']
        vol_desc = "放量" if vr > 1.5 else ("縮量" if vr < 0.7 else "量平")
        lines.append(f"  量比    : {vr:.2f}（vs 5日均量，{vol_desc}）")

    if 'pct_5d' in tech:
        lines.append(f"  近5日漲跌: {tech['pct_5d']:+.2f}%")

    if 'high_20d' in tech and 'low_20d' in tech:
        lines.append(f"  20日高點: {tech['high_20d']:.2f}")
        lines.append(f"  20日低點: {tech['low_20d']:.2f}")
        rng = tech['high_20d'] - tech['low_20d']
        if rng > 0:
            pos_in_range = ((close - tech['low_20d']) / rng) * 100
            lines.append(f"  區間位置: {pos_in_range:.0f}%（0%=最低, 100%=最高）")

    return "\n".join(lines)


def format_revenue_data(stock_code: str, cache: dict) -> str:
    rows = cache['revenue'].get(stock_code, [])
    if not rows:
        return f"【月營收 — {stock_code}】\n  無資料"

    latest = rows[-1]
    rev = latest['revenue']
    year = latest['revenue_year']
    month = latest['revenue_month']

    lines = [
        f"【月營收 — {stock_code}】",
        f"  {year}年{month}月營收: {rev:>15,} 元",
    ]

    if len(rows) >= 2:
        prev_rev = rows[-2]['revenue']
        if prev_rev > 0:
            mom = ((rev - prev_rev) / prev_rev) * 100
            lines.append(f"  月增率 (MoM)  : {mom:+.2f}%")
            lines.append(f"  上月營收      : {prev_rev:>15,} 元")

    same_month_ly = [r for r in rows
                     if r['revenue_month'] == month and r['revenue_year'] == year - 1]
    if same_month_ly:
        ly_rev = same_month_ly[0]['revenue']
        if ly_rev > 0:
            yoy = ((rev - ly_rev) / ly_rev) * 100
            lines.append(f"  年增率 (YoY)  : {yoy:+.2f}%")
            lines.append(f"  去年同月營收  : {ly_rev:>15,} 元")

    return "\n".join(lines)


def format_chip_data(stock_code: str, date_str: str, cache: dict) -> str:
    result_lines = []

    # ── T86 當日 ──
    t86_date = cache['t86_date']
    if t86_date:
        label = f"（{t86_date[:4]}/{t86_date[4:6]}/{t86_date[6:]}）"
        row = cache['t86'].get(stock_code)
        if row:
            result_lines.append(f"▍三大法人買賣超（當日）{label}（單位：股）")
            result_lines.append(f"  外資      : {row[4]:>15}")
            result_lines.append(f"  投信      : {row[10]:>15}")
            result_lines.append(f"  自營商    : {row[11]:>15}")
            result_lines.append(f"  三大合計  : {row[18]:>15}")
            try:
                net_int = int(str(row[18]).replace(",", ""))
                direction = "偏多（法人買超）" if net_int > 0 else "偏空（法人賣超）"
                result_lines.append(f"  主力訊號  : {direction}，合計 {abs(net_int):,} 股")
            except Exception:
                pass
        else:
            result_lines.append("  三大法人資料：查無此股票代碼")

    # ── T86 五日累計 ──
    t86_5d = cache['t86_5d'].get(stock_code)
    if t86_5d and t86_5d['days'] > 1:
        result_lines.append(f"\n▍三大法人（近 {t86_5d['days']} 日累計）（單位：股）")
        result_lines.append(f"  外資 5日  : {t86_5d['foreign_5d']:>+15,}")
        result_lines.append(f"  投信 5日  : {t86_5d['trust_5d']:>+15,}")
        result_lines.append(f"  自營 5日  : {t86_5d['dealer_5d']:>+15,}")
        result_lines.append(f"  合計 5日  : {t86_5d['total_5d']:>+15,}")
        total = t86_5d['total_5d']
        trend = "連續買超趨勢" if total > 0 else "連續賣超趨勢"
        result_lines.append(f"  5日趨勢   : {trend}")

    # ── 融資融券 ──
    margn_date = cache['margn_date']
    if margn_date:
        label = f"（{margn_date[:4]}/{margn_date[4:6]}/{margn_date[6:]}）"
        row = cache['margn'].get(stock_code)
        if row:
            result_lines.append(f"\n▍融資融券 {label}（單位：張）")
            result_lines.append(f"  融資買進  : {row[2]:>10}  融資賣出: {row[3]:>10}  融資餘額: {row[5]:>10}")
            result_lines.append(f"  融券賣出  : {row[8]:>10}  融券買進: {row[9]:>10}  融券餘額: {row[11]:>10}")
            result_lines.append(f"  資券互抵  : {row[14]:>10}")
            try:
                m_buy = int(str(row[2]).replace(",", ""))
                m_sell = int(str(row[3]).replace(",", ""))
                if m_buy > m_sell * 1.2:
                    result_lines.append("  散戶情緒  : 融資大幅增加，散戶積極追多")
                elif m_sell > m_buy * 1.2:
                    result_lines.append("  散戶情緒  : 融資大幅減少，散戶集中停損")
                else:
                    result_lines.append("  散戶情緒  : 融資變動平穩")
            except Exception:
                pass

    return f"【籌碼面資料 — {stock_code}】\n" + "\n".join(result_lines)


# ================= 基本面分析（新增） =================

def _pivot_financials(raw: list) -> list:
    """將 FinMind 的 type/value 格式轉為按季度整理的 dict 列表"""
    quarters = {}
    for item in raw:
        d = item.get('date', '')
        t = item.get('type', '')
        v = item.get('value', 0)
        if d not in quarters:
            quarters[d] = {}
        quarters[d][t] = v
    result = []
    for d in sorted(quarters.keys()):
        q = quarters[d]
        q['date'] = d
        result.append(q)
    return result


def format_quarterly_financials(stock_code: str, cache: dict) -> str:
    """格式化季度財報：EPS、毛利率、營益率趨勢"""
    raw = cache.get('financials', {}).get(stock_code, [])
    if not raw:
        return f"【季度財報 — {stock_code}】\n  無資料"

    quarters = _pivot_financials(raw)
    if not quarters:
        return f"【季度財報 — {stock_code}】\n  無資料"

    recent = quarters[-8:]
    lines = [f"【季度財報 — {stock_code}】（近 {len(recent)} 季）"]
    lines.append(f"  {'季度':>10}  {'EPS':>8}  {'毛利率':>8}  {'營益率':>8}  {'營收(億)':>10}")

    for q in recent:
        date = q.get('date', '')
        eps = q.get('EPS', q.get('BasicEarningsPerShare', ''))
        revenue = q.get('Revenue', q.get('TotalOperatingRevenue', 0))
        gross = q.get('GrossProfit', q.get('GrossProfitFromOperations', 0))
        op_income = q.get('OperatingIncome', q.get('NetOperatingIncomeLoss', 0))

        try:
            revenue_f = float(revenue) if revenue else 0
            gross_f = float(gross) if gross else 0
            op_f = float(op_income) if op_income else 0
            gm = (gross_f / revenue_f * 100) if revenue_f else 0
            om = (op_f / revenue_f * 100) if revenue_f else 0
            rev_b = revenue_f / 1e8
            eps_str = f"{float(eps):.2f}" if eps not in ('', None, 0) else '-'
            lines.append(f"  {date:>10}  {eps_str:>8}  {gm:>7.1f}%  {om:>7.1f}%  {rev_b:>10.1f}")
        except (ValueError, TypeError):
            lines.append(f"  {date:>10}  {'—':>8}  {'—':>8}  {'—':>8}  {'—':>10}")

    eps_values = []
    for q in recent:
        try:
            e = float(q.get('EPS', q.get('BasicEarningsPerShare', '')))
            eps_values.append(e)
        except (ValueError, TypeError):
            pass

    if len(eps_values) >= 4:
        recent_4 = sum(eps_values[-4:])
        if len(eps_values) >= 8:
            prev_4 = sum(eps_values[-8:-4])
            if prev_4 > 0:
                growth = ((recent_4 - prev_4) / abs(prev_4)) * 100
                lines.append(f"\n  近 4 季 EPS 合計: {recent_4:.2f}（YoY {growth:+.1f}%）")
            else:
                lines.append(f"\n  近 4 季 EPS 合計: {recent_4:.2f}")
        else:
            lines.append(f"\n  近 4 季 EPS 合計: {recent_4:.2f}")

    return "\n".join(lines)


def format_valuation_context(stock_code: str, cache: dict) -> str:
    """格式化估值分析：當前 PE/PBR vs 歷史區間"""
    pe_data = cache.get('pe_history', {}).get(stock_code, [])
    val = cache.get('valuation', {}).get(stock_code, {})

    if not pe_data and not val:
        return f"【估值分析 — {stock_code}】\n  無資料"

    lines = [f"【估值分析 — {stock_code}】"]

    if val:
        lines.append(f"  當前本益比 (PE) : {val.get('pe', '-')}")
        lines.append(f"  當前股淨比 (PBR): {val.get('pbr', '-')}")
        lines.append(f"  當前殖利率      : {val.get('yield_pct', '-')}%")
        lines.append(f"  財報基準        : {val.get('report_period', '-')}")

    if pe_data:
        pers = []
        pbrs = []
        for d in pe_data:
            try:
                p = float(d.get('PER', 0))
                if p > 0:
                    pers.append(p)
            except (ValueError, TypeError):
                pass
            try:
                b = float(d.get('PBR', 0))
                if b > 0:
                    pbrs.append(b)
            except (ValueError, TypeError):
                pass

        if pers:
            pe_min, pe_max, pe_avg = min(pers), max(pers), sum(pers) / len(pers)
            pe_median = sorted(pers)[len(pers) // 2]
            lines.append(f"\n  ── PE 歷史區間（近 1 年，{len(pers)} 個交易日）──")
            lines.append(f"  最低: {pe_min:.1f}  中位數: {pe_median:.1f}  平均: {pe_avg:.1f}  最高: {pe_max:.1f}")
            try:
                current_pe = float(val.get('pe', 0))
                if current_pe > 0:
                    pct = sum(1 for p in pers if p <= current_pe) / len(pers) * 100
                    lines.append(f"  目前 {current_pe:.1f} 位於歷史 {pct:.0f}% 分位（0%=最便宜, 100%=最貴）")
            except (ValueError, TypeError):
                pass

        if pbrs:
            pbr_min, pbr_max, pbr_avg = min(pbrs), max(pbrs), sum(pbrs) / len(pbrs)
            lines.append(f"\n  ── PBR 歷史區間 ──")
            lines.append(f"  最低: {pbr_min:.2f}  平均: {pbr_avg:.2f}  最高: {pbr_max:.2f}")

    return "\n".join(lines)


def format_dividend_analysis(stock_code: str, cache: dict) -> str:
    """格式化股利分析：配息歷史、配息率、成長趨勢"""
    divs = cache.get('dividends', {}).get(stock_code, [])
    if not divs:
        return f"【股利分析 — {stock_code}】\n  無資料"

    lines = [f"【股利分析 — {stock_code}】"]

    yearly = {}
    for d in divs:
        year = d.get('date', '')[:4]
        amount = float(d.get('stock_and_cache_dividend', 0) or 0)
        div_type = str(d.get('stock_or_cache_dividend', ''))

        if not year or amount <= 0:
            continue
        if year not in yearly:
            yearly[year] = {'cash': 0, 'stock': 0}

        if '股' in div_type:
            yearly[year]['stock'] += amount
        else:
            yearly[year]['cash'] += amount

    if not yearly:
        return f"【股利分析 — {stock_code}】\n  無配息紀錄"

    current_year = str(datetime.now().year)
    sorted_years = sorted(yearly.keys())
    lines.append(f"  {'年度':>6}  {'現金股利':>10}  {'股票股利':>10}  {'合計':>10}")

    cash_divs = []        # (year, amount) for full years only
    for y in sorted_years:
        v = yearly[y]
        total = v['cash'] + v['stock']
        partial = "  *" if y == current_year else ""
        lines.append(f"  {y:>6}  {v['cash']:>10.2f}  {v['stock']:>10.2f}  {total:>10.2f}{partial}")
        if v['cash'] > 0 and y != current_year:
            cash_divs.append(v['cash'])

    if any(y == current_year for y in sorted_years):
        lines.append(f"  (* {current_year} 年尚未結束，為部分配息)")

    if len(cash_divs) >= 2:
        growth = ((cash_divs[-1] - cash_divs[-2]) / cash_divs[-2]) * 100
        lines.append(f"\n  最近完整年度現金股利變化: {growth:+.1f}%")
    if len(cash_divs) >= 3:
        cagr = ((cash_divs[-1] / cash_divs[0]) ** (1 / (len(cash_divs) - 1)) - 1) * 100
        lines.append(f"  {len(cash_divs)} 年 CAGR: {cagr:+.1f}%")

    financials = cache.get('financials', {}).get(stock_code, [])
    if financials and cash_divs:
        quarters = _pivot_financials(financials)
        eps_values = []
        for q in quarters[-4:]:
            try:
                e = float(q.get('EPS', q.get('BasicEarningsPerShare', '')))
                eps_values.append(e)
            except (ValueError, TypeError):
                pass
        if len(eps_values) == 4:
            annual_eps = sum(eps_values)
            if annual_eps > 0:
                last_full = cash_divs[-1]
                payout = (last_full / annual_eps) * 100
                lines.append(f"  配息率（最近完整年度股利 {last_full:.1f} / 近4季EPS {annual_eps:.2f}）: {payout:.1f}%")

    return "\n".join(lines)


def _load_thesis() -> dict:
    """載入投資論點設定"""
    thesis_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stock_thesis.json")
    if os.path.exists(thesis_path):
        try:
            with open(thesis_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def format_thesis(stock_code: str, thesis: dict) -> str:
    """格式化投資論點"""
    t = thesis.get(stock_code, {})
    if not t:
        return ""
    lines = [f"【投資論點 — {stock_code} {t.get('name', '')}】"]
    lines.append(f"  核心論點: {t.get('thesis', '尚未設定')}")
    if t.get('key_metrics'):
        lines.append(f"  關鍵指標: {', '.join(t['key_metrics'])}")
    if t.get('risks'):
        lines.append(f"  主要風險: {', '.join(t['risks'])}")
    return "\n".join(lines)


# ================= 新聞 =================

def _fetch_single_article(url: str):
    jina_url = f"https://r.jina.ai/{url}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    for attempt in range(2):
        try:
            resp = requests.get(jina_url, headers=headers, timeout=15)
            if resp.status_code == 200 and len(resp.text) > 150:
                return url, resp.text
        except Exception:
            pass
        if attempt == 0:
            time.sleep(1)
    return url, None


def get_news_content(company: str, mode: str) -> str:
    if mode == 'daily':
        query = f"{company} 最新消息 OR 供應鏈 OR 外資評等"
    else:
        query = f"{company} 營收 法說會 財報"

    urls = []
    for timelimit in ('w', None):
        try:
            with DDGS() as ddgs:
                kwargs = dict(region='tw-tz', max_results=8)
                if timelimit:
                    kwargs['timelimit'] = timelimit
                results = list(ddgs.news(query, **kwargs))
            for res in results:
                url = res.get('url', res.get('href'))
                if url and not any(d in url for d in BLOCKED_DOMAINS):
                    urls.append(url)
            if urls:
                break
        except Exception:
            pass

    all_content = f"【搜尋模式：{mode}】\n"
    fetched = 0
    sc = company.split()[0]
    sn = company.split()[1] if len(company.split()) > 1 else ""
    rel_kw = [sc, sn, '營收', '財報', '法說', '股價', '漲', '跌', '外資', '投信',
              '毛利', 'EPS', '季報', '產能', '訂單', '出貨', '半導體', '電子', '供應鏈']

    with ThreadPoolExecutor(max_workers=JINA_WORKERS) as pool:
        futures = [pool.submit(_fetch_single_article, u) for u in urls]
        for future in as_completed(futures):
            url, text = future.result()
            if text:
                hits = sum(1 for kw in rel_kw if kw in text[:2000])
                if hits >= 3:
                    trimmed = text[:3000]
                    all_content += f"【來源】: {url}\n【內文】:\n{trimmed}\n{'-'*30}\n"
                    fetched += 1
    safe_print(f"  [NEWS] {company} {fetched}/{len(urls)} 篇")
    return all_content


# ================= AI 報告 =================

def _build_prompt(company: str, content_text: str, mode: str) -> str:
    if mode == 'daily':
        prompt_logic = f"""請全程使用繁體中文回覆。
你是一位專注中長期投資的資深分析師。請綜合以下【投資論點】、【大盤】、【股價】、【季度財報】、【估值分析】、【股利】、【營收】、【籌碼面】和【新聞】資料，為 {company} 撰寫每日投資摘要。

報告結構：
1. 【投資論點檢視】：今日有無事件動搖或強化原有投資論點？若無，簡述「論點未變」即可。
2. 【基本面動態】：
   - 季度 EPS / 毛利率 / 營益率趨勢是改善還是惡化？
   - 最新月營收 MoM / YoY 代表什麼？成長是加速還是放緩？
3. 【估值評估】：
   - 當前 PE 在過去一年歷史區間的什麼位置？相對於獲利成長率是否合理？
   - 殖利率與配息率是否可持續？
4. 【籌碼面摘要】：法人中長期是加碼還是減碼？不要過度解讀單日波動。
5. 【風險/催化劑追蹤】：有無影響中長期投資價值的新聞或事件？
6. 【結論】：對中長期投資人（持有 6 個月以上），目前應持有 / 加碼 / 減碼 / 觀望？一句話理由。

注意：
- 不要基於單日 RSI、量比等短線指標做結論
- 不要給出「逢高出場」「等回檔」等短線操作建議
- 若新聞皆為舊聞或不相關，註明「今日無重大新動態」
- 保持客觀，不要加「祝您投資順利」等套語"""
    else:
        prompt_logic = f"""請全程使用繁體中文回覆。
你是一位專注中長期投資的資深基本面研究員。請綜合以下【投資論點】、【大盤】、【股價】、【季度財報】、【估值分析】、【股利】、【營收】、【籌碼面】和【新聞】資料，針對 {company} 進行本週深度分析。

報告結構：
1. 【投資論點驗證】：
   - 原始投資論點是什麼？本週有無新證據支持或推翻？
   - 關鍵指標是否朝正確方向發展？
2. 【獲利能力分析】：
   - 近 8 季 EPS 趨勢：成長加速 / 穩定 / 減速 / 衰退？
   - 毛利率與營益率趨勢：結構性改善還是一次性因素？
   - 近 4 季 EPS 合計 vs 前 4 季，年度獲利成長率多少？
3. 【估值深度分析】：
   - 當前 PE 在過去一年的歷史區間中位於什麼位置？
   - 以近 4 季 EPS 配上獲利成長率，PEG 是否合理？
   - PBR 相對歷史高低如何？
4. 【股利與股東回報】：
   - 近年配息紀錄與成長趨勢
   - 配息率是否健康？股利是否可持續？
5. 【營收動能】：月營收 MoM / YoY 趨勢，營收成長是否正在轉譯為獲利成長？
6. 【籌碼面趨勢】：法人中長期態度，不要過度解讀單週波動。
7. 【風險與催化劑】：
   - 列出 3 個核心投資亮點
   - 列出 2 個需關注的風險
   - 未來 3 個月有無重要催化劑？
8. 【投資評等】：維持 / 加碼 / 減碼 / 出清，附理由。

注意：
- 以中長期（6 個月～2 年）持有為視角
- 避免依賴短線技術指標
- 保持客觀，正面與負面因素並陳"""
    return f"{prompt_logic}\n\n===== 以下為完整資料 =====\n\n{content_text}"


def generate_report(company: str, content_text: str, mode: str):
    full_prompt = _build_prompt(company, content_text, mode)
    try:
        resp = requests.post(OLLAMA_URL, json={
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": full_prompt}],
            "stream": False,
            "options": {"temperature": 0.3},
        }, timeout=300)
        if resp.status_code == 200:
            return resp.json()["message"]["content"]
        else:
            safe_print(f"  Ollama HTTP {resp.status_code}: {resp.text[:200]}")
            return None
    except Exception as e:
        safe_print(f"  Ollama error: {e}")
        return None


# ================= LINE Notify 推送 =================

LINE_NOTIFY_TOKEN = ""  # 填入你的 LINE Notify Token，空字串則不發送


def generate_daily_summary(today_str: str, cache: dict) -> str:
    """從快取產生當日快報摘要"""
    lines = [f"=== {today_str} 快報 ===\n"]

    # 漲幅排行
    price_data = []
    for stock in STOCK_LIST:
        code = stock.split()[0]
        name = stock.split()[1] if len(stock.split()) > 1 else code
        p = cache['price'].get(code)
        if not p:
            continue
        try:
            close = float(str(p[8]).replace(",", ""))
            chg = float(str(p[10]).replace(",", ""))
            sign = 1 if "red" in str(p[9]) else (-1 if "green" in str(p[9]) else 0)
            pct = (chg / (close - chg)) * 100 * sign if close != chg else 0
            price_data.append((code, name, close, pct))
        except Exception:
            pass

    if price_data:
        price_data.sort(key=lambda x: x[3], reverse=True)
        lines.append("[漲幅前三]")
        for code, name, close, pct in price_data[:3]:
            lines.append(f"  {name}({code}) {close:.0f} {pct:+.2f}%")
        lines.append("[跌幅前三]")
        for code, name, close, pct in price_data[-3:]:
            lines.append(f"  {name}({code}) {close:.0f} {pct:+.2f}%")

    # 法人 5 日買超最多
    inst_data = []
    for stock in STOCK_LIST:
        code = stock.split()[0]
        name = stock.split()[1] if len(stock.split()) > 1 else code
        t5 = cache['t86_5d'].get(code)
        if t5:
            inst_data.append((code, name, t5['total_5d']))
    if inst_data:
        inst_data.sort(key=lambda x: x[2], reverse=True)
        lines.append("\n[法人5日買超]")
        for code, name, total in inst_data[:3]:
            lines.append(f"  {name}({code}) {total:+,}")
        lines.append("[法人5日賣超]")
        for code, name, total in inst_data[-3:]:
            lines.append(f"  {name}({code}) {total:+,}")

    # 營收亮點
    rev_data = []
    for stock in STOCK_LIST:
        code = stock.split()[0]
        name = stock.split()[1] if len(stock.split()) > 1 else code
        revs = cache['revenue'].get(code, [])
        if len(revs) >= 2 and revs[-2]['revenue'] > 0:
            mom = ((revs[-1]['revenue'] - revs[-2]['revenue']) / revs[-2]['revenue']) * 100
            rev_data.append((code, name, mom))
    if rev_data:
        rev_data.sort(key=lambda x: x[2], reverse=True)
        lines.append("\n[營收月增率前三]")
        for code, name, mom in rev_data[:3]:
            lines.append(f"  {name}({code}) MoM {mom:+.1f}%")

    return "\n".join(lines)


def send_line_notify(message: str):
    """透過 LINE Notify 發送訊息"""
    if not LINE_NOTIFY_TOKEN:
        return
    try:
        requests.post("https://notify-api.line.me/api/notify",
                       headers={"Authorization": f"Bearer {LINE_NOTIFY_TOKEN}"},
                       data={"message": f"\n{message}"}, timeout=10)
        safe_print("  [LINE] 通知已發送")
    except Exception as e:
        safe_print(f"  [LINE] 發送失敗: {e}")


# ================= 歷史信號 CSV =================

def save_daily_csv(today_str: str, cache: dict):
    """每日將關鍵指標寫入 CSV，累積可做回測分析"""
    csv_path = "signal_history.csv"
    is_new = not os.path.exists(csv_path)
    fieldnames = [
        'date', 'code', 'name', 'close', 'change_pct', 'volume',
        'pe', 'pbr', 'yield_pct',
        'ma5', 'ma20', 'ma60', 'rsi14', 'volume_ratio', 'bias_20',
        'revenue', 'revenue_mom', 'revenue_yoy',
        'inst_today', 'inst_5d', 'foreign_5d', 'trust_5d',
        'margin_bal',
    ]

    with open(csv_path, 'a', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if is_new:
            writer.writeheader()

        for stock in STOCK_LIST:
            code = stock.split()[0]
            name = stock.split()[1] if len(stock.split()) > 1 else ""
            row = {'date': today_str, 'code': code, 'name': name}

            # 股價
            p = cache['price'].get(code)
            if p:
                try:
                    close = float(str(p[8]).replace(",", ""))
                    chg = float(str(p[10]).replace(",", ""))
                    sign = "+" if "red" in str(p[9]) else "-" if "green" in str(p[9]) else ""
                    pct = (chg / (close - chg)) * 100 if close != chg else 0
                    row['close'] = close
                    row['change_pct'] = round(pct if sign == "+" else -abs(pct), 2)
                    row['volume'] = int(str(p[2]).replace(",", ""))
                except Exception:
                    pass

            # 估值
            v = cache['valuation'].get(code)
            if v:
                row['pe'] = v['pe']
                row['pbr'] = v['pbr']
                row['yield_pct'] = v['yield_pct']

            # 技術面
            hist = cache['history'].get(code, [])
            if hist:
                tech = calc_technicals(hist)
                row['ma5'] = tech.get('MA5', '')
                row['ma20'] = tech.get('MA20', '')
                row['ma60'] = tech.get('MA60', '')
                row['rsi14'] = tech.get('RSI14', '')
                row['volume_ratio'] = tech.get('volume_ratio', '')
                row['bias_20'] = tech.get('bias_20', '')

            # 營收
            revs = cache['revenue'].get(code, [])
            if revs:
                latest = revs[-1]
                row['revenue'] = latest['revenue']
                if len(revs) >= 2 and revs[-2]['revenue'] > 0:
                    row['revenue_mom'] = round(((latest['revenue'] - revs[-2]['revenue']) / revs[-2]['revenue']) * 100, 2)
                ly = [r for r in revs if r['revenue_month'] == latest['revenue_month'] and r['revenue_year'] == latest['revenue_year'] - 1]
                if ly and ly[0]['revenue'] > 0:
                    row['revenue_yoy'] = round(((latest['revenue'] - ly[0]['revenue']) / ly[0]['revenue']) * 100, 2)

            # 籌碼
            t86 = cache['t86'].get(code)
            if t86:
                try:
                    row['inst_today'] = int(str(t86[18]).replace(",", ""))
                except Exception:
                    pass
            t5 = cache['t86_5d'].get(code)
            if t5:
                row['inst_5d'] = t5['total_5d']
                row['foreign_5d'] = t5['foreign_5d']
                row['trust_5d'] = t5['trust_5d']

            m = cache['margn'].get(code)
            if m:
                try:
                    row['margin_bal'] = int(str(m[5]).replace(",", ""))
                except Exception:
                    pass

            writer.writerow(row)

    safe_print(f"  [CSV] signal_history.csv 已更新（{len(STOCK_LIST)} 筆）")


# ================= 主流程 =================

if __name__ == "__main__":
    start_time = time.time()
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    weekday = now.weekday()

    if weekday == 0:
        mode = 'weekly'
    elif 1 <= weekday <= 4:
        mode = 'daily'
    else:
        print("Today is weekend, skipping.")
        exit()

    STOCK_THESIS = _load_thesis()

    report_type_name = "深度基本面週報" if mode == 'weekly' else "每日投資摘要"
    report_dir = "Daily_Reports"
    if not os.path.exists(report_dir):
        os.makedirs(report_dir)

    print(f"=== {today_str} ({report_type_name}) ===\n")
    date_for_api = now.strftime("%Y%m%d")

    # ── Phase 1：建立全市場資料快取 ──
    print("[Phase 1] 建立市場資料快取...")
    cache = build_market_cache(date_for_api)
    phase1_time = time.time() - start_time
    print(f"  Phase 1 完成: {phase1_time:.0f} 秒\n")

    # ── Phase 2：並行抓取新聞 + 組合 context ──
    print(f"[Phase 2] 並行抓取 {len(STOCK_LIST)} 支股票新聞...\n")
    stock_contents = {}
    market_summary = format_market_summary(cache)

    def _fetch_stock_data(stock):
        stock_code = stock.split()[0]
        safe_print(f"  >> {stock}")
        try:
            news = get_news_content(stock, mode)
            parts = [p for p in [
                format_thesis(stock_code, STOCK_THESIS),
                market_summary,
                format_price_data(stock_code, cache),
                format_technicals(stock_code, cache),
                format_quarterly_financials(stock_code, cache),
                format_valuation_context(stock_code, cache),
                format_dividend_analysis(stock_code, cache),
                format_revenue_data(stock_code, cache),
                format_chip_data(stock_code, date_for_api, cache),
                news,
            ] if p]
            return stock, "\n\n".join(parts)
        except Exception as e:
            safe_print(f"  {stock} error: {e}")
            return stock, ""

    with ThreadPoolExecutor(max_workers=NEWS_WORKERS) as pool:
        futures = {pool.submit(_fetch_stock_data, s): s for s in STOCK_LIST}
        for future in as_completed(futures):
            stock, content = future.result()
            stock_contents[stock] = content

    # ── Phase 3：Ollama 生成報告 ──
    print(f"\n[Phase 3] Ollama ({OLLAMA_MODEL}) 生成報告...\n")
    success_count = 0

    for stock in STOCK_LIST:
        content = stock_contents.get(stock, "")
        stock_code = stock.split()[0]
        stock_parts = stock.split()
        stock_name = stock_parts[1] if len(stock_parts) > 1 else ""

        if len(content) <= 300:
            safe_print(f"  [SKIP] {stock}")
            continue

        safe_print(f"  [AI] {stock}...")
        report = generate_report(stock, content, mode)
        if report:
            filename = f"{report_dir}/{today_str}_{stock_code}_{mode}.md"
            with open(filename, "w", encoding="utf-8") as f:
                f.write(f"# {stock} {report_type_name} ({today_str})\n\n")
                f.write(f"**標籤**： #s{stock_code} #{stock_name} #{mode} \n\n")
                f.write("---\n\n")
                f.write(report)
            safe_print(f"  [DONE] {stock}")
            success_count += 1

    # ── Phase 4：儲存歷史信號 CSV + 每日快報 ──
    save_daily_csv(today_str, cache)
    summary = generate_daily_summary(today_str, cache)
    print(f"\n{summary}")
    send_line_notify(summary)

    elapsed = time.time() - start_time
    minutes = int(elapsed // 60)
    seconds = int(elapsed % 60)
    print(f"\n=== 完成 {success_count}/{len(STOCK_LIST)} 檔，耗時 {minutes}分{seconds}秒 ===")
