# だいたい消費電力メーター (Windows)

PCの消費電力を「だいたい」表示する小さなアプリです。CPUとGPUを一覧から選ぶと、その製品のTDPをもとに、使用率に応じた消費電力を推定します。積算kWhと電気代の目安も出ます。

- 壁コンセントの実測値ではなく、あくまで**目安**です（数十%ずれることがあります）。
- メモリ・SSD・マザーボード・ファン等は測れないので、「その他の固定分」として一定のWを足しています。設定欄で調整してください。
- 追加ソフトがあれば、一部が実測に切り替わります。
  - CPU: LibreHardwareMonitor を管理者権限で起動しておく
  - GPU: NVIDIA製なら nvidia-smi（ドライバに同梱）

## 使い方
Releases から `power_meter.exe` をダウンロードして実行するだけです。
署名のない exe のため、Windows の警告が出ることがあります（「詳細情報」→「実行」）。

## 部品データについて（斜体のルール）
一覧では、値の確かさを字体で区別しています。

| 表示 | 意味 |
|---|---|
| 通常の字 | メーカー公式ページ（Intel ARK / AMD）由来のデータ |
| *斜体* (出典: 第三者DB) | 第三者のデータベース由来 (GPUは TechPowerUp)。公式との照合はしていません |
| *斜体* (出典: 推定) | 値が見つからず、近い製品の値で代用した推定。選択すると代用元が表示されます |

- 収録: Intel Core i 初代(2008年)以降の Core / Core Ultra / Pentium / Celeron / Atom、AMD の Ryzen / Athlon / FX / Phenom / A-Series など、ARM（Qualcomm Snapdragon X、Apple M4）、家庭用GPU（GeForce / Radeon / Arc）。
- AMDの古い製品は発売年が不明のものがあります（空欄）。
- 携帯向けCPUは cTDP（構成可能TDP）の上限を採用している場合があります。
- ARM（Qualcomm / Apple）は消費電力が非公表のため、すべて推定です。AppleのMacはWindowsアプリが動きません（参考掲載）。
- 2022年以降の一部のIntel携帯向けCPU（第三者DB由来）は、TDPが最大ターボ電力の値になっている可能性があります。

## データの出典とライセンス
- Intel CPU / AMD CPU: [felixsteinke/cpu-spec-dataset](https://github.com/felixsteinke/cpu-spec-dataset) (AGPL-3.0) 、[toUpperCase78/intel-processors](https://github.com/toUpperCase78/intel-processors) (GPL-3.0)。元データは Intel ARK / AMD公式サイト。
- GPU: [dbgpu](https://github.com/painebenjamin/dbgpu) (MIT)。元データは TechPowerUp。
- ARM: Qualcomm公式ページ、Notebookcheck を参照して手入力。
- 生成スクリプト: `tools/build_db.py`（参考）。

> 上記データは AGPL/GPL のデータセットを元にしています。配布する場合のライセンス条件は、公開前に必ず確認してください。

## Python で動かす場合
```
pip install psutil
python power_meter.py
```
