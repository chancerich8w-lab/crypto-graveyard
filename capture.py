"""Crypto graveyard: daily snapshot of every CoinGecko coin, and a log of coins that vanish.

Runs once a day (GitHub Actions). Standard library only, no API key.
Writes:
  snapshots/YYYY-MM-DD.csv.gz  every listed coin, with market data where CoinGecko has it
  graveyard.csv                one row per coin that is missing from GRACE snapshots in a row
                               (so a coin that drops off for a day or two and comes back is not logged)
"""
import csv, gzip, io, json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone

API = "https://api.coingecko.com/api/v3"
SNAP_DIR = "snapshots"
GRAVE = "graveyard.csv"
FIELDS = ["id", "symbol", "name", "price_usd", "market_cap_usd", "volume_24h_usd", "rank", "last_updated"]
GRACE = 3  # snapshots in a row a coin must be missing before it counts as dead
GRAVE_FIELDS = ["date_gone", "last_seen", "id", "symbol", "name", "last_price_usd", "last_market_cap_usd", "last_volume_24h_usd", "last_rank"]


def get(path, tries=6):
    """GET JSON, backing off on rate limits (free tier is a few calls a minute)."""
    for n in range(tries):
        req = urllib.request.Request(API + path, headers={"Accept": "application/json", "User-Agent": "crypto-graveyard/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and n < tries - 1:
                wait = 30 * (n + 1)
                print(f"HTTP {e.code} on {path}, waiting {wait}s", flush=True)
                time.sleep(wait)
                continue
            raise
        except urllib.error.URLError:
            if n < tries - 1:
                time.sleep(30)
                continue
            raise


def capture():
    coins = {c["id"]: {"id": c["id"], "symbol": c.get("symbol", ""), "name": c.get("name", "")} for c in get("/coins/list")}
    print(f"{len(coins)} coins listed", flush=True)
    page = 1
    while True:  # market data, 250 coins a page, until an empty page
        rows = get(f"/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}")
        if not rows:
            break
        for m in rows:
            c = coins.setdefault(m["id"], {"id": m["id"], "symbol": m.get("symbol", ""), "name": m.get("name", "")})
            c.update(price_usd=m.get("current_price"), market_cap_usd=m.get("market_cap"), volume_24h_usd=m.get("total_volume"),
                     rank=m.get("market_cap_rank"), last_updated=m.get("last_updated"))
        print(f"page {page}: {len(rows)} rows", flush=True)
        page += 1
        time.sleep(8)  # stay under the free rate limit
    return coins


def write_snapshot(coins, day):
    os.makedirs(SNAP_DIR, exist_ok=True)
    path = os.path.join(SNAP_DIR, f"{day}.csv.gz")
    with gzip.open(path, "wt", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for c in sorted(coins.values(), key=lambda c: c["id"]):
            w.writerow(c)
    return path


def previous_snapshot(day):
    if not os.path.isdir(SNAP_DIR):
        return None, {}
    days = sorted(f[:10] for f in os.listdir(SNAP_DIR) if f.endswith(".csv.gz") and f[:10] < day)
    if not days:
        return None, {}
    with gzip.open(os.path.join(SNAP_DIR, days[-1] + ".csv.gz"), "rt", encoding="utf-8") as f:
        return days[-1], {r["id"]: r for r in csv.DictReader(f)}


def snapshot_days():
    if not os.path.isdir(SNAP_DIR):
        return []
    return sorted(f[:10] for f in os.listdir(SNAP_DIR) if f.endswith(".csv.gz"))


def load_snapshot(day):
    with gzip.open(os.path.join(SNAP_DIR, day + ".csv.gz"), "rt", encoding="utf-8") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def log_dead():
    """Log coins seen in a snapshot and missing from each of the GRACE snapshots after it.

    Looks at the newest GRACE+1 snapshots, so each coin is logged once, on the run that confirms it.
    Returns None while there are not enough snapshots yet."""
    days = snapshot_days()
    if len(days) < GRACE + 1:
        return None
    window = days[-(GRACE + 1):]
    base = load_snapshot(window[0])
    seen_later = set()
    for d in window[1:]:
        seen_later |= set(load_snapshot(d))
    gone = sorted(set(base) - seen_later)
    new_file = not os.path.exists(GRAVE)
    with open(GRAVE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(GRAVE_FIELDS)
        for cid in gone:
            p = base[cid]
            w.writerow([window[1], window[0], cid, p.get("symbol"), p.get("name"), p.get("price_usd"), p.get("market_cap_usd"), p.get("volume_24h_usd"), p.get("rank")])
    return gone


def main():
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    prev_day, prev = previous_snapshot(day)
    coins = capture()
    if prev and len(coins) < 0.8 * len(prev):  # a broken API reply must not bury thousands of live coins
        sys.exit(f"Only {len(coins)} coins vs {len(prev)} yesterday: refusing to log deaths. Rerun later.")
    print("wrote", write_snapshot(coins, day))
    gone = log_dead()
    if gone is None:
        print(f"fewer than {GRACE + 1} snapshots: nothing confirmed dead yet")
    else:
        print(f"{len(gone)} coins confirmed dead (missing {GRACE} snapshots in a row)")


if __name__ == "__main__":
    main()
