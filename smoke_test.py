"""動作確認用: 画面を実際に立ち上げ、部品選択ダイアログまで開いてから自動で閉じる。
GitHub Actions のビルド前に実行して、起動しないexeを配ってしまうのを防ぐ。"""
import tkinter as tk

import power_meter as pm

root = tk.Tk()
app = pm.App(root)

# 部品選択ダイアログ (CPU/GPU) を開き、検索・絞り込みも動かす
cpu_dlg = pm.PartPicker(root, "cpu", app.cpus, app.ital, lambda r: None)
cpu_dlg.query.set("i7")
cpu_dlg.refresh()
assert cpu_dlg.shown, "CPU検索の結果が空"
gpu_dlg = pm.PartPicker(root, "gpu", app.gpus, app.ital, lambda r: None)
gpu_dlg.vendor.set("NVIDIA")
gpu_dlg.refresh()
assert gpu_dlg.shown, "GPU絞り込みの結果が空"

# 部品を選んだときの反映
app.set_cpu(next(c for c in app.cpus if c["model"] == "Core i7-920"))
app.set_gpu(next(g for g in app.gpus if g["model"] == "GeForce RTX 4090"))
assert app.s["cpu_max"] == 130.0 and app.s["gpu_max"] == 450.0, (app.s["cpu_max"], app.s["gpu_max"])

# ヘルプ(右上の「？」)を開く
help_dlg = pm.HelpDialog(root)
help_dlg.update()
help_dlg.destroy()

# 単価の計算ダイアログ: 300kWhで9,300円 → 31円/kWh
assert pm.unit_price(9300, 300) == 31.0
assert pm.unit_price(0, 300) is None and pm.unit_price(9300, 0) is None and pm.unit_price(None, 300) is None
assert pm.parse_number("９,３００円") == 9300.0 and pm.parse_number("320.5kWh") == 320.5 and pm.parse_number("あ") is None
calc = pm.PriceCalc(root, lambda p: app.set_price(p))
calc.kwh.set("300")
calc.yen.set("9,300")
calc.update_result()
assert calc.price == 31.0 and str(calc.ok["state"]) == "normal"
calc.apply()                                   # 設定欄に反映される
assert app.s["price"] == 31.0, app.s["price"]
calc2 = pm.PriceCalc(root, lambda p: None)
calc2.kwh.set("abc")
calc2.update_result()
assert calc2.price is None and str(calc2.ok["state"]) == "disabled"
calc2.destroy()

# 電気代: 100Wを24時間 = 2.4kWh、単価30円/kWhなら72円
assert abs(pm.cost_yen(100, 24, 30) - 72.0) < 1e-9
assert abs(pm.cost_yen(100, 2, 30) - 6.0) < 1e-9

# 1時間ごとのCSV記録: 時間帯をまたぐと前の1時間が1行だけ書かれる
import csv
import os
import tempfile
import time as _time

tmp = os.path.join(tempfile.mkdtemp(), "log.csv")
lg = pm.HourlyLog(tmp)
real = _time.strftime
try:
    pm.time.strftime = lambda fmt: "2026-12-03 10:00"
    for _ in range(3600):
        lg.add(100.0, 20.0, 1.0, "test")      # 10時台: 3600秒ぶん
    pm.time.strftime = lambda fmt: "2026-12-03 11:00"
    lg.add(200.0, 50.0, 1.0, "test")          # 11時台に入った瞬間に10時台が書き出される
finally:
    pm.time.strftime = real
rows = list(csv.reader(open(tmp, encoding="utf-8-sig")))
assert len(rows) == 2, rows                    # 見出し + 10時台の1行
assert rows[1][0] == "2026-12-03 10:00" and rows[1][1] == "100.0" and rows[1][5] == "0.10000", rows[1]
lg.flush()                                     # 終了時: 途中の11時台も書く
assert len(list(csv.reader(open(tmp, encoding="utf-8-sig")))) == 3

cpu_dlg.destroy()
gpu_dlg.destroy()
root.after(3500, root.destroy)
root.mainloop()
print("SMOKE TEST OK")
