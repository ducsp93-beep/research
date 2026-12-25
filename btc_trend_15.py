"""BTC-USD trend alert. Runs until you close it. Needs only Python 3.9+.

Windows: double-click this file. To exit: close the window or press Ctrl+C.
"""
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

# ---------------- Parameters ----------------
RUN_MINUTES = (7, 22, 37, 52)  # check the market at these minutes of every hour
RUN_SECOND = 5                 # a few seconds late, so the candles exist
RUN_ON_START = os.getenv("RUN_ON_START", "1") == "1"  # also check right after launch
HEARTBEAT_MINUTES = 5          # "still alive" line while waiting
MAX_HOURS = float(os.getenv("MAX_HOURS", "0"))  # 0 = no limit (GitHub sets this)

N = 13
NTFY_URL = "https://ntfy.sh/bounce15"
ANCHOR_CANDLE = 900  # 15 min
TO_CHECK = [  # (candle size in seconds, nth candle; 1 = the one still forming)
    (60, 10), (60, 16), (60, 26), (60, 42), (60, 69), (60, 111), (60, 179), (900, 19),
    (900, 31), (900, 51), (900, 82), (900, 133), (900, 215), (3600, 87),
    (3600, 140), (3600, 227),
]
# --------------------------------------------

API = "https://api.exchange.coinbase.com/products/BTC-USD"
LOCAL_TZ = timezone(timedelta(hours=7))  # Vietnam


def log(text):
    print(f"[{datetime.now(LOCAL_TZ):%d %b %H:%M:%S}] {text}", flush=True)


def http(url, data=None, headers=None):
    request = urllib.request.Request(
        url, data=data, headers={"User-Agent": "btc-trend-alert", **(headers or {})})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read()


def get_json(url):
    return json.loads(http(url))


def get_opens(granularity):
    """{candle start time: open price} for the latest ~300 candles."""
    rows = get_json(f"{API}/candles?granularity={granularity}")
    return {row[0]: float(row[3]) for row in rows}  # [time, low, high, open, close, volume]


def open_of_nth(opens, granularity, n, now):
    """Return (start time, open) of the nth candle, counting back from the forming one."""
    start = (now // granularity) * granularity - (n - 1) * granularity
    # Coinbase omits candles with no trades: the next trade's open is then used.
    later = [t for t in opens if t >= start]
    if not later or min(opens) > start:
        raise RuntimeError(f"No candle data for ({granularity}, {n})")
    return start, opens[min(later)]


def check_market():
    """One market check. Sends the notification if the rule is met."""
    now = int(time.time())
    sizes = sorted({g for g, _ in TO_CHECK} | {ANCHOR_CANDLE})
    with ThreadPoolExecutor(max_workers=len(sizes) + 1) as pool:
        ticker = pool.submit(get_json, f"{API}/ticker")
        candles = {g: pool.submit(get_opens, g) for g in sizes}
        price = float(ticker.result()["price"])
        opens = {g: f.result() for g, f in candles.items()}

    _, anchor = open_of_nth(opens[ANCHOR_CANDLE], ANCHOR_CANDLE, 1, now)
    gaps = []
    for g, n in TO_CHECK:
        start, open_price = open_of_nth(opens[g], g, n, now)
        gaps.append((start, price - open_price))

    sign = (price > anchor) - (price < anchor)
    trend = {1: "Up", -1: "Down", 0: "Flat"}[sign]
    matches = sorted((m for m in gaps if m[1] * sign > 0), reverse=True)  # newest first

    result = {
        "price": price, "anchor": anchor, "trend": trend, "count": len(matches),
        "up": sum(gap > 0 for _, gap in gaps), "down": sum(gap < 0 for _, gap in gaps),
        "sent": False, "body": "",
    }
    if len(matches) < N:
        return result

    result["body"] = "\n".join(
        f"{datetime.fromtimestamp(start, LOCAL_TZ):%d %b at %H:%M} - {trend.lower()} ${abs(gap):,.0f}"
        for start, gap in matches)
    http(NTFY_URL, data=result["body"].encode(),
         headers={"Title": f"Price is {trend} among {len(matches)} candles"})
    result["sent"] = True
    return result


def run_check(stats):
    for attempt in (1, 2, 3):
        try:
            r = check_market()
            break
        except Exception as error:  # network or API trouble must not stop the loop
            log(f"Attempt {attempt}/3 failed: {error}")
            if attempt == 3:
                stats["failed"] += 1
                return
            time.sleep(10)

    stats["checks"] += 1
    stats["alerts"] += r["sent"]
    log("-" * 50)
    log(f"Price ${r['price']:,.2f} | 15m open ${r['anchor']:,.2f} | trend {r['trend']}")
    log(f"Gaps: {r['up']} up, {r['down']} down (need {N} matching the trend)")
    log(f"ALERT SENT: {r['trend']} among {r['count']} candles" if r["sent"] else "No alert")
    if r["body"]:
        print(r["body"], flush=True)
    log(f"Since start: {stats['checks']} checks, {stats['alerts']} alerts, {stats['failed']} failed")


def next_run_time(now):
    """Next timestamp after `now` that falls on one of RUN_MINUTES."""
    hour = now - now % 3600
    return min(t for h in (hour, hour + 3600) for m in RUN_MINUTES
               if (t := h + m * 60 + RUN_SECOND) > now)


def main():
    stats = {"checks": 0, "alerts": 0, "failed": 0}
    deadline = time.time() + MAX_HOURS * 3600 if MAX_HOURS else None
    log(f"Started. Checking at minutes {', '.join(f'{m:02d}' for m in RUN_MINUTES)}. "
        "Close the window or press Ctrl+C to exit.")
    if RUN_ON_START:
        run_check(stats)

    while True:
        target = next_run_time(time.time())
        if deadline and target > deadline:
            log("Time limit reached, exiting.")
            return
        log(f"Next check at {datetime.fromtimestamp(target, LOCAL_TZ):%H:%M}")
        last_beat = time.time()
        while (left := target - time.time()) > 0:
            time.sleep(min(left, 1))  # short naps: Ctrl+C stays responsive
            if time.time() - last_beat >= HEARTBEAT_MINUTES * 60 and target - time.time() > 30:
                log(f"Waiting... {int(target - time.time()) // 60 + 1} min to next check")
                last_beat = time.time()
        if time.time() - target > 120:
            log("Missed a check (computer was probably asleep). Waiting for the next one.")
            continue
        run_check(stats)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped by user.")
    except Exception as error:
        log(f"Fatal error: {error!r}")
        if os.name == "nt":
            input("Press Enter to close...")  # keep the window open to read the error
        raise
