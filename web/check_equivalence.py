"""Check that the browser engine (web/engine.js) gives the same results as the Python model.

Runs the same projects through both and compares hourly series and calibration
reports. Needs Node.js.   python web/check_equivalence.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from fixtures import synthetic_temp  # noqa: E402
from rakennushaku import app as appmod, model  # noqa: E402
from rakennushaku.timebase import HOURS, hour_starts_utc  # noqa: E402

T = [synthetic_temp(x) for x in hour_starts_utc(2025)]


def base(heat=None, el=None, **bmods):
    p = {
        "year": 2025, "temperature": T,
        "buildings": [
            {"id": "a", "name": "Halli 1", "use": "broileri", "heated_m2": 1829, "heated": True, "circuit": "c1", "meter": "m1",
             "cycle": {"batch_days": 36, "empty_days": 10, "preheat_days": 2, "first_placement_doy": 12}},
            {"id": "b", "name": "Halli 2", "use": "broileri", "heated_m2": 1690, "heated": True, "circuit": "c1", "meter": "m1",
             "cycle": {"batch_days": 36, "empty_days": 10, "preheat_days": 2, "first_placement_doy": 35}},
            {"id": "c", "name": "Asuin", "use": "asuin", "heated_m2": 173, "heated": True, "circuit": "c1", "meter": "m1"},
            {"id": "d", "name": "Konehalli", "use": "korjaamo", "heated_m2": 483, "heated": True, "scope": "el", "circuit": "c1", "meter": "m1"},
        ],
        "circuits": [{"id": "c1", "name": "Hake", "data": heat or {"kind": "none"}}],
        "meters": [{"id": "m1", "name": "Pää", "data": el or {"kind": "none"}}],
    }
    for bid, mods in bmods.items():
        next(b for b in p["buildings"] if b["id"] == bid).update(mods)
    return p


MONTHS = [62, 50, 45, 30, 15, 9, 7, 8, 14, 30, 42, "", ]
HOURLY = [None if i % 997 == 0 else 12 + (i % 24) * 0.5 for i in range(HOURS)]
CASES = {
    "annual_fuel": base({"kind": "annual", "value": 520, "unit": "i-m3", "efficiency": 0.85}),
    "annual_base_share": base({"kind": "annual", "value": 353.6, "unit": "MWh", "base_share_pct": 20, "capacity_kw": 120}),
    "known_house": base({"kind": "annual", "value": 520, "unit": "i-m3", "efficiency": 0.85}, c={"known_heat_mwh": 22}),
    "known_too_big": base({"kind": "annual", "value": 10, "unit": "MWh"}, c={"known_heat_mwh": 22}),
    "monthly_known": base({"kind": "monthly", "unit": "MWh", "months": MONTHS}, c={"known_heat_mwh": 15}),
    "hourly_el_known": base(None, {"kind": "hourly", "values": HOURLY}, d={"known_el_mwh": 20}),
    "dryer_el_only": base({"kind": "annual", "value": 400, "unit": "MWh"}, {"kind": "annual", "value": 150, "unit": "MWh"},
                          d={"use": "kuivuri", "scope": "both"}),
    "all_known": base({"kind": "annual", "value": 100, "unit": "MWh"}, a={"known_heat_mwh": 40}, b={"known_heat_mwh": 40}, c={"known_heat_mwh": 25}),
    # heating systems
    "district_annual": base({"kind": "annual", "value": 300, "unit": "MWh", "system": "district"}),
    "hp_submeter": base({"kind": "annual", "value": 110, "unit": "MWh_el", "system": "heatpump", "cop": 3.1, "el_meter": "m1"},
                        {"kind": "annual", "value": 260, "unit": "MWh"}),
    "el_submeter_too_big": base({"kind": "annual", "value": 300, "unit": "MWh_el", "system": "electric"},
                                {"kind": "annual", "value": 200, "unit": "MWh"}),
    "el_joint_annual": base({"kind": "none", "system": "electric"}, {"kind": "annual", "value": 420, "unit": "MWh"}),
    "hp_joint_monthly": base({"kind": "none", "system": "heatpump", "cop": 2.8, "capacity_kw": 90},
                             {"kind": "monthly", "unit": "MWh", "months": [48, 41, 37, 26, 17, 13, 12, 13, 16, 24, 33, 44]}),
    "hp_joint_hourly_known": base({"kind": "none", "system": "heatpump", "cop": 3.0},
                                  {"kind": "hourly", "values": [None if i % 997 == 0 else 14 + 9 * max(0.0, 5 - T[i]) / 10 + (i % 24) * 0.3 for i in range(HOURS)]},
                                  d={"known_el_mwh": 15}),
}

# PV yield (kWh/kWp) passed through to the export: column H of the CSV must match byte for byte.
PV = [None if i % 1999 == 0 else round(max(0.0, 0.7 * __import__("math").sin(__import__("math").pi * ((i % 24) - 4) / 16)), 4)
      for i in range(HOURS)]
CASES["pv_export"] = dict(base({"kind": "annual", "value": 520, "unit": "i-m3", "efficiency": 0.85}), pv=PV)
PV_GRID = [[g, t] for g in (0, 50, 200, 450, 800, 1050) for t in (-20, 0, 15, 30)]

JS = """
globalThis.localStorage={getItem(){return null},setItem(){}};
require(process.argv[2]);
const cases=JSON.parse(require('fs').readFileSync(process.argv[3],'utf8')); const out={};
for (const [k,p] of Object.entries(cases)) out[k]=RH.run(RH.prepare(p));
out.__csv=RH.csv(out.pv_export, Array.from({length:8760},(_,i)=>40+(i%24)));
out.__pv=JSON.parse(process.argv[4]).map(([g,t])=>RH.pvYield(g,t));
process.stdout.write(JSON.stringify(out));
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        cj = Path(td) / "cases.json"
        cj.write_text(json.dumps(CASES), encoding="utf-8")
        js = Path(td) / "run.js"
        js.write_text(JS, encoding="utf-8")
        out = subprocess.run(["node", str(js), str(ROOT / "web" / "engine.js"), str(cj), json.dumps(PV_GRID)],
                             capture_output=True, text=True, check=True)
    jsres = json.loads(out.stdout)
    bad = 0
    from rakennushaku import export, weather  # noqa: PLC0415

    pyres = model.run(appmod._prepare(json.loads(json.dumps(CASES["pv_export"]))))
    pycsv = export.oma_kulutusdata_csv(pyres, [40.0 + (i % 24) for i in range(HOURS)])
    # Column G (temperature, 1 decimal) may differ by 0,1 at exact .x5 values: Python and JavaScript round
    # binary floats differently. That predates the PV column and is reported, not failed.
    rows_py = [r.split(";") for r in pycsv.split("\r\n")]
    rows_js = [r.split(";") for r in jsres["__csv"].split("\r\n")]
    drop_g = lambda r: r[:6] + r[7:]  # noqa: E731
    ok_csv = len(rows_py) == len(rows_js) and all(drop_g(a) == drop_g(b) for a, b in zip(rows_py, rows_js))
    g_diff = sum(a[6:7] != b[6:7] for a, b in zip(rows_py, rows_js))
    dpv = max(abs(weather.pv_yield_kwh_per_kwp(g, t) - j) for (g, t), j in zip(PV_GRID, jsres["__pv"]))
    ok_pv = dpv < 1e-12
    bad += (not ok_csv) + (not ok_pv)
    print(f"{'OK  ' if ok_csv else 'DIFF'} CSV-vienti (sarakkeet A–F ja H–I, aurinkosähkö H) {'samat' if ok_csv else 'eroavat'}; "
          f"sarakkeen G pyöristys eroaa {g_diff} rivillä (±0,1 °C)")
    print(f"{'OK  ' if ok_pv else 'DIFF'} aurinkosähkön tuottomalli max|Δ| {dpv:.1e}")
    for name, proj in CASES.items():
        py = model.run(appmod._prepare(json.loads(json.dumps(proj))))
        j = jsres[name]
        dh = max(abs(a - b) for a, b in zip(py["heat"], j["heat"]))
        de = max(abs(a - b) for a, b in zip(py["electricity"], j["electricity"]))
        reps = []
        for g in ("circuits", "meters"):
            for rp, rj in zip(py["calibration"][g], j["calibration"][g]):
                for key in ("annual_kwh", "peak_kw", "known_kwh", "hours_over_capacity", "cv_rmse", "warning", "note", "heating_el_kwh", "kind"):
                    if rp.get(key) != rj.get(key):
                        reps.append(f"{g}.{key}: py={rp.get(key)!r} js={rj.get(key)!r}")
        bb = [(x["id"], x["heat_kwh"], x["electricity_kwh"]) for x in py["buildings"]]
        bj = [(x["id"], x["heat_kwh"], x["electricity_kwh"]) for x in j["buildings"]]
        if py["totals"].get("heating_el_kwh") != j["totals"].get("heating_el_kwh"):
            reps.append(f"totals.heating_el_kwh: py={py['totals'].get('heating_el_kwh')} js={j['totals'].get('heating_el_kwh')}")
        ok = dh < 2e-3 and de < 2e-3 and not reps and bb == bj
        bad += not ok
        print(f"{'OK  ' if ok else 'DIFF'} {name:20s} heat {py['totals']['heat_kwh']:>9.0f} el {py['totals']['electricity_kwh']:>8.0f}"
              f" hel {py['totals'].get('heating_el_kwh', 0):>8.0f}  max|Δ| {dh:.4f}/{de:.4f}" + ("" if ok else f"\n     {reps} {bb if bb != bj else ''} {bj if bb != bj else ''}"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
