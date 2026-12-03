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

cpu_dlg.destroy()
gpu_dlg.destroy()
root.after(3500, root.destroy)
root.mainloop()
print("SMOKE TEST OK")
