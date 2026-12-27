"""インストーラー（install.ps1）が、入れた先の Python で呼ぶ手伝い役。
  python setup_helper.py model <入れた場所> <モデル名>   声を文字にする AI を取得する（進み具合を出す）
  python setup_helper.py check <入れた場所> <モデル名> [<プログラムの場所>]
                                                     取得したモデルを、通信なしで本体と同じ読み方で読めるか確かめる
                                                     （プログラムの場所＝入れ替える前の新しい版。省くと入れた場所）
  python setup_helper.py config-model <入れた場所>        設定に書かれた、使えるモデルの名前を MODEL=<名前> で出す
                                                     （無い・型が違う・読めない時は MODEL= の空。本体と同じ関数で決める）
  python setup_helper.py icon <出力先.ico>              アイコンを作る
終了コード: 0 = うまくいった・1 = 失敗（理由を 1 行出す）"""
import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"  # 配る物の app（モデルの版の表 model_pins.py を読む）


def use_install_dir(install_dir):
    # モデルは入れた場所の models にだけ置く（start.pyw と同じ決め方。PC に別の置き場の指定があっても使わない）
    os.environ["HF_HOME"] = str(Path(install_dir) / "models")
    for name in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        os.environ.pop(name, None)
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"          # 使い方の記録を送らない
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"   # Windows の一般ユーザーではリンクの代わりにコピーになる旨の警告を出さない


def model_folder(name):
    """取得したモデルが置かれるフォルダの名前（models\\hub の下。例: models--Systran--faster-whisper-small）。"""
    from faster_whisper import utils
    repo = getattr(utils, "_MODELS", {}).get(name) or (name if "/" in name else None)
    return "models--" + repo.replace("/", "--") if repo else None


def remember_model(install_dir, folder):
    """アンインストールが名指しで消せるように、取得したモデルのフォルダ名を runtime\\installed-models.txt に足す。"""
    if not folder:
        return
    lst = Path(install_dir) / "runtime" / "installed-models.txt"
    names = lst.read_text(encoding="utf-8").split() if lst.exists() else []
    if folder not in names:
        lst.parent.mkdir(parents=True, exist_ok=True)
        with lst.open("a", encoding="utf-8", newline="\n") as f:
            f.write(folder + "\n")


def cmd_model(install_dir, name):
    use_install_dir(install_dir)
    sys.path.insert(0, str(APP_DIR))
    import model_pins
    from faster_whisper.utils import download_model
    revision = model_pins.revision_for(name)  # 作者が確かめた版（表に無いモデルは None＝最新）
    # 一覧（アンインストールが消す物）には、取得に成功した物だけを書く（取れなかったフォルダは、本人の物かもしれないので消さない）
    last = None
    for attempt in range(1, 4):  # 途中で切れても、取れた分は残るので、やり直すと続きから取れる
        try:
            path = download_model(name, revision=revision)
            remember_model(install_dir, Path(path).parents[1].name)  # 実際に置かれたフォルダ（表と違う時のため）
            print(f"取得しました: {Path(path).name}（版: {revision or '最新'}）")
            return 0
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"取得に失敗（{attempt}/3）: {type(e).__name__}", flush=True)
    print(f"モデルを取得できませんでした: {type(last).__name__}: {last}")
    return 1


def cmd_check(install_dir, name, app_dir=None):
    use_install_dir(install_dir)
    os.environ["HF_HUB_OFFLINE"] = "1"  # 本体と同じく、通信なしで読めることを確かめる
    sys.path.insert(0, str(Path(app_dir or install_dir)))
    import onsei
    import updater  # noqa: F401  本体が後から読む物も、入れ替える前にそろっているか確かめる
    import version  # noqa: F401
    model, device = onsei.load_model(name)
    print(f"DEVICE={device}")
    return 0


def cmd_config_model(install_dir):
    sys.dont_write_bytecode = True  # 配る物の app に読み込みの控え（__pycache__）を作らない
    sys.path.insert(0, str(APP_DIR))
    import onsei
    print(f"MODEL={onsei.config_model(Path(install_dir) / 'config.json') or ''}")
    return 0


def cmd_icon(out_path):
    from PIL import Image, ImageDraw
    sizes = [16, 24, 32, 48, 64, 128, 256]
    big = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse((8, 8, 248, 248), fill="#2e9d4f")
    d.rounded_rectangle((100, 52, 156, 150), radius=28, fill="white")       # マイクの頭
    d.arc((76, 96, 180, 184), start=0, end=180, fill="white", width=12)     # マイクの受け
    d.rectangle((122, 182, 134, 206), fill="white")                         # 柄
    d.rounded_rectangle((96, 200, 160, 212), radius=6, fill="white")        # 台
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    big.save(out_path, format="ICO", sizes=[(s, s) for s in sizes])
    print(f"アイコンを作りました: {Path(out_path).name}")
    return 0


def main(argv):
    if len(argv) == 3 and argv[0] == "model":
        return cmd_model(argv[1], argv[2])
    if len(argv) in (3, 4) and argv[0] == "check":
        return cmd_check(*argv[1:])
    if len(argv) == 2 and argv[0] == "config-model":
        return cmd_config_model(argv[1])
    if len(argv) == 2 and argv[0] == "icon":
        return cmd_icon(argv[1])
    print(__doc__)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001
        print(f"失敗: {type(e).__name__}: {e}")
        sys.exit(1)
