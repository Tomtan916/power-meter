"""
だいたい消費電力メーター (Windows向け)

- 通常モード : CPU使用率から消費電力を「推定」します（追加ソフト不要）
- 実測モード : LibreHardwareMonitor が起動していれば、CPUパッケージ電力を読み取って
               推定より精度を上げます（任意・管理者権限で起動する必要あり）

壁コンセントの本当の消費電力ではなく、あくまで目安です。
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

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".power_meter.json")

# (キー, 表示名, 初期値)  ※初期値はあくまで仮置き。自分のPCに合わせて変更してください
FIELDS = [
    ("cpu_max", "CPUの高負荷時の消費電力 (W)", 65.0),
    ("cpu_idle", "CPUのアイドル時の消費電力 (W)", 8.0),
    ("base", "その他の固定分: マザボ/SSD/ファン等 (W)", 30.0),
    ("eff", "電源ユニットの効率 (%)", 85.0),
    ("price", "電気代の単価 (円/kWh)", 31.0),
]
DEFAULTS = {k: v for k, _, v in FIELDS}

HISTORY_LEN = 120  # グラフに出す秒数


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {k: float(data.get(k, DEFAULTS[k])) for k in DEFAULTS}
    except Exception:
        return dict(DEFAULTS)


def save_settings(s):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def estimate_cpu_watts(load_pct, cpu_idle, cpu_max):
    """CPU使用率(%)から、アイドル〜最大の間を直線で結んで推定する。"""
    load = max(0.0, min(100.0, load_pct)) / 100.0
    return cpu_idle + (cpu_max - cpu_idle) * load


def wall_watts(cpu_w, base_w, eff_pct):
    """DC側の合計を電源効率で割って、コンセント側の目安に直す。"""
    eff = max(0.5, min(1.0, eff_pct / 100.0))
    return (cpu_w + base_w) / eff


def read_lhm_cpu_power():
    """LibreHardwareMonitor が動いていれば CPU Package の電力(W)を返す。無ければ None。"""
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance -Namespace root/LibreHardwareMonitor -ClassName Sensor "
        "-ErrorAction Stop | Where-Object { $_.SensorType -eq 'Power' } "
        "| Select-Object Name,Value | ConvertTo-Json",
    ]
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=6, creationflags=flags)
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


class App:
    def __init__(self, root):
        self.root = root
        root.title("だいたい消費電力メーター")
        root.resizable(False, False)

        self.s = load_settings()
        self.hist = deque(maxlen=HISTORY_LEN)
        self.measured = None  # LibreHardwareMonitor から取れた CPU電力
        self.stop = False
        self.reset_totals()

        self.log_file = None
        self.log_writer = None

        self.build_ui()
        psutil.cpu_percent(interval=None)  # 初回の空読み
        self.last_t = time.monotonic()

        threading.Thread(target=self.lhm_worker, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(1000, self.tick)

    # ---------- 状態 ----------
    def reset_totals(self):
        self.start_t = time.monotonic()
        self.kwh = 0.0
        self.sum_w = 0.0
        self.n = 0
        self.max_w = 0.0

    def lhm_worker(self):
        while not self.stop:
            val = read_lhm_cpu_power()
            self.measured = val
            time.sleep(2 if val is not None else 10)

    # ---------- UI ----------
    def build_ui(self):
        pad = {"padx": 10, "pady": 4}
        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)

        self.big = ttk.Label(top, text="--- W", font=("Meiryo UI", 32, "bold"))
        self.big.pack(side="left")
        self.mode = ttk.Label(top, text="", font=("Meiryo UI", 9))
        self.mode.pack(side="left", padx=12, anchor="s")

        self.canvas = tk.Canvas(self.root, width=480, height=150, bg="white",
                                highlightthickness=1, highlightbackground="#aaa")
        self.canvas.pack(**pad)

        self.stats = ttk.Label(self.root, text="", font=("Meiryo UI", 10), justify="left")
        self.stats.pack(anchor="w", **pad)

        box = ttk.LabelFrame(self.root, text="設定（自分のPCに合わせて変更）")
        box.pack(fill="x", **pad)
        self.entries = {}
        for i, (key, label, _) in enumerate(FIELDS):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="w", padx=6, pady=2)
            var = tk.StringVar(value=str(self.s[key]))
            ttk.Entry(box, textvariable=var, width=8).grid(row=i, column=1, padx=6, pady=2)
            self.entries[key] = var

        btns = ttk.Frame(self.root)
        btns.pack(fill="x", **pad)
        ttk.Button(btns, text="設定を適用", command=self.apply_settings).pack(side="left")
        ttk.Button(btns, text="積算をリセット", command=self.reset_totals).pack(side="left", padx=6)
        self.log_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(btns, text="CSVに記録する", variable=self.log_var,
                        command=self.toggle_log).pack(side="left", padx=6)

        note = ("※ ソフトで測れるのはCPU周辺の目安のみ。壁の電力計とは数十%ずれることがあります。\n"
                "※ LibreHardwareMonitor を管理者で起動しておくと、CPU分が実測値に切り替わります。")
        ttk.Label(self.root, text=note, font=("Meiryo UI", 8), foreground="#555").pack(
            anchor="w", padx=10, pady=(0, 8))

    def apply_settings(self):
        try:
            new = {k: float(v.get()) for k, v in self.entries.items()}
            if new["cpu_max"] < new["cpu_idle"]:
                raise ValueError("最大がアイドルより小さくなっています")
            if not (50 <= new["eff"] <= 100):
                raise ValueError("電源効率は50〜100%で指定してください")
        except ValueError as e:
            messagebox.showerror("入力エラー", f"数値を確認してください。\n{e}")
            return
        self.s = new
        save_settings(new)

    # ---------- CSV ----------
    def toggle_log(self):
        if self.log_var.get():
            path = os.path.join(os.path.expanduser("~"), "power_log.csv")
            new_file = not os.path.exists(path)
            self.log_file = open(path, "a", newline="", encoding="utf-8-sig")
            self.log_writer = csv.writer(self.log_file)
            if new_file:
                self.log_writer.writerow(["時刻", "CPU使用率(%)", "推定消費電力(W)", "方式"])
            messagebox.showinfo("記録開始", f"次のファイルに追記します:\n{path}")
        else:
            self.close_log()

    def close_log(self):
        if self.log_file:
            self.log_file.close()
        self.log_file = None
        self.log_writer = None

    # ---------- メインループ ----------
    def tick(self):
        now = time.monotonic()
        dt = now - self.last_t
        self.last_t = now

        cpu_pct = psutil.cpu_percent(interval=None)
        measured = self.measured
        if measured is not None:
            cpu_w, mode = measured, "実測(LibreHardwareMonitor)"
        else:
            cpu_w = estimate_cpu_watts(cpu_pct, self.s["cpu_idle"], self.s["cpu_max"])
            mode = "推定(CPU使用率から)"
        w = wall_watts(cpu_w, self.s["base"], self.s["eff"])

        self.hist.append(w)
        self.kwh += w * dt / 3_600_000.0
        self.sum_w += w
        self.n += 1
        self.max_w = max(self.max_w, w)

        avg = self.sum_w / self.n
        elapsed = int(now - self.start_t)
        h, rem = divmod(elapsed, 3600)
        m, sec = divmod(rem, 60)
        cost = self.kwh * self.s["price"]
        month = avg * 24 * 30 / 1000.0 * self.s["price"]

        self.big.config(text=f"{w:,.0f} W")
        self.mode.config(text=f"{mode}\nCPU使用率 {cpu_pct:.0f}%")
        self.stats.config(text=(
            f"平均 {avg:,.0f} W　最大 {self.max_w:,.0f} W　経過 {h}:{m:02d}:{sec:02d}\n"
            f"積算 {self.kwh:.4f} kWh　≒ {cost:,.2f} 円\n"
            f"この平均で24時間×30日つけっぱなしなら 約 {month:,.0f} 円/月"
        ))
        self.draw_graph()

        if self.log_writer:
            self.log_writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), f"{cpu_pct:.0f}", f"{w:.1f}", mode])
            self.log_file.flush()

        self.root.after(1000, self.tick)

    def draw_graph(self):
        c = self.canvas
        c.delete("all")
        W, H, L, B = 480, 150, 38, 18
        if not self.hist:
            return
        top = max(50.0, max(self.hist) * 1.2)
        for frac in (0, 0.5, 1.0):
            y = (H - B) - (H - B - 8) * frac
            c.create_line(L, y, W - 6, y, fill="#e3e3e3")
            c.create_text(L - 4, y, text=f"{top * frac:.0f}", anchor="e", font=("Meiryo UI", 8), fill="#666")
        pts = []
        n = len(self.hist)
        for i, v in enumerate(self.hist):
            x = L + (W - 6 - L) * (i / max(1, HISTORY_LEN - 1)) + (W - 6 - L) * (HISTORY_LEN - n) / max(1, HISTORY_LEN - 1)
            y = (H - B) - (H - B - 8) * (v / top)
            pts += [x, y]
        if len(pts) >= 4:
            c.create_line(*pts, fill="#2b7de9", width=2)
        c.create_text(W - 6, H - 6, text="直近2分 (W)", anchor="e", font=("Meiryo UI", 8), fill="#666")

    def on_close(self):
        self.stop = True
        self.close_log()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
