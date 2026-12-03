"""CPU/GPU データベースを作る。

出典の区分 (src):
  official   : メーカー公式ページ(Intel ARK / AMD公式)をそのまま取り込んだデータ由来
  thirdparty : 第三者のデータベース由来 (TechPowerUp / ARKの二次コピー)
  estimated  : 値が欠けているため、近い構成の製品の値で代用 (推定)
アプリ側では official 以外を斜体で表示する。
"""
import csv
import json
import pickle
import re
import statistics
from datetime import date

S = "/home/claude/src/"
OUT = "/home/claude/out/"


def read_csv(path):
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        return list(csv.DictReader(f))


def num(s):
    """'4.9 GHz' / 'Up to 4.9 GHz' / '65 W' / '170W' などから最初の数値を取り出す。"""
    if s is None:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", str(s).replace(",", ""))
    return float(m.group(1)) if m else None


def ghz(s):
    """GHz に直す。MHz 表記ならGHzへ。"""
    if not s:
        return None
    v = num(s)
    if v is None:
        return None
    if "mhz" in str(s).lower():
        v = v / 1000.0
    return round(v, 2)


def year_of(s):
    s = (s or "").strip()
    if not s:
        return None
    m = re.search(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", s)
    if m:
        return int(m.group(1))
    m = re.search(r"Q\d'?(\d\d)$", s) or re.search(r"\d?Q(\d\d)$", s) or re.search(r"/(\d\d)$", s)
    if m:
        return 2000 + int(m.group(1))
    return None


def clean_name(s):
    s = re.sub(r"[®™℠​‌‍﻿]", "", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def keyof(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


# ------------------------------------------------------------------ Intel
def intel_name_from_felix(r):
    n = clean_name(r["CpuName"])
    n = re.sub(r"^Intel\s+", "", n)
    n = re.sub(r"\s+Processors?\b", "", n)
    return n.strip()


INTEL_BRANDS = re.compile(r"^(Core|Pentium|Celeron|Atom)\b", re.I)


def guess_segment_intel(name):
    n = name
    if re.search(r"(U|Y|H|HQ|HK|HX|M|MQ|QM|XM|UM|LM|UE|G\d|GRE|P|E|L|LE)$", n) and re.search(r"\d", n):
        # P / E / L 等は曖昧なので、明確な末尾のみ Mobile とする
        if re.search(r"(U|Y|H|HQ|HK|HX|M|MQ|QM|XM|UM|LM|UE|G\d)$", n):
            return "Mobile"
    return ""


def build_intel():
    rows = {}

    # 1) felixsteinke (ARK直接スクレイプ・2026年11月更新) → official
    for r in read_csv(S + "felixsteinke_cpu-spec-dataset/dataset/intel-cpus.csv"):
        coll = clean_name(r.get("Product Collection", ""))
        if not re.search(r"Core|Pentium|Celeron|Atom", coll):
            continue
        if re.search(r"Xeon|Itanium|Quark", coll):
            continue
        name = intel_name_from_felix(r)
        if not INTEL_BRANDS.match(name):
            continue
        seg = r.get("Vertical Segment", "")
        year = year_of(r.get("Launch Date", ""))
        if not year or year < 2008 or year > 2027:
            continue
        if seg and seg not in ("Desktop", "Mobile", "Embedded"):
            continue
        tdp = num(r.get("Processor Base Power")) or num(r.get("TDP"))
        mtp = num(r.get("Maximum Turbo Power"))
        note = ""
        if not tdp:
            # cTDP(構成可能TDP)しか公表されていない製品は、ARKに載っている cTDP-up を採用する(公式値)
            up, down = num(r.get("Configurable TDP-up")), num(r.get("Configurable TDP-down"))
            if up:
                tdp = up
                note = f"cTDP {int(down)}-{int(up)}W (上限を採用)" if down else f"cTDP上限 {int(up)}W"
        cores = num(r.get("Total Cores"))
        threads = num(r.get("Total Threads"))
        pc = num(r.get("# of Performance-cores"))
        ec = num(r.get("# of Efficient-cores"))
        lpe = num(r.get("# of Low Power Efficient-cores"))
        base = ghz(r.get("Processor Base Frequency")) or ghz(r.get("Performance-core Base Frequency"))
        turbo = ghz(r.get("Max Turbo Frequency")) or ghz(r.get("Intel® Turbo Boost Technology 2.0 Frequency‡"))
        rows[keyof(name)] = dict(
            vendor="Intel", family=coll, model=name, segment=seg, year=year,
            cores=int(cores) if cores else None, threads=int(threads) if threads else None,
            pcores=int(pc) if pc else None, ecores=int((ec or 0) + (lpe or 0)) if (ec or lpe) else None,
            base_ghz=base, boost_ghz=turbo, tdp_w=tdp, max_power_w=mtp,
            src="official" if tdp else "estimated", note=note,
            codename=clean_name(r.get("Code Name", "")).replace("Products formerly ", ""),
        )

    # 2) toUpperCase78 (ARKの二次コピー) → felix に無い製品だけ補う (thirdparty)
    files = [
        "intel_core_processors_v1_8.csv", "Intel_Core_Ultra_Processors_v1_10.csv",
        "Intel_Atom_Processors_v1_9.csv", "Intel_Celeron_Processors_v1_9.csv",
        "Intel_Pentium_Processors_v1_9.csv",
    ]
    for fn in files:
        for r in read_csv(S + "toUpperCase78_intel-processors/" + fn):
            name = clean_name(r["Product"])
            if not INTEL_BRANDS.match(name):
                continue
            year = year_of(r.get("Release Date", ""))
            if not year or year < 2008 or year > 2027:
                continue
            seg = r.get("Vertical Segment") or guess_segment_intel(name)
            if seg and seg not in ("Desktop", "Mobile", "Embedded", ""):
                continue
            k = keyof(name)
            if k in rows:
                continue
            tdp = num(r.get("TDP(W)"))
            rows[k] = dict(
                vendor="Intel", family=fn.split("_")[1].title() if "Core_Ultra" not in fn else "Core Ultra",
                model=name, segment=seg, year=year,
                cores=int(num(r["Cores"])) if num(r.get("Cores")) else None,
                threads=int(num(r["Threads"])) if num(r.get("Threads")) else None,
                pcores=None, ecores=None,
                base_ghz=num(r.get("Base Freq.(GHz)")), boost_ghz=num(r.get("Max. Turbo Freq.(GHz)")),
                tdp_w=tdp, max_power_w=None,
                src="thirdparty" if tdp else "estimated",
                note="ARK二次コピー由来" + (" / 2022年以降の携帯向けはTDPが最大ターボ電力の可能性あり" if year >= 2022 and seg != "Desktop" else ""),
                codename=clean_name(r.get("Code Name", "")),
            )
    return list(rows.values())


# ------------------------------------------------------------------ AMD
def build_amd():
    out = []
    seen = set()
    for r in read_csv(S + "felixsteinke_cpu-spec-dataset/dataset/amd-cpus.csv"):
        fam = r["Family"].strip()
        if not fam or "PRO" in fam or "Threadripper PRO" in fam:
            continue
        name = clean_name(r["Name"])
        name = re.sub(r"^AMD\s+", "", name)
        if fam not in name and fam != "AMD":
            if not re.match(r"(Ryzen|Athlon|Phenom|FX|Sempron|A\d|E\d)", name):
                name = f"{fam} {name}"
        form = r["Form Factor"]
        seg = "Mobile" if "Laptops" in form and "Desktops" not in form else (
            "Desktop" if "Laptops" not in form else "Desktop/Mobile")
        if "Handheld" in form:
            seg = "Handheld"
        k = keyof(name + seg)
        if k in seen:
            continue
        seen.add(k)
        tdp = num(r["Default TDP"])
        ctdp = r["AMD Configurable TDP (cTDP)"].strip()
        cores = num(r["# of CPU Cores"])
        ctdp_note = f"cTDP {ctdp}" if ctdp else ""
        if not tdp and ctdp:
            # 既定TDPが載っていない製品は、公式ページの cTDP の上限を採用する
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", ctdp)]
            if nums:
                tdp = max(nums)
                ctdp_note = f"既定TDP不明。cTDP {ctdp} の上限を採用"
        out.append(dict(
            vendor="AMD", family=fam, model=name, segment=seg, year=year_of(r["Launch Date"]),
            cores=int(cores) if cores else None,
            threads=int(num(r["# of Threads"])) if num(r["# of Threads"]) else None,
            pcores=None, ecores=None,
            base_ghz=ghz(r["Base Clock"]), boost_ghz=ghz(r["Max. Boost Clock"]),
            tdp_w=tdp, max_power_w=None,
            src="official" if tdp else "estimated",
            note=ctdp_note,
            codename=clean_name(r.get("Former Codename", "")),
        ))
    return out


# ------------------------------------------------------------------ 推定 (欠損TDP)
def suffix(model):
    """型番の数字のあとに付く英字 (例: i9-11900H → 'H', Ryzen 5 3600X → 'X', FX-8800P → 'P')。"""
    first = model.split(" with ")[0]
    m = re.search(r"\d([A-Za-z]{1,3})$", first.strip())
    return m.group(1).upper() if m else ""


def fill_cpu_estimates(cpus):
    pool = [c for c in cpus if c["tdp_w"]]
    for c in cpus:
        if c["tdp_w"]:
            continue
        seg_ok = lambda p: (not c["segment"] or p["segment"] == c["segment"])
        # 1) 同じコードネーム(同世代)・同じ用途 → 2) 同じ系列・同じ用途 → 3) 同じメーカー・同じ用途
        cands = [p for p in pool if p["vendor"] == c["vendor"] and c.get("codename")
                 and p.get("codename") == c["codename"] and seg_ok(p)]
        if not cands:
            cands = [p for p in pool if p["vendor"] == c["vendor"] and p["family"] == c["family"] and seg_ok(p)]
        if not cands:
            cands = [p for p in pool if p["vendor"] == c["vendor"] and
                     (not c["segment"] or p["segment"] == c["segment"])]
        if not cands or not c["cores"]:
            continue
        # 末尾の英字(K/U/H/P など)が同じ製品を優先する (デスクトップ用の値を携帯用に当てない)
        same = [p for p in cands if suffix(p["model"]) == suffix(c["model"])]
        if same:
            cands = same

        def score(p):
            return (abs((p["cores"] or 0) - c["cores"]) * 3 +
                    abs((p["boost_ghz"] or p["base_ghz"] or 0) - (c["boost_ghz"] or c["base_ghz"] or 0)) * 2)
        best = min(cands, key=score)
        # 携帯向け(P/M/U/H/Y等)なのに近い製品が別の種別なら、的外れな代用になるので載せない
        if suffix(c["model"]) in ("P", "M", "U", "H", "HQ", "HK", "HX", "Y", "MQ", "QM", "XM") \
                and suffix(best["model"]) != suffix(c["model"]):
            c["drop"] = True
            continue
        c["tdp_w"] = best["tdp_w"]
        c["src"] = "estimated"
        c["note"] = (c["note"] + " " if c["note"] else "") + f"TDP不明のため {best['model']} の値で代用"


# ------------------------------------------------------------------ GPU
GPU_BAD = re.compile(
    r"Quadro|Tesla|Instinct|FirePro|Radeon Pro|RTX A\d|RTX PRO|Mobile|Mobility|Max-Q|Laptop|\dM\b|\bM$"
    r"|Embedded|GRID|\bCMP\b|\bL4\b|L40|Switch|Tegra|H100|H200|B200|Jetson|MI\d|Pro W|Pro V|Flex|Data Center"
    r"|Server|Xbox|PlayStation|PS\d|Steam Deck|Cloud|Console|IGP|\bA\d{3}\b(?<!Arc A\d{3})|Mac Edition|nForce|Vega Frontier"
    r"|\bM\d{3}[A-Z]?\b|\d{4}A\b|GeForce 6\d{3}|HD 5770 X2",
    re.I,
)


def build_gpu():
    class SafeUnpickler(pickle.Unpickler):
        """datetime.date 以外のクラス・関数の読み込みを一切許可しない (任意コード実行の防止)。"""

        def find_class(self, module, name):
            if module == "datetime" and name == "date":
                return date
            raise pickle.UnpicklingError(f"許可されていない参照: {module}.{name}")

    with open(S + "dbgpu_pkg/x/dbgpu-2025.12/src/dbgpu/data.pkl", "rb") as fp:
        data = SafeUnpickler(fp).load()
    gpus = []
    seen = set()
    for g in data:
        rd = g["release_date"]
        if not rd or rd.year < 2008:
            continue
        if g["manufacturer"] not in ("NVIDIA", "AMD", "Intel", "ATI"):
            continue
        n = g["name"]
        if not re.search(r"GeForce|Radeon|Arc", n):
            continue
        if GPU_BAD.search(n):
            continue
        if g["bus_interface"] and g["bus_interface"].upper().startswith("IGP"):
            continue
        vendor = "AMD" if g["manufacturer"] in ("AMD", "ATI") else g["manufacturer"]
        key = (vendor, n, rd.year, g["memory_size_gb"])
        if key in seen:
            continue
        seen.add(key)
        gpus.append(dict(
            vendor=vendor, model=n, arch=g["architecture"] or "", gen=g["generation"] or "",
            year=rd.year, vram_gb=g["memory_size_gb"], mem_type=g["memory_type"] or "",
            boost_mhz=g["boost_clock_mhz"], base_mhz=g["base_clock_mhz"],
            tdp_w=g["thermal_design_power_w"], shaders=g["shading_units"] or 0,
            src="thirdparty" if g["thermal_design_power_w"] else "estimated",
            note="TechPowerUp由来", url=g["tpu_url"] or "",
        ))
    return gpus


def fill_gpu_estimates(gpus):
    pool = [g for g in gpus if g["tdp_w"]]
    for g in gpus:
        if g["tdp_w"]:
            continue
        cands = [p for p in pool if p["vendor"] == g["vendor"] and p["arch"] == g["arch"]] or \
                [p for p in pool if p["vendor"] == g["vendor"] and p["gen"] == g["gen"]]
        if not cands or not g["shaders"]:
            continue
        best = min(cands, key=lambda p: abs((p["shaders"] or 1) - g["shaders"]) / max(g["shaders"], 1))
        g["tdp_w"] = best["tdp_w"]
        g["src"] = "estimated"
        g["note"] = f"TDP不明のため {best['model']} の値で代用"


# ------------------------------------------------------------------ ARM (手入力)
# コア数・周波数は Qualcomm公式ページ / Notebookcheck を確認した値。
# QualcommもAppleも消費電力(TDP)は公表していないため、TDPはすべて推定(estimated)扱い。
def build_arm():
    q_note = "TDPはQualcomm非公表。同等クラス(28W級)のノートPC用CPUの値で代用した推定"
    qc = [
        # model, cores, base(all-core max GHz), boost, year, tdp
        ("Snapdragon X Elite X1E-84-100", 12, 3.8, 4.2, 2024),
        ("Snapdragon X Elite X1E-80-100", 12, 3.4, 4.0, 2024),
        ("Snapdragon X Elite X1E-78-100", 12, 3.4, 3.4, 2024),
        ("Snapdragon X Plus X1P-66-100", 10, 3.4, 4.0, 2024),
        ("Snapdragon X Plus X1P-64-100", 10, 3.4, 3.4, 2024),
        ("Snapdragon X Plus X1P-46-100", 8, 3.4, 4.0, 2024),
        ("Snapdragon X Plus X1P-42-100", 8, 3.2, 3.4, 2024),
        ("Snapdragon X X1-26-100", 8, 3.0, 3.0, 2024),
    ]
    out = [dict(vendor="Qualcomm", family="Snapdragon X (ARM)", model=m, segment="Mobile", year=y,
                cores=c, threads=c, pcores=None, ecores=None, base_ghz=b, boost_ghz=t,
                tdp_w=28.0, max_power_w=None, src="estimated", note=q_note, codename="Oryon")
           for m, c, b, t, y in qc]
    a_note = "TDPはApple非公表。Notebookcheckの推定値"
    apple = [
        ("Apple M4 (10コア)", 10, 4, 6, 2.9, 4.46, 7.0),
        ("Apple M4 Pro (14コア)", 14, 10, 4, 2.6, 4.5, 40.0),
        ("Apple M4 Max (16コア)", 16, 12, 4, 2.6, 4.5, 90.0),
    ]
    out += [dict(vendor="Apple", family="Apple M4 (ARM / Macのみ)", model=m, segment="Mobile/Mac", year=2024,
                 cores=c, threads=c, pcores=p, ecores=e, base_ghz=b, boost_ghz=t, tdp_w=w, max_power_w=None,
                 src="estimated", note=a_note + " (Windowsアプリは動きません)", codename="")
            for m, c, p, e, b, t, w in apple]
    return out


def export(cpus, gpus):
    cf = ["vendor", "family", "model", "segment", "year", "cores", "threads", "pcores", "ecores",
          "base_ghz", "boost_ghz", "tdp_w", "max_power_w", "src", "note"]
    gf = ["vendor", "model", "arch", "year", "vram_gb", "mem_type", "boost_mhz", "tdp_w", "src", "note"]
    for name, rows, fields in (("cpus", cpus, cf), ("gpus", gpus, gf)):
        with open(OUT + name + ".csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(fields)
            for r in rows:
                w.writerow([r.get(k) if r.get(k) is not None else "" for k in fields])
    with open(OUT + "parts_data.py", "w", encoding="utf-8") as f:
        f.write("# 自動生成: tools/build_db.py\n# src: official=メーカー公式由来 / thirdparty=第三者DB由来 / estimated=推定(近い製品で代用)\n")
        f.write(f"CPU_FIELDS = {cf!r}\n")
        f.write("CPUS = [\n")
        for r in cpus:
            f.write("    " + repr(tuple(r.get(k) for k in cf)) + ",\n")
        f.write("]\n")
        f.write(f"GPU_FIELDS = {gf!r}\n")
        f.write("GPUS = [\n")
        for r in gpus:
            f.write("    " + repr(tuple(r.get(k) for k in gf)) + ",\n")
        f.write("]\n")


if __name__ == "__main__":
    intel = build_intel()
    amd = build_amd()
    cpus = intel + amd
    fill_cpu_estimates(cpus)
    cpus = [c for c in cpus if not c.get("drop") and c["tdp_w"]]
    cpus += build_arm()
    cpus.sort(key=lambda c: (c["vendor"], c["year"] or 0, c["model"]))
    gpus = build_gpu()
    fill_gpu_estimates(gpus)

    import os
    os.makedirs(OUT, exist_ok=True)
    gpus.sort(key=lambda g: (g["vendor"], g["year"], g["model"]))
    json.dump(cpus, open(OUT + "cpus_raw.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    json.dump(gpus, open(OUT + "gpus_raw.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    export(cpus, gpus)

    from collections import Counter
    print("CPU:", len(cpus), Counter((c["vendor"], c["src"]) for c in cpus))
    print("CPU TDP欠損(残):", sum(1 for c in cpus if not c["tdp_w"]))
    print("CPU年別:", sorted(Counter(c["year"] for c in cpus).items(), key=lambda x: (x[0] is None, x[0])))
    print("GPU:", len(gpus), Counter((g["vendor"], g["src"]) for g in gpus))
    print("GPU TDP欠損(残):", sum(1 for g in gpus if not g["tdp_w"]))
