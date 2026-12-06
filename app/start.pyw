"""音声入力アプリの起動口。声を文字にする AI（モデル）の置き場を決めてから、本体（onsei.py）を動かす。
スタートメニュー・PC の起動時のショートカットは、どちらも runtime\\venv\\Scripts\\pythonw.exe で、このファイルを開く。"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# モデルは、入れた場所の models の中にだけ置く（PC の共通の置き場は使わない）。本体を読む前に決める
# 別のソフトのために PC に置き場の指定があっても上書きする（インストーラーの setup_helper.py と同じ置き場にそろえる）
os.environ["HF_HOME"] = str(HERE / "models")
for name in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):  # これがあると HF_HOME より優先されるので消す
    os.environ.pop(name, None)
sys.path.insert(0, str(HERE))

import onsei  # noqa: E402

onsei.main()
