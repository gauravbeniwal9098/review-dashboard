# -*- coding: utf-8 -*-
"""
Altametrics Review Sync (free, no API keys needed)

Automatic : Google Play (google-play-scraper), App Store (Apple public RSS feed)
Manual    : Glassdoor, Indeed, Comparably, G2, Capterra etc. -> manual_reviews.csv

Rules:
- Database kabhi wipe nahi hota, sirf naye reviews add/update hote hain.
- Koi fake/fallback number nahi. Fail hua to dashboard par status "FAILED" dikhega.
"""
import csv
import datetime as dt
import glob
import hashlib
import json
import os
import re
import traceback

import requests
from google_play_scraper import app as gp_app, reviews as gp_reviews, Sort

import store_downloads

# ---------------- CONFIG ----------------
COMPANY_NAME = "Altametrics"
APP_DISPLAY_NAME = "Apps"

# ---- APPS LIST: naya app add karna ho to yahan ek block copy karke IDs bhar dein ----
# android = Play Store link mein "id=" ke baad wala text
# ios     = App Store link mein "id" ke baad wale numbers
# Kisi app ka ek store na ho to us field ko "" (khaali) chhod dein.
APPS = [
    {"name": "Altametrics Schedules", "android": "com.altametrics.zipschedulesers", "ios": "1207426322"},
    {"name": "Altametrics Clock", "android": "com.altametrics.zipclockers", "ios": "1327860435"},
    {"name": "Altametrics DAR", "android": "com.altametrics.ersdashboard", "ios": "1439365607"},
    {"name": "Altametrics Inventory Pro", "android": "com.altametrics.zipinventory", "ios": "1327917494"},
]
STORE_COUNTRY = "us"
GP_MAX_REVIEWS = 300          # har run mein latest kitne Play reviews laane hain
IOS_RSS_PAGES = 10            # Apple RSS max 10 pages (~500 reviews)

DB_FILE = "reviews_database.json"
MANUAL_CSV = "manual_reviews.csv"
WEB_CSV = "web_reviews.csv"          # laptop wala web_scraper_local.py yeh file bharta hai
WEB_STATUS = "web_status.json"
MANUAL_DOWNLOADS = "manual_downloads.csv"  # App Store downloads (App Store Connect se) haath se
OUT_HTML = "index.html"
OUT_CSV = "all_reviews.csv"
TEMPLATE = "dashboard_template.html"

HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ReviewSync/1.0)"}


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def make_id(*parts):
    raw = "|".join(str(p or "").strip().lower() for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------- FETCHERS ----------------
def fetch_google_play(app_name, pkg):
    info = gp_app(pkg, lang="en", country=STORE_COUNTRY)
    result, _ = gp_reviews(
        pkg, lang="en", country=STORE_COUNTRY,
        sort=Sort.NEWEST, count=GP_MAX_REVIEWS,
    )
    reviews = []
    for r in result:
        at = r.get("at")
        reviews.append({
            "id": "gp_" + str(r.get("reviewId")),
            "platform": "Google Play",
            "app": app_name,
            "author": r.get("userName") or "",
            "title": "",
            "rating": r.get("score"),
            "date": at.strftime("%Y-%m-%d") if at else "",
            "text": r.get("content") or "",
        })
    summary = {
        "rating": round(float(info.get("score") or 0), 2),
        "total_ratings": info.get("ratings"),
        "total_reviews": info.get("reviews"),
        "installs_label": info.get("installs"),        # jaise "100,000+"
        "min_installs": info.get("minInstalls"),
        "real_installs": info.get("realInstalls"),     # Google ka andaaza (exact nahi)
    }
    return reviews, summary


def fetch_app_store(app_name, app_id):
    # Rating summary
    lookup = requests.get(
        "https://itunes.apple.com/lookup",
        params={"id": app_id, "country": STORE_COUNTRY},
        headers=HTTP_HEADERS, timeout=30,
    ).json()
    res = (lookup.get("results") or [{}])[0]
    summary = {
        "rating": round(float(res.get("averageUserRating") or 0), 2),
        "total_ratings": res.get("userRatingCount"),
        "total_reviews": None,
    }

    reviews = []
    for page in range(1, IOS_RSS_PAGES + 1):
        url = (f"https://itunes.apple.com/{STORE_COUNTRY}/rss/customerreviews/"
               f"page={page}/id={app_id}/sortby=mostrecent/json")
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=30)
        if resp.status_code != 200:
            break
        entries = resp.json().get("feed", {}).get("entry", [])
        if isinstance(entries, dict):
            entries = [entries]
        page_reviews = [e for e in entries if "im:rating" in e]
        if not page_reviews:
            break
        for e in page_reviews:
            reviews.append({
                "id": "ios_" + e.get("id", {}).get("label", ""),
                "platform": "App Store",
                "app": app_name,
                "author": e.get("author", {}).get("name", {}).get("label", ""),
                "title": e.get("title", {}).get("label", ""),
                "rating": int(e.get("im:rating", {}).get("label", 0) or 0),
                "date": e.get("updated", {}).get("label", "")[:10],
                "text": e.get("content", {}).get("label", ""),
            })
    return reviews, summary


def load_csv_reviews(path):
    """CSV (manual_reviews.csv ya web_reviews.csv) se reviews padhta hai."""
    if not os.path.exists(path):
        return {}
    by_platform = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            platform = (row.get("platform") or "").strip()
            if not platform or platform.startswith("#"):
                continue
            date = (row.get("date") or "").strip()
            try:
                dt.date.fromisoformat(date)
            except ValueError:
                print(f"  ! {path}: galat date '{date}' (YYYY-MM-DD chahiye), row skip")
                continue
            try:
                rating = float(row["rating"]) if (row.get("rating") or "").strip() else None
            except ValueError:
                rating = None
            text = (row.get("text") or "").strip()
            title = (row.get("title") or "").strip()
            app_name = (row.get("app") or "").strip()
            by_platform.setdefault(platform, []).append({
                "id": "m_" + make_id(platform, app_name, date, title, text[:80]),
                "platform": platform,
                "app": app_name,
                "author": (row.get("author") or "").strip(),
                "title": title,
                "rating": rating,
                "date": date,
                "text": text,
            })
    return by_platform


# ---------------- DATABASE ----------------
def load_db():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, encoding="utf-8") as f:
                db = json.load(f)
            db.setdefault("reviews", {})
            db.setdefault("status", {})
            return db
        except Exception:
            print("  ! Database file corrupt, backup bana raha hoon")
            os.replace(DB_FILE, DB_FILE + ".corrupt.bak")
    return {"reviews": {}, "status": {}}


def save_db(db):
    tmp = DB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, DB_FILE)


UPLOAD_DIR = "review_uploads"


def _sig(r):
    """Ek hi review do jagah se aaye (auto + upload) to pehchaanne ke liye."""
    t = re.sub(r"\W+", " ", (r.get("text") or r.get("title") or "").lower()).strip()[:100]
    return (r.get("platform"), r.get("app") or "", t)


def merge_dedup(db, reviews):
    """Upload kiye reviews jodta hai, lekin jo pehle se (auto se) hain unhe dobara nahi."""
    seen = {_sig(r): rid for rid, r in db["reviews"].items()}
    added = 0
    for r in reviews:
        sig = _sig(r)
        if not sig[2]:
            continue
        old = seen.get(sig)
        if old and old != r["id"]:
            continue
        if r["id"] not in db["reviews"]:
            added += 1
        db["reviews"][r["id"]] = r
        seen[sig] = r["id"]
    return added


def _read_any_csv(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(text.splitlines()))


def load_uploaded_reviews():
    """Play Console se download ki review files (reviews_<package>_YYYYMM.csv) ya
    hamare template wali CSV, jo repo mein ya review_uploads/ folder mein daali gayi hon."""
    pkg_to_app = {a["android"]: a["name"] for a in APPS if a.get("android")}
    paths = sorted(glob.glob("reviews_*.csv") + glob.glob(os.path.join(UPLOAD_DIR, "*.csv")))
    out = []
    for path in paths:
        try:
            rows = _read_any_csv(path)
        except Exception as e:
            print(f"  ! {path} padh nahi paya: {e}")
            continue
        if not rows:
            continue
        cols = {k.strip().lower(): k for k in rows[0].keys() if k}
        found = 0
        if "star rating" in cols and "package name" in cols:          # Google Play export
            for r in rows:
                g = lambda name: (r.get(cols.get(name, ""), "") or "").strip()
                text, title = g("review text"), g("review title")
                if not (text or title):
                    continue                                          # sirf stars, text nahi
                pkg = g("package name")
                date = g("review submit date and time")[:10]
                try:
                    dt.date.fromisoformat(date)
                    rating = float(g("star rating"))
                except ValueError:
                    continue
                app_name = pkg_to_app.get(pkg, pkg)
                out.append({"id": "gpx_" + make_id(pkg, g("review submit millis since epoch"), text[:80]),
                            "platform": "Google Play", "app": app_name,
                            "author": ", ".join(x for x in (g("device"), g("reviewer language")) if x),
                            "title": title, "rating": rating, "date": date, "text": text})
                found += 1
        elif "platform" in cols and "date" in cols:                   # hamara simple template
            for plat, rs in load_csv_reviews(path).items():
                out.extend(rs)
                found += len(rs)
        else:
            print(f"  ! {path}: format pehchaana nahi (Play Console export ya template chahiye)")
            continue
        print(f"  UPLOAD {path}: {found} reviews")
    return out


def merge(db, reviews):
    added = 0
    for r in reviews:
        if not r.get("id"):
            continue
        if r["id"] not in db["reviews"]:
            added += 1
        db["reviews"][r["id"]] = r
    return added


def record_downloads(db):
    """Har din Google Play ka installs count save karta hai, taaki date range mein badhat nikal sakein."""
    hist = db.setdefault("downloads", {})
    today = dt.date.today().isoformat()
    for key, st in db["status"].items():
        if not key.startswith("Google Play · ") or not st.get("ok"):
            continue
        n = (st.get("summary") or {}).get("real_installs")
        if n:
            hist.setdefault(key, {})[today] = int(n)


DOWNLOADS_XLSX = "downloads.xlsx"     # ek Excel, har app+store ka alag tab
DOWNLOADS_DIR = "downloads_uploads"   # ya App Store / Play Console ki export files seedha yahan

SHORT_NAMES = {"schedules": "Altametrics Schedules", "clock": "Altametrics Clock",
               "dar": "Altametrics DAR", "inventory": "Altametrics Inventory Pro"}


def _to_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v or "").strip().strip('"')
    for fmt in ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%m/%d/%y", "%m/%d/%Y",
                "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    try:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _to_num(v):
    try:
        return int(round(float(str(v).replace(",", "").strip())))
    except (TypeError, ValueError):
        return None


def _app_from_text(text):
    t = (text or "").lower()
    for a in APPS:
        if a["name"].lower() in t:
            return a["name"]
    for key, name in SHORT_NAMES.items():
        if re.search(rf"(^|[^a-z]){key}([^a-z]|$)", t):
            return name
    return None


def _store_from_text(text):
    t = (text or "").lower()
    if any(k in t for k in ("first-time download", "app store", "ios", "apple", "appstore")):
        return "App Store"
    if any(k in t for k in ("acquisition", "install", "google play", "play store", "android", "play")):
        return "Google Play"
    return None


def _series_to_periods(points):
    """[(date, value)] -> har row ka period. Daily / weekly / monthly khud pehchaanta hai."""
    points = sorted(points)
    if not points:
        return []
    gaps = sorted((b[0] - a[0]).days for a, b in zip(points, points[1:])) or [1]
    step = gaps[len(gaps) // 2]
    out = []
    for d, v in points:
        if step >= 27:      # monthly
            nxt = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            end = nxt - dt.timedelta(days=1)
        elif step >= 6:     # weekly
            end = d + dt.timedelta(days=6)
        else:               # daily
            end = d
        out.append((d, end, v, step))
    return out


def _parse_export_rows(rows):
    """Export ki lines: upar kuch info lines (Name, Start Date...), phir 'Date,<metric>' header."""
    meta_app, header_i = None, None
    for i, r in enumerate(rows):
        if not r:
            continue
        first = str(r[0] or "").strip().lower()
        if first == "name" and len(r) > 1:
            meta_app = _app_from_text(str(r[1]))
        if first == "date" and len(r) > 1:
            header_i = i
            break
    if header_i is None:
        return None
    metric = str(rows[header_i][1] or "")
    points = []
    for r in rows[header_i + 1:]:
        if not r or len(r) < 2:
            continue
        d, n = _to_date(r[0]), _to_num(r[1])
        if d and n is not None:
            points.append((d, n))
    return {"app": meta_app, "metric": metric, "periods": _series_to_periods(points)}


def _resolve(sources):
    """Ek hi app+store ki kai files ho to: jo file baad tak ka data rakhti hai (aur
    zyaada detail wali) woh apne time range ke liye purani ko replace karti hai."""
    by_key = {}
    for src in sources:
        by_key.setdefault((src["app"], src["store"]), []).append(src)
    rows = []
    for (app, store), lst in by_key.items():
        lst.sort(key=lambda x: (x["periods"][-1][1], -x["periods"][0][3]))
        kept = []
        for src in lst:
            c0, c1 = src["periods"][0][0], src["periods"][-1][1]
            kept = [p for p in kept if p[1] < c0 or p[0] > c1]
            kept += src["periods"]
        for start, end, v, _ in sorted(kept):
            rows.append({"start": start.isoformat(), "end": end.isoformat(),
                         "app": app, "store": store, "downloads": v})
    return rows


def load_download_sources():
    """downloads.xlsx (har tab = ek app+store) aur downloads_uploads/ ki export files."""
    sources = []

    def add(label, app, store, periods):
        if not periods:
            print(f"  ! {label}: koi data line nahi mili, skip")
        elif not app or not store:
            print(f"  ! {label}: app ya store pehchaana nahi (file/tab ke naam mein app aur "
                  f"'App Store' ya 'Google Play' likhein), skip")
        else:
            sources.append({"app": app, "store": store, "periods": periods})
            step = periods[0][3]
            kind = "monthly" if step >= 27 else "weekly" if step >= 6 else "daily"
            print(f"  DL {label}: {app}, {store}, {len(periods)} {kind} rows "
                  f"({periods[0][0]} se {periods[-1][1]})")

    # 1) Excel ke tabs
    if os.path.exists(DOWNLOADS_XLSX):
        from openpyxl import load_workbook
        wb = load_workbook(DOWNLOADS_XLSX, data_only=True, read_only=True)
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            label = f"{DOWNLOADS_XLSX} '{ws.title}'"
            app, store = _app_from_text(ws.title), _store_from_text(ws.title)
            head = [str(x or "").strip().lower() for x in (rows[0] if rows else [])]
            if head[:3] == ["week_start", "week_end", "downloads"]:      # hamara purana template
                periods = []
                for r in rows[1:]:
                    if len(r) < 3:
                        continue
                    d, n = _to_date(r[0]), _to_num(r[2])
                    if d and n is not None:
                        e = _to_date(r[1]) or d + dt.timedelta(days=6)
                        periods.append((d, e, n, (e - d).days + 1))
                add(label, app, store, sorted(periods))
                continue
            parsed = _parse_export_rows(rows)
            if parsed:
                add(label, app or parsed["app"], store or _store_from_text(parsed["metric"]),
                    parsed["periods"])
            elif any(any(c not in (None, "") for c in r) for r in rows):
                print(f"  ! {label}: 'Date' wala header nahi mila, skip")

    # 2) Seedha export files
    for path in sorted(glob.glob(os.path.join(DOWNLOADS_DIR, "*.csv"))):
        try:
            rows = list(csv.reader(_read_text(path).splitlines()))
        except Exception as e:
            print(f"  ! {path} padh nahi paya: {e}")
            continue
        parsed = _parse_export_rows(rows)
        if not parsed:
            print(f"  ! {path}: 'Date' wala header nahi mila, skip")
            continue
        name = os.path.basename(path)
        add(path, parsed["app"] or _app_from_text(name),
            _store_from_text(parsed["metric"]) or _store_from_text(name), parsed["periods"])
    return _resolve(sources)


def save_download_files(db):
    """Files ka data database mein hamesha ke liye save. Isliye purani files baad mein
    delete ya overwrite kar sakte ho, dashboard ka data nahi jayega."""
    saved = db.setdefault("download_periods", [])
    new = load_download_sources()
    if not new:
        return
    cover = {}
    for r in new:
        k = (r["app"], r["store"])
        lo, hi = cover.get(k, (r["start"], r["end"]))
        cover[k] = (min(lo, r["start"]), max(hi, r["end"]))
    # Jo purane rows naye data ke time range ke andar aate hain, unki jagah naya data
    kept = [r for r in saved
            if not ((r["app"], r["store"]) in cover
                    and cover[(r["app"], r["store"])][0] <= r["start"]
                    and r["end"] <= cover[(r["app"], r["store"])][1])]
    db["download_periods"] = sorted(kept + new, key=lambda r: (r["app"], r["store"], r["start"]))
    print(f"  DL saved: {len(db['download_periods'])} rows database mein")


def _read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig", errors="replace")


def load_manual_downloads():
    """manual_downloads.csv: week_start,week_end (YYYY-MM-DD), app, store, downloads.
    Purani 'month' (YYYY-MM) wali lines bhi chalti hain."""
    rows = []
    if not os.path.exists(MANUAL_DOWNLOADS):
        return rows
    with open(MANUAL_DOWNLOADS, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            start = (r.get("week_start") or "").strip()
            end = (r.get("week_end") or "").strip()
            month = (r.get("month") or "").strip()
            label = start or month
            if not label or label.startswith("#"):
                continue
            try:
                if start:
                    s_d = dt.date.fromisoformat(start)
                    e_d = dt.date.fromisoformat(end) if end else s_d + dt.timedelta(days=6)
                else:
                    y, m = (int(x) for x in month.split("-"))
                    s_d = dt.date(y, m, 1)
                    e_d = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
            except ValueError:
                print(f"  ! {MANUAL_DOWNLOADS}: galat date '{label}' (YYYY-MM-DD chahiye), row skip")
                continue
            try:
                n = int(str(r.get("downloads") or "").replace(",", "").strip())
            except ValueError:
                print(f"  ! {MANUAL_DOWNLOADS}: {label} ka downloads number nahi hai, row skip")
                continue
            rows.append({"start": s_d.isoformat(), "end": e_d.isoformat(),
                         "app": (r.get("app") or "").strip(),
                         "store": (r.get("store") or "App Store").strip(), "downloads": n})
    return rows


def migrate_old_db(db):
    """Purane single-app database ko naye multi-app format mein convert karta hai."""
    first = APPS[0]["name"] if APPS else ""
    for r in db["reviews"].values():
        if "app" not in r:
            r["app"] = first if r["id"].startswith(("gp_", "ios_")) else ""
    for old_key in ("Google Play", "App Store"):
        db["status"].pop(old_key, None)


def run_source(db, name, func, *args):
    status = db["status"].setdefault(name, {})
    status["source"] = "auto"
    try:
        reviews, summary = func(*args)
        added = merge(db, reviews)
        status.update({"ok": True, "last_success": now_iso(), "error": "",
                       "summary": summary, "fetched": len(reviews)})
        print(f"  OK  {name}: {len(reviews)} fetched, {added} new")
    except Exception as e:
        status.update({"ok": False, "last_attempt": now_iso(),
                       "error": f"{type(e).__name__}: {e}"[:300]})
        print(f"  FAIL {name}: {e}")
        traceback.print_exc()


# ---------------- OUTPUT ----------------
def write_outputs(db):
    reviews = sorted(db["reviews"].values(), key=lambda r: r.get("date", ""), reverse=True)

    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["platform", "app", "author", "title", "rating", "date", "text"],
                           extrasaction="ignore")
        w.writeheader()
        w.writerows(reviews)

    payload = {
        "company": COMPANY_NAME,
        "app": APP_DISPLAY_NAME,
        "generated": now_iso(),
        "status": db["status"],
        "reviews": reviews,
        "apps": [a["name"] for a in APPS],
        "downloads": db.get("downloads", {}),
        "downloads_manual": load_manual_downloads() + db.get("download_periods", []),
        "store_daily": db.get("store_daily", {}),
        "downloads_status": db.get("downloads_status", {}),
    }
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(tpl.replace("__REVIEW_DATA__", data_json))


def main():
    print("=== Review Sync start ===")
    db = load_db()
    migrate_old_db(db)

    for a in APPS:
        if a.get("android"):
            run_source(db, f"Google Play · {a['name']}", fetch_google_play, a["name"], a["android"])
        if a.get("ios"):
            run_source(db, f"App Store · {a['name']}", fetch_app_store, a["name"], str(a["ios"]))

    for platform, rows in load_csv_reviews(MANUAL_CSV).items():
        added = merge_dedup(db, rows)
        if platform not in ("Google Play", "App Store"):
            db["status"][platform] = {"ok": True, "source": "manual", "last_success": now_iso(),
                                      "error": "", "fetched": len(rows)}
        print(f"  CSV {platform}: {len(rows)} rows, {added} new")

    uploaded = load_uploaded_reviews()
    if uploaded:
        print(f"  UPLOAD total: {merge_dedup(db, uploaded)} naye reviews jude")

    for platform, rows in load_csv_reviews(WEB_CSV).items():
        added = merge(db, rows)
        print(f"  WEB {platform}: {len(rows)} rows, {added} new")
    if os.path.exists(WEB_STATUS):
        try:
            with open(WEB_STATUS, encoding="utf-8") as f:
                for platform, st in json.load(f).items():
                    db["status"][platform] = dict(st, source="laptop")
        except ValueError:
            print(f"  ! {WEB_STATUS} padh nahi paya")

    record_downloads(db)
    save_download_files(db)
    store_downloads.sync(db, APPS)
    save_db(db)
    write_outputs(db)
    print(f"=== Done: {len(db['reviews'])} total reviews in database ===")


if __name__ == "__main__":
    main()
