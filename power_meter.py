"""
だいたい消費電力メーター (Windows向け)  v2

- CPU / GPU を一覧から選ぶと、その製品のTDPをもとに、使用率に応じた消費電力を「推定」します。
- 一覧の値は 公式=通常の字 / 第三者DB・推定=斜体 で区別して表示します。
- 追加ソフトが入っていれば、可能な部分は実測値に切り替わります (任意)。
    * LibreHardwareMonitor を管理者権限で起動 → CPUパッケージ電力
    * NVIDIA GPU は nvidia-smi → GPU電力
- 壁コンセントの本当の消費電力ではなく、あくまで目安です。
必要なもの: Python 3.9+ と  pip install psutil
"""
import csv
import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import font as tkfont
from tkinter import messagebox, ttk

try:
    import psutil
except ImportError:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror(
        "ライブラリがありません",
        "コマンドプロンプトで次を実行してから、もう一度起動してください。\n\npip install psutil",
    )
    sys.exit(1)

import parts_data

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".power_meter.json")
FONT = "Meiryo UI"
HISTORY_LEN = 120
NO_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SRC_LABEL = {"official": "公式", "thirdparty": "第三者DB", "estimated": "推定"}

# (キー, 表示名, 初期値)  ※部品を選ぶと CPU/GPU の欄は自動で入ります
FIELDS = [
    ("cpu_max", "CPUの高負荷時の消費電力 (W)", 65.0),
    ("cpu_idle", "CPUのアイドル時 (W)", 8.0),
    ("gpu_max", "GPUの高負荷時の消費電力 (W)", 0.0),
    ("gpu_idle", "GPUのアイドル時 (W)", 0.0),
    ("base", "その他の固定分: マザボ/SSD/ファン等 (W)", 30.0),
    ("eff", "電源ユニットの効率 (%)", 85.0),
    ("price", "電気代の単価 (円/kWh = 1000Wを1時間使った料金)", 31.0),
]
DEFAULTS = {k: v for k, _, v in FIELDS}
DEFAULTS.update({"cpu_key": "", "gpu_key": "", "gpu_mode": "none", "log_on": 0.0})  # gpu_mode: none / igpu / dgpu


# ------------------------------------------------------------------ データ
def load_parts():
    cpus = [dict(zip(parts_data.CPU_FIELDS, r)) for r in parts_data.CPUS]
    gpus = [dict(zip(parts_data.GPU_FIELDS, r)) for r in parts_data.GPUS]
    for c in cpus:
        c["key"] = f'{c["vendor"]}|{c["model"]}|{c["segment"]}'
    for g in gpus:
        g["key"] = f'{g["vendor"]}|{g["model"]}|{g["year"]}|{g["vram_gb"]}'
    return cpus, gpus


def fmt_ghz(base, boost):
    if base and boost and base != boost:
        return f"{base:g}-{boost:g} GHz"
    v = boost or base
    return f"{v:g} GHz" if v else "—"


def fmt_cores(c):
    if not c.get("cores"):
        return "—"
    s = f'{c["cores"]}C'
    if c.get("threads"):
        s += f'/{c["threads"]}T'
    if c.get("pcores") and c.get("ecores"):
        s += f' (P{c["pcores"]}+E{c["ecores"]})'
    return s


def fmt_vram(g):
    v = g.get("vram_gb")
    if not v:
        return "—"
    return f"{v:g} GB" if v >= 1 else f"{int(v * 1024)} MB"


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        s = dict(DEFAULTS)
        for k in DEFAULTS:
            if k in data:
                s[k] = data[k] if isinstance(DEFAULTS[k], str) else float(data[k])
        return s
    except Exception:
        return dict(DEFAULTS)


def save_settings(s):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ------------------------------------------------------------------ 電力の計算
def lerp_watts(load_pct, idle_w, max_w):
    """使用率(%)から、アイドル〜最大の間を直線で結んで推定する。"""
    load = max(0.0, min(100.0, load_pct)) / 100.0
    return idle_w + (max_w - idle_w) * load


def wall_watts(dc_w, eff_pct):
    """DC側の合計を電源効率で割って、コンセント側の目安に直す。"""
    eff = max(0.5, min(1.0, eff_pct / 100.0))
    return dc_w / eff


def guess_idle(tdp_w, lo=2.0, hi=15.0):
    """アイドル電力はデータが無いので TDP の約10% (2〜15W) と仮置きする。"""
    return round(max(lo, min(hi, tdp_w * 0.10)), 1)


LOG_PATH = os.path.join(os.path.expanduser("~"), "power_log.csv")
LOG_HEADER = ["時間帯(開始)", "平均消費電力(W)", "最大(W)", "平均CPU使用率(%)", "測定秒数", "この時間の電力量(kWh)", "方式"]


class HourlyLog:
    """1秒ごとの値を1時間ぶんまとめて、1時間に1行だけCSVに追記する。
    1年で約8,760行(約0.6MB)なので、何年使ってもファイルは大きくならない。"""

    def __init__(self, path=LOG_PATH):
        self.path = path
        self.hour = None
        self._clear()

    def _clear(self):
        self.sum_w = self.max_w = self.sum_cpu = self.kwh = self.secs = 0.0
        self.n = 0
        self.mode = ""

    def add(self, w, cpu_pct, dt, mode):
        h = time.strftime("%Y-%m-%d %H:00")
        if self.hour is None:
            self.hour = h
        elif h != self.hour:  # 時刻が次の時間帯に入ったら、前の1時間を書き出す
            self.flush()
            self.hour = h
        self.sum_w += w
        self.max_w = max(self.max_w, w)
        self.sum_cpu += cpu_pct
        self.kwh += w * dt / 3_600_000.0
        self.secs += dt
        self.n += 1
        self.mode = mode

    def flush(self):
        """たまっている分を1行書き出す(アプリ終了時は、途中の時間帯も測定秒数つきで書く)。"""
        if self.n == 0:
            return
        new_file = not os.path.exists(self.path)
        try:
            with open(self.path, "a", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(LOG_HEADER)
                w.writerow([self.hour, f"{self.sum_w / self.n:.1f}", f"{self.max_w:.1f}",
                            f"{self.sum_cpu / self.n:.0f}", f"{self.secs:.0f}", f"{self.kwh:.5f}", self.mode])
        except OSError:
            pass  # 書けなくてもアプリは止めない
        self._clear()


def unit_price(total_yen, kwh):
    """請求書の「電気代(円)」÷「使用量(kWh)」で、1kWhあたりの単価(円)を求める。入力が不正なら None。"""
    try:
        if total_yen > 0 and kwh > 0:
            return total_yen / kwh
    except TypeError:
        pass
    return None


def parse_number(text):
    """'8,500' / '８５００' / '320.5' のような入力を数値にする。読めなければ None。"""
    t = str(text).strip().replace(",", "").replace("，", "").replace("円", "").replace("kWh", "").replace("kwh", "")
    t = t.translate(str.maketrans("０１２３４５６７８９．", "0123456789."))
    try:
        return float(t)
    except ValueError:
        return None


def cost_yen(watts, hours, price_per_kwh):
    """watts のまま hours 時間使ったときの電気代(円)。単価は 1kWh あたりの円。"""
    return watts / 1000.0 * hours * price_per_kwh


def unit_price(monthly_kwh, monthly_yen):
    """毎月の使用量(kWh)と電気代(円)から、1kWhあたりの平均単価(円)を出す。"""
    if monthly_kwh <= 0 or monthly_yen <= 0:
        raise ValueError("使用量と電気代は、0より大きい数字を入れてください")
    return monthly_yen / monthly_kwh


# ------------------------------------------------------------------ 実測の読み取り (任意)
def read_lhm_cpu_power():
    """LibreHardwareMonitor が動いていれば CPU Package の電力(W)を返す。無ければ None。"""
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance -Namespace root/LibreHardwareMonitor -ClassName Sensor "
        "-ErrorAction Stop | Where-Object { $_.SensorType -eq 'Power' } "
        "| Select-Object Name,Value | ConvertTo-Json",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=6, creationflags=NO_FLAGS)
        if out.returncode != 0 or not out.stdout.strip():
            return None
        data = json.loads(out.stdout)
        if isinstance(data, dict):
            data = [data]
        for d in data:
            if "Package" in str(d.get("Name", "")) and d.get("Value") is not None:
                return float(d["Value"])
    except Exception:
        return None
    return None


def read_nvidia_power():
    """NVIDIA GPU の消費電力(W)。nvidia-smi が無ければ None。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=NO_FLAGS)
        if out.returncode != 0:
            return None
        return float(out.stdout.strip().splitlines()[0])
    except Exception:
        return None


def read_gpu_util():
    """Windows標準のカウンターから GPU(3D) 使用率(%)。取れなければ None。"""
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "$s=(Get-Counter '\\GPU Engine(*engtype_3D*)\\Utilization Percentage' -ErrorAction SilentlyContinue)"
        ".CounterSamples | Measure-Object CookedValue -Sum; if($s.Sum -ne $null){[math]::Round($s.Sum,1)}",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=8, creationflags=NO_FLAGS)
        txt = out.stdout.strip()
        return min(100.0, float(txt)) if txt else None
    except Exception:
        return None


# ------------------------------------------------------------------ 部品選択ダイアログ
class PartPicker(tk.Toplevel):
    def __init__(self, master, kind, rows, ital_font, on_pick):
        super().__init__(master)
        self.kind, self.rows, self.on_pick = kind, rows, on_pick
        self.title("CPUを選ぶ" if kind == "cpu" else "GPU(グラフィックスカード)を選ぶ")
        self.geometry("900x560")
        self.transient(master)

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Label(bar, text="メーカー").pack(side="left")
        vendors = ["すべて"] + sorted({r["vendor"] for r in rows})
        self.vendor = tk.StringVar(value="すべて")
        cb = ttk.Combobox(bar, textvariable=self.vendor, values=vendors, width=10, state="readonly")
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        ttk.Label(bar, text="検索").pack(side="left", padx=(10, 0))
        self.query = tk.StringVar()
        ent = ttk.Entry(bar, textvariable=self.query, width=24)
        ent.pack(side="left", padx=4)
        ent.bind("<KeyRelease>", lambda e: self.refresh())
        self.desk = tk.BooleanVar(value=False)
        if kind == "cpu":
            ttk.Checkbutton(bar, text="デスクトップ向けのみ", variable=self.desk,
                            command=self.refresh).pack(side="left", padx=10)
        ent.focus_set()

        if kind == "cpu":
            cols = [("model", "モデル", 290), ("year", "年", 50), ("cores", "コア/スレッド", 130),
                    ("ghz", "周波数", 110), ("tdp", "TDP", 60), ("src", "出典", 70)]
        else:
            cols = [("model", "モデル", 290), ("year", "年", 50), ("vram", "VRAM", 80),
                    ("mem", "メモリ種別", 90), ("tdp", "消費電力", 70), ("src", "出典", 80)]
        self.tree = ttk.Treeview(self, columns=[c[0] for c in cols], show="headings", height=18)
        for key, label, w in cols:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=w, anchor="w" if key == "model" else "center")
        self.tree.tag_configure("unofficial", font=ital_font, foreground="#555555")
        sb = ttk.Scrollbar(self, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=4)
        sb.pack(side="left", fill="y", pady=4)
        self.tree.bind("<Double-1>", lambda e: self.choose())

        side = ttk.Frame(self)
        side.pack(side="bottom", fill="x", padx=8, pady=6)
        self.info = ttk.Label(side, text="※ 斜体は公式でない値（第三者DBの値、または近い製品で代用した推定）です。",
                              font=(FONT, 8), foreground="#555", wraplength=860, justify="left")
        self.info.pack(anchor="w")
        btn = ttk.Frame(side)
        btn.pack(anchor="e", pady=4)
        ttk.Button(btn, text="これにする", command=self.choose).pack(side="left", padx=4)
        ttk.Button(btn, text="キャンセル", command=self.destroy).pack(side="left")
        self.tree.bind("<<TreeviewSelect>>", self.show_note)
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        q = self.query.get().strip().lower()
        v = self.vendor.get()
        self.shown = {}
        for r in self.rows:
            if v != "すべて" and r["vendor"] != v:
                continue
            if self.kind == "cpu" and self.desk.get() and not str(r["segment"]).startswith("Desktop"):
                continue
            if q and q not in r["model"].lower():
                continue
            if self.kind == "cpu":
                vals = (r["model"], r["year"] or "—", fmt_cores(r), fmt_ghz(r["base_ghz"], r["boost_ghz"]),
                        f'{r["tdp_w"]:g} W', SRC_LABEL[r["src"]])
            else:
                vals = (r["model"], r["year"], fmt_vram(r), r["mem_type"] or "—",
                        f'{r["tdp_w"]:g} W', SRC_LABEL[r["src"]])
            tags = ("unofficial",) if r["src"] != "official" else ()
            iid = self.tree.insert("", "end", values=vals, tags=tags)
            self.shown[iid] = r
            if len(self.shown) >= 1500:
                break

    def show_note(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self.shown[sel[0]]
        note = r.get("note") or ""
        extra = f"  【{SRC_LABEL[r['src']]}】{note}" if (note or r["src"] != "official") else ""
        self.info.config(text="※ 斜体は公式でない値（第三者DBの値、または近い製品で代用した推定）です。" + extra)

    def choose(self):
        sel = self.tree.selection()
        if not sel:
            return
        self.on_pick(self.shown[sel[0]])
        self.destroy()


# ------------------------------------------------------------------ 単価の計算ダイアログ
class PriceCalc(tk.Toplevel):
    """検針票の「使用量」と「電気代」を入れると、1kWhあたりの単価を計算する。"""

    def __init__(self, master, on_use):
        super().__init__(master)
        self.on_use = on_use
        self.result = None
        self.title("電気代の単価を計算")
        self.resizable(False, False)
        self.transient(master)

        body = ttk.Frame(self)
        body.pack(padx=14, pady=10)
        ttk.Label(body, text="毎月の消費電力(使用量)は、どのくらいですか？").grid(row=0, column=0, columnspan=2, sticky="w")
        self.kwh = tk.StringVar()
        ttk.Entry(body, textvariable=self.kwh, width=10).grid(row=1, column=0, sticky="w", pady=(2, 8))
        ttk.Label(body, text="kWh　（検針票の「使用量」。例: 300）").grid(row=1, column=1, sticky="w", padx=6)

        ttk.Label(body, text="電気代は、いくらですか？").grid(row=2, column=0, columnspan=2, sticky="w")
        self.yen = tk.StringVar()
        ttk.Entry(body, textvariable=self.yen, width=10).grid(row=3, column=0, sticky="w", pady=(2, 8))
        ttk.Label(body, text="円　（その月の請求額。例: 9300）").grid(row=3, column=1, sticky="w", padx=6)

        self.out = ttk.Label(body, text="→ 数字を入れると、1kWhあたりの単価が出ます", font=(FONT, 11, "bold"))
        self.out.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(body, text="※ 基本料金や燃料費調整額なども含めた平均の単価になります。",
                  font=(FONT, 8), foreground="#555").grid(row=5, column=0, columnspan=2, sticky="w")

        btn = ttk.Frame(self)
        btn.pack(anchor="e", padx=14, pady=(0, 10))
        ttk.Button(btn, text="この単価を使う", command=self.use).pack(side="left", padx=4)
        ttk.Button(btn, text="キャンセル", command=self.destroy).pack(side="left")
        for var in (self.kwh, self.yen):
            var.trace_add("write", lambda *_: self.update_result())

    def update_result(self):
        try:
            self.result = unit_price(float(self.kwh.get().replace(",", "")), float(self.yen.get().replace(",", "")))
            self.out.config(text=f"→ 1kWhあたり 約 {self.result:.2f} 円")
        except ValueError:
            self.result = None
            self.out.config(text="→ 数字を入れると、1kWhあたりの単価が出ます")

    def use(self):
        if self.result is None:
            messagebox.showerror("入力エラー", "使用量(kWh)と電気代(円)を、0より大きい数字で入れてください。")
            return
        self.on_use(self.result)
        self.destroy()


# ------------------------------------------------------------------ 電気代の単価を計算するダイアログ
class PriceCalc(tk.Toplevel):
    """請求書の「使用量(kWh)」と「電気代(円)」を入れると、単価(円/kWh)を自動で計算する。"""

    def __init__(self, master, on_apply):
        super().__init__(master)
        self.on_apply = on_apply
        self.title("電気代の単価を計算する")
        self.resizable(False, False)
        self.transient(master)

        ttk.Label(self, text="電気代の請求書（または検針票・アプリ）を見て、1か月ぶんの数字を入れてください。",
                  font=(FONT, 9), wraplength=420, justify="left").grid(row=0, column=0, columnspan=3,
                                                                        padx=10, pady=(10, 6), sticky="w")
        ttk.Label(self, text="毎月の消費電力量は？").grid(row=1, column=0, padx=10, pady=4, sticky="w")
        self.kwh = tk.StringVar()
        e1 = ttk.Entry(self, textvariable=self.kwh, width=12)
        e1.grid(row=1, column=1, pady=4)
        ttk.Label(self, text="kWh（使用量）").grid(row=1, column=2, padx=6, sticky="w")

        ttk.Label(self, text="電気代はいくらですか？").grid(row=2, column=0, padx=10, pady=4, sticky="w")
        self.yen = tk.StringVar()
        e2 = ttk.Entry(self, textvariable=self.yen, width=12)
        e2.grid(row=2, column=1, pady=4)
        ttk.Label(self, text="円（請求額）").grid(row=2, column=2, padx=6, sticky="w")

        self.result = ttk.Label(self, text="数字を入れると、単価が自動で計算されます。", font=(FONT, 11, "bold"))
        self.result.grid(row=3, column=0, columnspan=3, padx=10, pady=8, sticky="w")
        ttk.Label(self, text="※ 請求額には基本料金や燃料費調整額なども含まれるため、実際の「1kWhあたり」より少し高めの単価になります。"
                             "\n   （ふだんの電気代の目安としては、この値で問題ありません）",
                  font=(FONT, 8), foreground="#555", justify="left").grid(row=4, column=0, columnspan=3,
                                                                          padx=10, sticky="w")
        btn = ttk.Frame(self)
        btn.grid(row=5, column=0, columnspan=3, pady=10)
        self.ok = ttk.Button(btn, text="この単価を使う", command=self.apply, state="disabled")
        self.ok.pack(side="left", padx=4)
        ttk.Button(btn, text="キャンセル", command=self.destroy).pack(side="left", padx=4)

        for e in (e1, e2):
            e.bind("<KeyRelease>", lambda _e: self.update_result())
        e1.focus_set()
        self.price = None

    def update_result(self):
        p = unit_price(parse_number(self.yen.get()), parse_number(self.kwh.get()))
        self.price = p
        if p is None:
            self.result.config(text="数字を入れると、単価が自動で計算されます。")
            self.ok.config(state="disabled")
        else:
            self.result.config(text=f"単価は 約 {p:.2f} 円/kWh です")
            self.ok.config(state="normal")

    def apply(self):
        if self.price is not None:
            self.on_apply(round(self.price, 2))
            self.destroy()


# ------------------------------------------------------------------ アプリ本体
class App:
    def __init__(self, root):
        self.root = root
        root.title("だいたい消費電力メーター")
        root.resizable(False, False)

        self.cpus, self.gpus = load_parts()
        self.s = load_settings()
        self.cpu_sel = next((c for c in self.cpus if c["key"] == self.s["cpu_key"]), None)
        self.gpu_sel = next((g for g in self.gpus if g["key"] == self.s["gpu_key"]), None)

        self.hist = deque(maxlen=HISTORY_LEN)
        self.cpu_measured = None
        self.gpu_measured = None
        self.gpu_util = None
        self.stop = False
        self.reset_totals()
        self.logger = HourlyLog() if self.s.get("log_on") else None

        self.ital = tkfont.Font(family=FONT, size=9, slant="italic")
        self.norm = tkfont.Font(family=FONT, size=9)

        self.build_ui()
        self.refresh_part_labels()
        psutil.cpu_percent(interval=None)
        self.last_t = time.monotonic()

        threading.Thread(target=self.cpu_worker, daemon=True).start()
        threading.Thread(target=self.gpu_worker, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(1000, self.tick)

    # ---------- 状態 ----------
    def reset_totals(self):
        self.start_t = time.monotonic()
        self.kwh = 0.0
        self.sum_w = 0.0
        self.n = 0
        self.max_w = 0.0

    def cpu_worker(self):
        while not self.stop:
            val = read_lhm_cpu_power()
            self.cpu_measured = val
            time.sleep(2 if val is not None else 10)

    def gpu_worker(self):
        smi_fail = 0  # nvidia-smi が3回続けて失敗したら、NVIDIA以外とみなして試すのをやめる
        while not self.stop:
            mode = self.s.get("gpu_mode", "none")
            if mode == "dgpu":
                w = read_nvidia_power() if smi_fail < 3 else None
                smi_fail = 0 if w is not None else smi_fail + 1
                self.gpu_measured = w
                self.gpu_util = read_gpu_util()
                time.sleep(2)
            else:
                self.gpu_measured = None
                self.gpu_util = None
                time.sleep(3)

    # ---------- UI ----------
    def build_ui(self):
        pad = {"padx": 10, "pady": 4}
        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)
        self.big = ttk.Label(top, text="--- W", font=(FONT, 32, "bold"))
        self.big.pack(side="left")
        self.mode = ttk.Label(top, text="", font=(FONT, 9), justify="left")
        self.mode.pack(side="left", padx=12, anchor="s")

        self.canvas = tk.Canvas(self.root, width=560, height=150, bg="white",
                                highlightthickness=1, highlightbackground="#aaa")
        self.canvas.pack(**pad)
        self.stats = ttk.Label(self.root, text="", font=(FONT, 10), justify="left")
        self.stats.pack(anchor="w", **pad)

        costbox = ttk.LabelFrame(self.root, text="電気代の目安（直近1分の平均の電力で、使い続けた場合）")
        costbox.pack(fill="x", **pad)
        self.cost_label = ttk.Label(costbox, text="", font=(FONT, 11), justify="left")
        self.cost_label.pack(anchor="w", padx=8, pady=4)

        # 部品選択
        parts = ttk.LabelFrame(self.root, text="部品を選ぶ")
        parts.pack(fill="x", **pad)
        ttk.Button(parts, text="CPUを選ぶ…", command=self.pick_cpu, width=14).grid(row=0, column=0, padx=6, pady=3)
        self.cpu_label = ttk.Label(parts, text="", font=(FONT, 9), wraplength=420, justify="left")
        self.cpu_label.grid(row=0, column=1, sticky="w")
        ttk.Button(parts, text="GPUを選ぶ…", command=self.pick_gpu, width=14).grid(row=1, column=0, padx=6, pady=3)
        self.gpu_label = ttk.Label(parts, text="", font=(FONT, 9), wraplength=420, justify="left")
        self.gpu_label.grid(row=1, column=1, sticky="w")
        row = ttk.Frame(parts)
        row.grid(row=2, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        self.gmode = tk.StringVar(value=self.s["gpu_mode"])
        for text, val in (("GPUなし", "none"), ("内蔵GPU(CPUに含む)", "igpu"), ("単体GPUあり", "dgpu")):
            ttk.Radiobutton(row, text=text, value=val, variable=self.gmode,
                            command=self.on_gpu_mode).pack(side="left", padx=4)
        ttk.Label(parts, text="※ 斜体 = 公式でない値 (第三者DBの値 / 近い製品で代用した推定)",
                  font=(FONT, 8), foreground="#555").grid(row=3, column=0, columnspan=2, sticky="w", padx=6)

        box = ttk.LabelFrame(self.root, text="設定（部品を選ぶと自動で入ります。手で直してもOK）")
        box.pack(fill="x", **pad)
        self.entries = {}
        for i, (key, label, _) in enumerate(FIELDS):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="w", padx=6, pady=2)
            var = tk.StringVar(value=f"{self.s[key]:g}")
            ttk.Entry(box, textvariable=var, width=8).grid(row=i, column=1, padx=6, pady=2)
            self.entries[key] = var
            if key == "price":
                ttk.Button(box, text="計算…", width=7, command=self.open_price_calc).grid(row=i, column=2, padx=2)
            if key == "price":
                ttk.Button(box, text="計算…", width=7, command=self.open_price_calc).grid(row=i, column=2, padx=4)

        btns = ttk.Frame(self.root)
        btns.pack(fill="x", **pad)
        ttk.Button(btns, text="設定を適用", command=self.apply_settings).pack(side="left")
        ttk.Button(btns, text="積算をリセット", command=self.reset_totals).pack(side="left", padx=6)
        self.log_var = tk.BooleanVar(value=bool(self.s.get("log_on")))
        ttk.Checkbutton(btns, text="CSVに記録する(1時間に1行)", variable=self.log_var,
                        command=self.toggle_log).pack(side="left", padx=6)

        note = ("※ ソフトで測れるのは一部だけ。壁の電力計とは数十%ずれることがあります。\n"
                "※ 実測に切り替わる条件: CPU=LibreHardwareMonitorを管理者で起動 / GPU=NVIDIA製(nvidia-smi)")
        ttk.Label(self.root, text=note, font=(FONT, 8), foreground="#555").pack(anchor="w", padx=10, pady=(0, 8))

    def open_price_calc(self):
        PriceCalc(self.root, self.set_price)

    def set_price(self, price):
        self.entries["price"].set(f"{price:g}")
        self.apply_settings()

    # ---------- 部品選択 ----------
    def pick_cpu(self):
        PartPicker(self.root, "cpu", self.cpus, self.ital, self.set_cpu)

    def pick_gpu(self):
        PartPicker(self.root, "gpu", self.gpus, self.ital, self.set_gpu)

    def set_cpu(self, c):
        self.cpu_sel = c
        self.s["cpu_key"] = c["key"]
        self.entries["cpu_max"].set(f'{c["tdp_w"]:g}')
        self.entries["cpu_idle"].set(f'{guess_idle(c["tdp_w"]):g}')
        self.apply_settings()
        self.refresh_part_labels()

    def set_gpu(self, g):
        self.gpu_sel = g
        self.s["gpu_key"] = g["key"]
        self.entries["gpu_max"].set(f'{g["tdp_w"]:g}')
        self.entries["gpu_idle"].set(f'{guess_idle(g["tdp_w"], 2.0, 20.0):g}')
        if self.gmode.get() == "none":
            self.gmode.set("dgpu")
        self.apply_settings()
        self.on_gpu_mode()
        self.refresh_part_labels()

    def on_gpu_mode(self):
        self.s["gpu_mode"] = self.gmode.get()
        if self.gmode.get() in ("none", "igpu"):
            self.entries["gpu_max"].set("0")
            self.entries["gpu_idle"].set("0")
        elif self.gpu_sel:
            self.entries["gpu_max"].set(f'{self.gpu_sel["tdp_w"]:g}')
            self.entries["gpu_idle"].set(f'{guess_idle(self.gpu_sel["tdp_w"], 2.0, 20.0):g}')
        self.apply_settings()
        self.refresh_part_labels()

    def refresh_part_labels(self):
        c, g = self.cpu_sel, self.gpu_sel
        if c:
            t = (f'{c["model"]}  {fmt_cores(c)}  {fmt_ghz(c["base_ghz"], c["boost_ghz"])}  '
                 f'TDP {c["tdp_w"]:g} W  [{SRC_LABEL[c["src"]]}]')
            self.cpu_label.config(text=t, font=self.norm if c["src"] == "official" else self.ital)
        else:
            self.cpu_label.config(text="未選択 (下の設定欄の数字で推定します)", font=self.norm)
        mode = self.gmode.get()
        if mode == "none":
            self.gpu_label.config(text="GPUなし", font=self.norm)
        elif mode == "igpu":
            self.gpu_label.config(text="内蔵GPU: CPUの電力に含まれます", font=self.norm)
        elif g:
            t = (f'{g["model"]}  VRAM {fmt_vram(g)}  {g["mem_type"] or ""}  '
                 f'{g["tdp_w"]:g} W  [{SRC_LABEL[g["src"]]}]')
            self.gpu_label.config(text=t, font=self.norm if g["src"] == "official" else self.ital)
        else:
            self.gpu_label.config(text="未選択", font=self.norm)

    def apply_settings(self):
        try:
            new = {k: float(v.get()) for k, v in self.entries.items()}
            if new["cpu_max"] < new["cpu_idle"] or new["gpu_max"] < new["gpu_idle"]:
                raise ValueError("最大がアイドルより小さくなっています")
            if not (50 <= new["eff"] <= 100):
                raise ValueError("電源効率は50〜100%で指定してください")
        except ValueError as e:
            messagebox.showerror("入力エラー", f"数値を確認してください。\n{e}")
            return
        self.s.update(new)
        self.s["gpu_mode"] = self.gmode.get()
        save_settings(self.s)

    # ---------- CSV ----------
    def toggle_log(self):
        if self.log_var.get():
            self.logger = HourlyLog()
            self.s["log_on"] = 1.0
            messagebox.showinfo("記録開始", f"1時間ごとの平均・最大の電力を、1時間に1行だけ追記します:\n{LOG_PATH}\n"
                                "（1年で約0.6MBなので、何年使っても大きくなりません）")
        else:
            self.close_log()
            self.s["log_on"] = 0.0
        save_settings(self.s)

    def close_log(self):
        if self.logger:
            self.logger.flush()
        self.logger = None

    # ---------- メインループ ----------
    def tick(self):
        now = time.monotonic()
        dt = now - self.last_t
        self.last_t = now
        s = self.s

        cpu_pct = psutil.cpu_percent(interval=None)
        if self.cpu_measured is not None:
            cpu_w, cpu_mode = self.cpu_measured, "実測"
        else:
            cpu_w, cpu_mode = lerp_watts(cpu_pct, s["cpu_idle"], s["cpu_max"]), "推定"

        mode = s.get("gpu_mode", "none")
        if mode == "dgpu":
            if self.gpu_measured is not None:
                gpu_w, gpu_mode = self.gpu_measured, "実測"
            else:
                util = self.gpu_util if self.gpu_util is not None else 0.0
                gpu_w, gpu_mode = lerp_watts(util, s["gpu_idle"], s["gpu_max"]), "推定"
        else:
            gpu_w, gpu_mode = 0.0, "-"

        w = wall_watts(cpu_w + gpu_w + s["base"], s["eff"])

        self.hist.append(w)
        self.kwh += w * dt / 3_600_000.0
        self.sum_w += w
        self.n += 1
        self.max_w = max(self.max_w, w)

        avg = self.sum_w / self.n
        elapsed = int(now - self.start_t)
        h, rem = divmod(elapsed, 3600)
        m, sec = divmod(rem, 60)
        cost = self.kwh * s["price"]
        recent = list(self.hist)[-60:]
        r_avg = sum(recent) / len(recent)
        price = s["price"]

        self.big.config(text=f"{w:,.0f} W")
        gpu_txt = f"GPU {gpu_w:.0f}W({gpu_mode})" if mode == "dgpu" else "GPU -"
        self.mode.config(text=(f"CPU {cpu_w:.0f}W({cpu_mode}) 使用率{cpu_pct:.0f}%\n{gpu_txt}\n"
                               f"その他 {s['base']:.0f}W(固定値)"))
        self.stats.config(text=(
            f"平均 {avg:,.0f} W　最大 {self.max_w:,.0f} W　経過 {h}:{m:02d}:{sec:02d}\n"
            f"起動してからの積算 {self.kwh:.4f} kWh　≒ {cost:,.2f} 円"
        ))
        self.cost_label.config(text=(
            f"直近1分の平均 {r_avg:,.0f} W（単価 {price:g} 円/kWh）\n"
            f"　2時間使うと　　　　約 {cost_yen(r_avg, 2, price):,.1f} 円\n"
            f"　24時間使うと　　　　約 {cost_yen(r_avg, 24, price):,.0f} 円\n"
            f"　1か月(30日)つけっぱなし 約 {cost_yen(r_avg, 24 * 30, price):,.0f} 円"
        ))
        self.draw_graph()

        if self.logger:
            self.logger.add(w, cpu_pct, dt, f"CPU{cpu_mode}/GPU{gpu_mode}")
        self.root.after(1000, self.tick)

    def draw_graph(self):
        c = self.canvas
        c.delete("all")
        W, H, L, B = 560, 150, 38, 18
        if not self.hist:
            return
        top = max(50.0, max(self.hist) * 1.2)
        for frac in (0, 0.5, 1.0):
            y = (H - B) - (H - B - 8) * frac
            c.create_line(L, y, W - 6, y, fill="#e3e3e3")
            c.create_text(L - 4, y, text=f"{top * frac:.0f}", anchor="e", font=(FONT, 8), fill="#666")
        pts = []
        n = len(self.hist)
        span = W - 6 - L
        for i, v in enumerate(self.hist):
            x = L + span * ((HISTORY_LEN - n + i) / max(1, HISTORY_LEN - 1))
            y = (H - B) - (H - B - 8) * (v / top)
            pts += [x, y]
        if len(pts) >= 4:
            c.create_line(*pts, fill="#2b7de9", width=2)
        c.create_text(W - 6, H - 6, text="直近2分 (W)", anchor="e", font=(FONT, 8), fill="#666")

    def on_close(self):
        self.stop = True
        self.close_log()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
