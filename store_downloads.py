# -*- coding: utf-8 -*-
"""
EXACT downloads, aapke apne developer accounts se (official, free):

App Store  -> App Store Connect API, "Sales and Trends" daily SALES report
              (first-time downloads + redownloads, har app ka, har din ka)
Google Play -> Play Console ka Cloud Storage bucket, monthly installs files
              (Daily User Installs, har app ka, har din ka)

Saari keys sirf GitHub Secrets se aati hain. Code ya repo mein kabhi key mat likhna.
Agar secrets set nahi hain to yeh hissa chupchaap skip ho jata hai.
"""
import csv
import datetime as dt
import gzip
import io
import json
import os
import time

import requests

APPLE_FIRST = {"1", "1F", "1T", "F1"}        # first-time downloads
APPLE_REDOWNLOAD = {"3", "3F", "3T", "F3"}   # redownloads
FIRST_RUN_DAYS = 90                          # pehli baar kitne din peeche tak laana hai


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def _num(x):
    try:
        return int(float(str(x).replace(",", "").strip() or 0))
    except ValueError:
        return 0


# ---------------- APP STORE ----------------
def _apple_token():
    import jwt  # PyJWT
    key = os.environ["ASC_PRIVATE_KEY"].replace("\\n", "\n").strip()
    now = int(time.time())
    return jwt.encode(
        {"iss": os.environ["ASC_ISSUER_ID"].strip(), "iat": now, "exp": now + 15 * 60,
         "aud": "appstoreconnect-v1"},
        key, algorithm="ES256",
        headers={"kid": os.environ["ASC_KEY_ID"].strip(), "typ": "JWT"})


def _apple_day(token, vendor, day):
    """Ek din ki report. Returns rows list, [] (us din koi download nahi), ya None (abhi ready nahi)."""
    r = requests.get(
        "https://api.appstoreconnect.apple.com/v1/salesReports",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/a-gzip"},
        params={"filter[frequency]": "DAILY", "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY", "filter[version]": "1_0",
                "filter[vendorNumber]": vendor, "filter[reportDate]": day},
        timeout=60)
    if r.status_code == 200:
        text = gzip.decompress(r.content).decode("utf-8", errors="replace")
        return list(csv.DictReader(io.StringIO(text), delimiter="\t"))
    if r.status_code == 404:
        return None
    if r.status_code in (401, 403):
        raise RuntimeError("App Store Connect ne key reject ki (401/403). Issuer ID, Key ID, "
                           "private key aur key ka role (Sales ya Finance) check karein.")
    raise RuntimeError(f"App Store Connect error {r.status_code}: {r.text[:200]}")


def fetch_app_store(db, apps):
    need = ("ASC_ISSUER_ID", "ASC_KEY_ID", "ASC_PRIVATE_KEY", "ASC_VENDOR_NUMBER")
    if not all(os.environ.get(k) for k in need):
        return "skip"
    ids = {str(a["ios"]): a["name"] for a in apps if a.get("ios")}
    daily = db.setdefault("store_daily", {})
    done = set(db.setdefault("store_done", {}).setdefault("App Store", []))
    token = _apple_token()
    vendor = os.environ["ASC_VENDOR_NUMBER"].strip()

    today = dt.date.today()
    start = today - dt.timedelta(days=FIRST_RUN_DAYS)
    fetched = 0
    for i in range((today - start).days, 0, -1):
        day = (today - dt.timedelta(days=i)).isoformat()
        if day in done:
            continue
        rows = _apple_day(token, vendor, day)
        if rows is None:
            # 404: ya to us din koi download nahi tha, ya report abhi bani nahi.
            # 3 din se purani ho to "0" maan lo, warna agli baar dobara try.
            if i >= 3:
                for name in ids.values():
                    daily.setdefault(f"App Store · {name}", {})[day] = {"downloads": 0, "redownloads": 0}
                done.add(day)
            continue
        per = {name: {"downloads": 0, "redownloads": 0} for name in ids.values()}
        for row in rows:
            name = ids.get(str(row.get("Apple Identifier", "")).strip())
            if not name:
                continue
            pt = str(row.get("Product Type Identifier", "")).strip()
            if pt in APPLE_FIRST:
                per[name]["downloads"] += _num(row.get("Units"))
            elif pt in APPLE_REDOWNLOAD:
                per[name]["redownloads"] += _num(row.get("Units"))
        for name, v in per.items():
            daily.setdefault(f"App Store · {name}", {})[day] = v
        done.add(day)
        fetched += 1
    db["store_done"]["App Store"] = sorted(done)[-400:]
    return f"{fetched} naye din"


# ---------------- GOOGLE PLAY ----------------
def fetch_google_play(db, apps):
    if not (os.environ.get("GPLAY_SERVICE_ACCOUNT_JSON") and os.environ.get("GPLAY_BUCKET")):
        return "skip"
    from google.cloud import storage
    from google.oauth2 import service_account

    info = json.loads(os.environ["GPLAY_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/devstorage.read_only"])
    client = storage.Client(credentials=creds, project=info.get("project_id"))
    bucket = client.bucket(os.environ["GPLAY_BUCKET"].replace("gs://", "").strip("/ "))

    daily = db.setdefault("store_daily", {})
    first_run = not any(k.startswith("Google Play · ") for k in daily)
    today = dt.date.today()
    months, d = set(), today - dt.timedelta(days=FIRST_RUN_DAYS if first_run else 45)
    while d <= today:
        months.add(d.strftime("%Y%m"))
        d += dt.timedelta(days=28)
    months.add(today.strftime("%Y%m"))

    files = 0
    for a in apps:
        pkg, name = a.get("android"), a["name"]
        if not pkg:
            continue
        store = daily.setdefault(f"Google Play · {name}", {})
        for m in sorted(months):
            blob = bucket.blob(f"stats/installs/installs_{pkg}_{m}_country.csv")
            try:
                raw = blob.download_as_bytes()
            except Exception as e:
                if "404" in str(e) or "No such object" in str(e):
                    continue
                if "403" in str(e):
                    raise RuntimeError("Bucket access denied (403). Service account ko Play Console mein "
                                       "'View app information and download bulk reports' (Global) do.")
                raise
            text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
            per_day = {}
            for row in csv.DictReader(io.StringIO(text)):
                day = (row.get("Date") or "").strip()
                if not day:
                    continue
                v = per_day.setdefault(day, {"downloads": 0, "device_installs": 0, "total_users": 0})
                v["downloads"] += _num(row.get("Daily User Installs"))
                v["device_installs"] += _num(row.get("Daily Device Installs"))
                v["total_users"] += _num(row.get("Total User Installs"))
            store.update(per_day)
            files += 1
    return f"{files} monthly files padhi"


def sync(db, apps):
    st = db.setdefault("downloads_status", {})
    for store, fn in (("App Store", fetch_app_store), ("Google Play", fetch_google_play)):
        try:
            msg = fn(db, apps)
            if msg == "skip":
                print(f"  --  Exact downloads {store}: secrets set nahi hain, skip")
                st.pop(store, None)
                continue
            st[store] = {"ok": True, "last_success": _now(), "error": ""}
            print(f"  OK  Exact downloads {store}: {msg}")
        except Exception as e:
            st.setdefault(store, {}).update({"ok": False, "last_attempt": _now(),
                                             "error": f"{type(e).__name__}: {e}"[:300]})
            print(f"  FAIL Exact downloads {store}: {e}")
