#!/usr/bin/env python3
"""
Builds the small per-ID performance files that the Shell FOS visit form shows to reps.

Reads   reports/tertiary/data/scans_*.csv   (listed in manifest.json -> "scans")   key: WorkshopCode (= Share ID)
        reports/tertiary/data/sales_*.csv   (listed in manifest.json -> "sales")   key: Bizom ID
Writes  reports/tertiary/perf/scans/<XX>.json  and  reports/tertiary/perf/sales/<XX>.json
        (XX = first 2 letters/digits of a Share ID, first 3 digits of a Bizom ID, so the app downloads one tiny file per lookup).

Only the latest month in the data and the 3 months before it are kept.
Run it from the repo root:   python tools/build_perf.py
(The GitHub Action in .github/workflows/build-perf.yml runs it for you whenever a scan/sales file is uploaded.)
"""
import csv, json, os, re, shutil, sys
from collections import defaultdict
from datetime import date

DATA_DIR = os.path.join("reports", "tertiary", "data")
OUT_DIR = os.path.join("reports", "tertiary", "perf")
KEEP_MONTHS = 4          # latest month + 3 before it

KINDS = {
    # kind: (manifest key, id column, date column, [value column 1, value column 2], column titles)
    "scans": ("scans", ["WorkshopCode"], ["Date"], ["#OfOilScans", "volume"], ["Scans", "Litres"]),
    "sales": ("sales", ["Bizom ID"], ["DATE", "Date"], ["Volume", "QTY PCS"], ["Litres", "Pcs"]),
}
# How many leading characters of an ID name its file (the app uses the same numbers).
SHARD_LEN = {"scans": 2, "sales": 3}


def open_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def num(x):
    try:
        return float(str(x).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def parse_date(s):
    m = re.match(r"^\s*(\d{1,2})[-/](\d{1,2})[-/](\d{4})", s or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def pick(row, names):
    for n in names:
        if n in row and row[n] is not None:
            return row[n]
    return ""


def tidy(v):
    v = round(v, 2)
    return int(v) if v == int(v) else v


def shard_name(i, n):
    k = re.sub(r"[^A-Z0-9]", "", i.upper())[:n]
    return k if len(k) == n else None


def month_list(through):
    y, m = through.year, through.month
    out = []
    for _ in range(KEEP_MONTHS):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def build(kind, files):
    _, id_cols, date_cols, val_cols, titles = KINDS[kind]
    rows_by_file = []
    through = None
    for f in files:
        path = os.path.join(DATA_DIR, f)
        if not os.path.exists(path):
            print(f"  skip (missing): {f}")
            continue
        for r in csv.DictReader(open_text(path).splitlines()):
            d = parse_date(pick(r, date_cols))
            if not d:
                continue
            rows_by_file.append((d, r))
            if through is None or d > through:
                through = d
    if through is None:
        print(f"{kind}: no usable rows")
        return None
    months = month_list(through)
    keep = set(months)
    data = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0.0])))
    for d, r in rows_by_file:
        mk = f"{d.year:04d}-{d.month:02d}"
        if mk not in keep:
            continue
        ident = pick(r, id_cols).strip().upper()
        prod = (pick(r, ["Product"]) or "").strip()
        if not ident or not prod:
            continue
        cell = data[ident][mk][prod]
        cell[0] += num(r.get(val_cols[0]))
        cell[1] += num(r.get(val_cols[1]))

    shards = defaultdict(dict)
    for ident, per_month in data.items():
        sn = shard_name(ident, SHARD_LEN[kind])
        if not sn:
            continue
        shards[sn][ident] = {
            mk: [[p, tidy(v[0]), tidy(v[1])] for p, v in sorted(prods.items())]
            for mk, prods in sorted(per_month.items())
        }
    out = os.path.join(OUT_DIR, kind)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    total = 0
    for sn, ids in shards.items():
        payload = {"kind": kind, "cols": titles, "through": through.isoformat(), "months": months, "d": ids}
        text = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        with open(os.path.join(out, sn + ".json"), "w", encoding="utf-8") as fh:
            fh.write(text)
        total += len(text)
    print(f"{kind}: data through {through.isoformat()}, {len(data)} IDs, {len(shards)} files, "
          f"{total/1024:.0f} KB in total, largest {max(len(json.dumps(v)) for v in shards.values())/1024:.0f} KB")
    return through.isoformat()


def main():
    manifest_path = os.path.join(DATA_DIR, "manifest.json")
    manifest = json.load(open(manifest_path, encoding="utf-8")) if os.path.exists(manifest_path) else {}
    meta = {}
    for kind, spec in KINDS.items():
        files = manifest.get(spec[0]) or sorted(
            f for f in os.listdir(DATA_DIR) if f.lower().startswith(kind + "_") and f.lower().endswith(".csv"))
        through = build(kind, files)
        if through:
            meta[kind] = {"through": through}
        # A data file that is in the folder but not listed in manifest.json is left out (the admin app ignores it too).
        for f in sorted(os.listdir(DATA_DIR)):
            if f.lower().startswith(kind + "_") and f.lower().endswith(".csv") and f not in files:
                print(f"  WARNING: {f} is not listed in manifest.json under \"{spec[0]}\", so it was NOT used.")
    # Tells the app the folder is reachable, and how far each data set runs (so "no data for this ID" is accurate).
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, separators=(",", ":"), sort_keys=True)


if __name__ == "__main__":
    if not os.path.isdir(DATA_DIR):
        sys.exit(f"Run this from the repo root (cannot find {DATA_DIR}).")
    main()
