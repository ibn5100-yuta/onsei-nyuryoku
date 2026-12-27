"""音声入力アプリ: キーを押している間だけ録音し、離すと Whisper で文字にしてカーソル位置へ貼る常駐アプリ。"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"  # 外と通信させない（huggingface_hub を読む前に立てる）

import ctypes
import datetime
import json
import logging
import queue
import re
import threading
import time
import wave
from ctypes import wintypes
from pathlib import Path

import numpy as np
import pyperclip

import dict_editor
import model_pins
import settings
from overlay import NOTICE_SEC, Overlay, overlay_view, run_gui

BASE = Path(__file__).resolve().parent
DICT_PATH = BASE / "辞書.txt"
LOG_DIR = BASE / "記録"
CONFIG_PATH = BASE / "config.json"
DEFAULT_CONFIG = {"hotkey": "right ctrl", "model": "large-v3-turbo", "max_record_sec": 60, "overlay": True, "sound": True,
                  "mute_while_recording": False}
MUTE_AFTER_SOUND_SEC = 0.18  # 開始の音（0.1 秒）が鳴り終わるのを待ってからスピーカーを消す
SOUND_DIR = BASE / "assets"
SOUNDS = {"start": 880, "stop": 440}  # 録音の開始＝高めの音・終了＝低めの音（Hz）
MUTEX_NAME = os.environ.get("ONSEI_MUTEX", "Local\\onsei-nyuryoku")  # 試験の時だけ別名にできる
SAMPLE_RATE = 16000
MIN_PRESS_SEC = 0.3      # これ未満の押下は誤爆として捨てる
RESTORE_DELAY_SEC = 1.5  # Ctrl+V の後、元のクリップボードを戻すまで待つ秒数。
# SendInput はキーを「入力の列」に積むだけで、貼り付け先がいつ Ctrl+V を読むかは分からない（重いアプリは数百ミリ秒かかる）。
# 早く戻すと、戻した古い文字の方が貼られる。長めに待つ（その間に本人がコピーしたら、今までどおり戻さない）
REPEAT_GAP_SEC = 1.0     # 押しっぱなしの自動の繰り返しは、これより短い間隔で届く（Windows の最も遅い設定で約 0.4 秒）
HWND_UNKNOWN = -1        # 話し始めた時の窓を取れなかった印（どの窓とも一致しない＝貼らない）
MAX_CHARS_PER_SEC = 20   # 録音 1 秒あたりの文字数がこれを超えたら、話していないのに認識が作った文とみなす。
# 実測（2026-12-27・文字ありの 4,229 件）: 作られた文（「ご視聴ありがとうございました」など）は 24.6 以上、ほかは最大 16.7
HOLD_SEC = 120           # 話し始めた窓が前に無い時、戻るまで文字を持っておく秒数（過ぎたら貼らない。履歴には残る）
SETTLE_SEC = 0.4         # 窓が戻ってから貼るまで待つ秒数（入力欄にカーソルが戻るのを待つ・通り過ぎただけの窓に貼らない）

log = logging.getLogger("onsei")


# ---------- 設定・辞書 ----------
def load_config(path=CONFIG_PATH):
    cfg = dict(DEFAULT_CONFIG)
    if Path(path).exists():
        cfg.update(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    # 既定: 無変換・変換は信号を止める（IME を動かさない）。ほかのキー（右 Ctrl など）は素通し
    cfg.setdefault("suppress", cfg["hotkey"] in ("無変換", "変換"))
    return cfg


def _backup_name(path, now):
    stem = path.with_name(f"{path.name}.broken-{now:%Y%m%d-%H%M%S}")
    backup, n = stem, 2
    while backup.exists():
        backup, n = stem.with_name(f"{stem.name}_{n}"), n + 1
    return backup


def _is_flag(v):
    return isinstance(v, bool)


# 設定の項目ごとの「使える値」。型が違う項目だけを既定に戻す
CONFIG_CHECKS = {
    "hotkey": lambda v: isinstance(v, str) and v.strip() != "",
    "model": lambda v: isinstance(v, str) and v.strip() != "",
    "max_record_sec": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 3600,
    "overlay": _is_flag, "sound": _is_flag, "mute_while_recording": _is_flag, "suppress": _is_flag,
    "update_check": _is_flag,
    "mic": lambda v: v is None or isinstance(v, str),
}
# 読めないファイルから、1 項目ずつ拾う形（"名前": 文字・true・false・null・数）
_SALVAGE = re.compile(r'"([A-Za-z_]+)"\s*:\s*("(?:[^"\\]|\\.)*"|true|false|null|-?\d+(?:\.\d+)?)')
FALLBACK_MODELS = ("large-v3-turbo", "small")  # 設定を戻す時に、取得済みの物から選ぶ順


def model_available(name):
    """そのモデル（決めた版）が取得済みか。通信はしない（本体と同じ置き場 HF_HOME を見る）。"""
    try:
        from faster_whisper.utils import download_model
        download_model(name, local_files_only=True, revision=model_pins.revision_for(name))
        return True
    except Exception:
        return False


def read_config(path):
    """設定ファイルを読み、項目ごとに型を確かめる（ファイルは書き換えない）。
    戻り値 = (使える項目だけの dict, 問題の文の一覧)。ファイルごと読めない時は、読める項目だけを 1 つずつ拾う。"""
    path = Path(path)
    problems, data = [], {}
    if path.exists():
        raw = path.read_bytes()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("中身が { } の形でない")
        except Exception as e:
            problems.append(f"設定ファイルを読めなかった（{type(e).__name__}）")
            data = {}
            for key, value in _SALVAGE.findall(raw.decode("utf-8-sig", errors="replace")):
                if key in CONFIG_CHECKS:
                    try:
                        data[key] = json.loads(value)
                    except ValueError:
                        pass
    for key, ok in CONFIG_CHECKS.items():
        if key in data and not ok(data[key]):
            problems.append(f"「{key}」の値 {data[key]!r} が使えない")
            del data[key]
    return data, problems


def config_model(path):
    """設定に書かれた、使えるモデルの名前（書いていない・型が違う・読めない時は None）。
    インストーラーも、この関数で同じ決め方をする（setup_helper.py の config-model）。"""
    return read_config(path)[0].get("model")


def load_config_checked(path, scan_codes_of, now=None, has_model=model_available):
    """設定を読む。読めない・値の型が違う・録音のキーが使えない時は、止めずに、その項目だけ既定へ戻す。
    戻り値 = (設定, キーの scan code の集合, 問題の文〔無ければ None〕)。
    問題があった時は、元のファイルを config.json.broken-日時 に控えてから、直した設定を書き直す。
    モデルが書いていない・型が違う時は、取得済みの物（large-v3-turbo → small の順）から選ぶ。"""
    path = Path(path)
    data, problems = read_config(path)
    if "model" not in data:
        for name in FALLBACK_MODELS:
            if has_model(name):
                data["model"] = name
                break
    try:
        scan_codes = set(scan_codes_of(data.get("hotkey", DEFAULT_CONFIG["hotkey"])))
        if not scan_codes:
            raise ValueError("scan code が無い")
    except Exception:
        problems.append(f"録音のキー「{data.get('hotkey')}」が使えない")
        data["hotkey"] = DEFAULT_CONFIG["hotkey"]
        data.pop("suppress", None)  # 止めるかどうかは、戻したキーの既定に合わせる
        scan_codes = set(scan_codes_of(DEFAULT_CONFIG["hotkey"]))
    cfg = dict(DEFAULT_CONFIG, **data)
    cfg.setdefault("suppress", cfg["hotkey"] in ("無変換", "変換"))
    if not problems:
        return cfg, scan_codes, None
    problem = "・".join(problems)
    try:
        if path.exists():
            backup = _backup_name(path, now or datetime.datetime.now())
            os.replace(path, backup)
            problem += f"。元の設定は {backup.name} に控えた"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        log.exception("直した設定を書けなかった（今回は既定のまま動かす）")
    return cfg, scan_codes, problem


def key_matcher(hotkey, scan_codes):
    """キーの信号がホットキーか判定する関数を返す。右と左の Ctrl・Shift は scan code が同じなので、
    keyboard ライブラリが付ける名前（右は "right ctrl"、左は "ctrl"）の "right " で見分ける。"""
    hotkey = hotkey.strip().lower()
    side = "right" if hotkey.startswith("right ") else "left" if hotkey.startswith("left ") else None

    def match(ev):
        if ev.scan_code not in scan_codes:
            return False
        is_right = (ev.name or "").startswith("right ")
        return side is None or (side == "right") == is_right
    return match


def load_words(path=DICT_PATH):
    return dict_editor.read_words(path)


# ---------- 認識 ----------
def _add_cuda_dll_dirs():
    """pip の nvidia-*-cu12 の DLL を PATH に前置する（add_dll_directory だけでは足りない）。"""
    try:
        import nvidia
    except ImportError:
        return
    base = Path(list(nvidia.__path__)[0])
    dirs = [str(d) for sub in base.iterdir() for d in (sub / "bin", sub / "lib") if d.is_dir()]
    os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    for d in dirs:
        os.add_dll_directory(d)


def load_model(name, device="cuda"):
    """モデルを読み、無音で 1 回回して DLL の不足を起動時に見つける。GPU で失敗したら CPU int8。"""
    _add_cuda_dll_dirs()
    try:  # 無音判定（VAD）が使う onnxruntime の診断記録を、最初の認識より前に止める
        import onnxruntime
        onnxruntime.disable_telemetry_events()
    except Exception:
        log.exception("onnxruntime の診断記録を止められなかった")
    from faster_whisper import WhisperModel
    revision = model_pins.revision_for(name)  # 作者が確かめた版（決めていないモデルは None＝取得済みの物）
    if device == "cuda":
        try:
            model = WhisperModel(name, device="cuda", compute_type="float16", revision=revision)
            list(model.transcribe(np.zeros(SAMPLE_RATE, np.float32), language="ja", vad_filter=False)[0])
            return model, "GPU"
        except Exception:
            log.exception("GPU での読み込みに失敗。CPU int8 に切り替える")
    return WhisperModel(name, device="cpu", compute_type="int8", revision=revision), "CPU"


def find_model(name):
    """取得済みのモデルが入っているフォルダ（取得はしない。無ければ例外）。"""
    from faster_whisper.utils import download_model
    return Path(download_model(name, local_files_only=True, revision=model_pins.revision_for(name)))


def transcribe(model, audio, words):
    segments, _ = model.transcribe(
        audio, language="ja", vad_filter=True,
        hotwords=" ".join(words) if words else None,
    )
    return "".join(s.text for s in segments).strip()


_ASCII = re.compile(r"[!-~]")  # 半角英数字・記号（空白を除く）


def tidy_spaces(text):
    """半角空白を消す。両隣がどちらも半角英数字・記号の時だけ 1 つ残す（例「Claude Code」）。"""
    def keep(m):
        a, b = text[m.start() - 1:m.start()], text[m.end():m.end() + 1]
        return " " if _ASCII.fullmatch(a) and _ASCII.fullmatch(b) else ""
    return re.sub(r" +", keep, text)


def is_phantom(text, audio_sec):
    """人が話せない速さの文か（ほぼ無音の短い録音から、認識が作り出した文）。"""
    return len(text) > MAX_CHARS_PER_SEC * audio_sec


# ---------- 記録 ----------
def save_record(audio, text, audio_sec, transcribe_sec, device, model_name, log_dir=LOG_DIR, now=None, **extra):
    now = now or datetime.datetime.now()
    day = Path(log_dir) / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    wav_path, n = day / f"{now:%H%M%S}.wav", 2
    while wav_path.exists():  # 同じ秒に 2 回話した時は _2, _3 … を付ける
        wav_path, n = day / f"{now:%H%M%S}_{n}.wav", n + 1
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    row = {"time": now.isoformat(timespec="seconds"), "wav": str(wav_path.relative_to(log_dir)),
           "text": text, "audio_sec": round(audio_sec, 2), "transcribe_sec": round(transcribe_sec, 2),
           "device": device, "model": model_name, **extra}
    with open(Path(log_dir) / "log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return wav_path


# ---------- 録音の開始・終了の音 ----------
def ensure_sounds(sound_dir=SOUND_DIR):
    """assets の音（0.1 秒・小さめ）が無ければ作って保存する。"""
    sound_dir.mkdir(exist_ok=True)
    rate = 44100
    t = np.arange(int(rate * 0.1)) / rate
    fade = np.minimum(1.0, np.minimum(t, t[-1] - t) / 0.01)  # 端を 10 ミリ秒で絞って「プツッ」を防ぐ
    for name, freq in SOUNDS.items():
        p = sound_dir / f"{name}.wav"
        if p.exists():
            continue
        pcm = (np.sin(2 * np.pi * freq * t) * fade * 0.2 * 32767).astype("<i2")
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())


def play_sound(name, sound_dir=SOUND_DIR):
    import winsound  # 非同期で鳴らすので、録音の開始を待たせない。ファイルが無くても既定音は鳴らさない
    winsound.PlaySound(str(sound_dir / f"{name}.wav"),
                       winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)


# ---------- 録音中は PC の音を消す（既定の再生機器のミュート） ----------
def _speaker():
    import comtypes
    try:
        comtypes.CoInitialize()  # 呼んだスレッドで COM を使えるようにする（2 回目以降は何もしない）
    except OSError:
        pass
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


def get_speaker_mute():
    return bool(_speaker().GetMute())


def set_speaker_mute(muted):
    _speaker().SetMute(int(muted), None)


# ---------- 挿入（クリップボード → Ctrl+V → 元に戻す） ----------
VK_CONTROL, VK_V, KEYEVENTF_KEYUP = 0x11, 0x56, 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):  # MOUSEINPUT が最大なので、その大きさに合わせる
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send_keys(seq):
    arr = (_INPUT * len(seq))()
    for i, (vk, up) in enumerate(seq):
        arr[i].type = 1  # INPUT_KEYBOARD
        arr[i].ki = _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    return ctypes.windll.user32.SendInput(len(seq), arr, ctypes.sizeof(_INPUT))  # 送れた件数（拒まれたら 0）


def send_ctrl_v():
    """Ctrl+V を送る。4 つとも送れたら True（管理者の窓などで Windows に拒まれると False）。"""
    sent = _send_keys([(VK_CONTROL, False), (VK_V, False), (VK_V, True), (VK_CONTROL, True)])
    time.sleep(0.05)
    for vk in (VK_V, VK_CONTROL):  # 修飾キーが押されたまま残っていないか確かめ、残っていれば離す
        if ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000:
            _send_keys([(vk, True)])
    return sent == 4


def clip_text():
    """クリップボードの文字。文字が無い（画像など）時は None。"""
    if not ctypes.windll.user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
        return None
    return pyperclip.paste()


def clip_seq():
    return ctypes.windll.user32.GetClipboardSequenceNumber()


def screen_blocked():
    """管理者の確認で画面が暗い間・ロック中か（キーを受ける画面を開けない）。この間のキーの上下は音声入力アプリに届かない。"""
    u = ctypes.windll.user32
    u.OpenInputDesktop.restype, u.CloseDesktop.argtypes = wintypes.HANDLE, [wintypes.HANDLE]
    desk = u.OpenInputDesktop(0, False, 1)  # 1 = DESKTOP_READOBJECTS
    if desk:
        u.CloseDesktop(desk)
    return not desk


def foreground_window():
    """今の前面の窓。画面が暗い間やロック中は 0。"""
    if screen_blocked():
        return 0
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = wintypes.HWND
    return u.GetForegroundWindow() or 0


def other_modifier_down():
    """Shift・Alt・Win が押されているか（この間に Ctrl+V を送ると、別のショートカットになる）。"""
    return any(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x12, 0x5B, 0x5C))


# Windows のクリップボードの履歴（Win+V）とクラウド同期（別の端末へ送る）に載せない印。
# Microsoft が決めた形式名（learn.microsoft.com「Cloud Clipboard and Clipboard History Formats」）。
# 1 つ目は中身を問わず置けば両方から外れる。2・3 つ目は DWORD の 0 で、それぞれ履歴・同期から外れる
PRIVATE_CLIP_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing",
                        "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002


class ClipboardError(Exception):
    """クリップボードに文字を置けなかった（印を付けられない時は、文字を置かない）。"""


_clip_dlls = None
_clip_lock = threading.Lock()


def _shared_clip_api(load):
    """一度だけ load() で作り、以後は同じ物を返す。同時に呼ばれても作るのは 1 回（鍵の中で作り、できてから一度に入れる）。"""
    global _clip_dlls
    if _clip_dlls is None:
        with _clip_lock:
            if _clip_dlls is None:
                _clip_dlls = load()
    return _clip_dlls


def _clip_api():
    return _shared_clip_api(_load_clip_api)


def _load_clip_api():
    """クリップボード用の Windows の関数（引数の型を決めた、このアプリ専用の読み込み）。"""
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    u.OpenClipboard.argtypes, u.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    u.CloseClipboard.argtypes, u.CloseClipboard.restype = [], wintypes.BOOL
    u.EmptyClipboard.argtypes, u.EmptyClipboard.restype = [], wintypes.BOOL
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE
    u.RegisterClipboardFormatW.argtypes, u.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u.CreateWindowExW.restype = wintypes.HWND
    u.DestroyWindow.argtypes, u.DestroyWindow.restype = [wintypes.HWND], wintypes.BOOL
    u.IsClipboardFormatAvailable.argtypes, u.IsClipboardFormatAvailable.restype = [wintypes.UINT], wintypes.BOOL
    u.GetClipboardData.argtypes, u.GetClipboardData.restype = [wintypes.UINT], wintypes.HANDLE
    u.GetClipboardSequenceNumber.argtypes, u.GetClipboardSequenceNumber.restype = [], wintypes.DWORD
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    k.GlobalLock.argtypes, k.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    k.GlobalUnlock.argtypes, k.GlobalUnlock.restype = [wintypes.HGLOBAL], wintypes.BOOL
    k.GlobalFree.argtypes, k.GlobalFree.restype = [wintypes.HGLOBAL], wintypes.HGLOBAL
    return (u, k)


def _global_bytes(k, data):
    h = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        raise ClipboardError("メモリを確保できない")
    p = k.GlobalLock(h)
    if not p:
        k.GlobalFree(h)
        raise ClipboardError("メモリを確保できない")
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    return h


def _global_text(k, h):
    """クリップボードの文字の入れ物から、文字を読む。"""
    p = k.GlobalLock(h)
    if not p:
        return None
    try:
        return ctypes.wstring_at(p)
    finally:
        k.GlobalUnlock(h)


def _open_clipboard(u, owner, tries, wait):
    for _ in range(tries):
        if u.OpenClipboard(owner):
            return True
        time.sleep(wait)
    return False


def copy_private(text, api=None, tries=20, wait=0.025):
    """文字をクリップボードに置く。履歴・同期に載せない印を、文字より先に同じ回で置く。
    印を 1 つでも置けなければ（途中のメモリ不足を含む）、クリップボードを空にし直して文字は置かず ClipboardError
    （印の無い文字を残さない）。開けない（ほかのアプリが使用中）時は、何も変えずに ClipboardError。
    戻り値 = 置いた直後に開き直して「自分の文字のまま」と確かめた時の更新番号。
    その間に別のコピーが割り込んでいたら None（貼る側は、貼らず・戻さない）。"""
    u, k = api or _clip_api()
    owner = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)  # 持ち主の窓（無いと置けない Windows がある）
    try:
        if not _open_clipboard(u, owner, tries, wait):
            raise ClipboardError("クリップボードを開けない（ほかのアプリが使用中）")
        try:
            if not u.EmptyClipboard():
                raise ClipboardError("クリップボードを空にできない")
            marks = [u.RegisterClipboardFormatW(name) for name in PRIVATE_CLIP_FORMATS]
            items = [(fmt, (0).to_bytes(4, "little")) for fmt in marks]
            items.append((CF_UNICODETEXT, (text + "\0").encode("utf-16-le")))
            try:
                for fmt, data in items:
                    h = _global_bytes(k, data) if fmt else None
                    if not h or not u.SetClipboardData(fmt, h):
                        if h:
                            k.GlobalFree(h)
                        raise ClipboardError(f"クリップボードに置けない（形式 {fmt}）")
            except ClipboardError:
                u.EmptyClipboard()  # 置けた分の印も消す（中途半端な物を残さない）
                raise
        finally:
            u.CloseClipboard()
        # 開き直して確かめる。開いている間は、ほかのアプリは書き換えられないので、この番号は自分の文字の番号
        if not _open_clipboard(u, owner, tries, wait):
            return None
        try:
            h = u.GetClipboardData(CF_UNICODETEXT) if u.IsClipboardFormatAvailable(marks[0]) else None
            if not h or _global_text(k, h) != text:
                return None
            return u.GetClipboardSequenceNumber()
        finally:
            u.CloseClipboard()
    finally:
        if owner:
            u.DestroyWindow(owner)


PASTE_OK = "成功"
PASTE_LEFT = "見送り（窓が変わった）"
PASTE_NO_TARGET = "見送り（話し始めた窓が分からない・クリップボードへ）"
PASTE_PHANTOM = "見送り（話していないのに出た文）"
PASTE_HELD = "保留（話し始めた窓に戻ったら貼る）"  # その後の結果は onsei.log
PASTE_RACED = "見送り（別のコピーが割り込んだ）"
PASTE_KEYS_FAILED = "失敗（キーを送れない・クリップボードへ）"
PASTE_KEYS_FAILED_HELD = "失敗（キーを送れない・履歴だけ）"


def insert_text(text, send_paste=None, delay=RESTORE_DELAY_SEC, read_clip=None, seq=None,
                write_clip=None, target_ok=lambda: True, keep_on_fail=True):
    """クリップボードに置いて Ctrl+V で貼り、元の文字に戻す。戻り値 = 結果（PASTE_…）。
    target_ok = 貼る先の窓がまだ同じか（Ctrl+V を送る直前に、もう一度確かめる）。
    keep_on_fail = キーを送れなかった時に文字を残すか。後から自動で貼る時は False（その間に本人がコピーした物へ戻す）。"""
    write = write_clip or copy_private  # 呼んだ時に引く（試験で差し替えられるように）
    send_paste, read_clip, seq = send_paste or send_ctrl_v, read_clip or clip_text, seq or clip_seq
    try:
        original = read_clip()
    except Exception:
        original = None  # 読めない時は戻さない（空文字で上書きしない）
    mine = write(text)
    if mine is None:
        return PASTE_RACED          # 今のクリップボードは本人の新しいコピー → 貼らない・戻さない

    def restore():
        if original is not None and seq() == mine:  # 本人が別の物をコピーしていたら戻さない
            try:
                write(original)  # 戻す時も印を付ける（同じ文字が履歴にもう 1 件増えないように）
            except Exception:
                log.exception("元のクリップボードの文字を戻せなかった")
    if not target_ok():
        restore()
        return PASTE_LEFT           # 置いている間に窓が変わった → 貼らずに戻す（文字は呼んだ側が持っておく）
    if seq() != mine:
        return PASTE_RACED
    try:
        sent = send_paste()
    except Exception:
        restore()
        raise
    if not sent and not keep_on_fail:
        restore()
        return PASTE_KEYS_FAILED_HELD
    if not sent:
        return PASTE_KEYS_FAILED    # Windows がキーを拒んだ（管理者の窓など）→ 文字は残す
    time.sleep(delay)
    restore()
    return PASTE_OK


def acquire_single_instance(name=MUTEX_NAME):
    """名前付きミューテックスを取る。既に別の音声入力アプリが持っていれば None。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    handle = k32.CreateMutexW(None, False, name)
    if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if handle:
            k32.CloseHandle(wintypes.HANDLE(handle))
        return None
    return handle


# ---------- 本体 ----------
class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.model, self.device = None, "?"
        self.events = queue.Queue()  # キーの上下（フックの外で処理する）
        self.jobs = queue.Queue()    # 認識待ちの録音（押した順に 1 本ずつ）
        self.held = False
        self.wait_up = False     # 上限で確定した後、本当に離すまで次の録音を始めない
        self.last_down_t = -1e9  # 最後に届いた、ホットキーの押した信号の時刻（自動の繰り返しの見分けに使う）
        self.key_lock = threading.Lock()  # held・wait_up・press_id を、キー監視と上限の処理が同時に書かないように
        self.press_id = 0          # キー監視が「押した」と数えた回数（押すたびに 1 増える）
        self.rec_press_id = None   # 今の録音を始めた押下の番号（上限の処理が、新しい押下の held を下ろさないように）
        self.rec_hwnd = HWND_UNKNOWN  # 今の録音を始めた時の前面の窓＝貼る先
        self.pending = []          # 貼る先の窓が前に無い間、持っておく文字 [(文字, 窓, 時刻)]。認識のスレッドだけが触る
        self.fg_seen, self.fg_since = None, -1e9  # 見張りが最後に見た前面の窓と、それが前に出た時刻
        self.blocked = screen_blocked
        self.recording = False
        self.frames, self.stream, self.press_t = [], None, 0.0
        self.level, self.notice_until = 0.0, 0.0  # 直近の音の大きさ・知らせを出す期限
        self.notice = ""
        self.on_state = lambda: None      # トレイの更新（main が差し替える）
        self.notify = lambda msg: None    # トレイの通知（main が差し替える）
        self.foreground = foreground_window
        self.play = play_sound
        self.updating = False  # 更新のために録音を止めている間 True
        self.capture = None  # 設定の「キーを登録」中だけ: 次に押されたキーの名前を渡す先
        self.mic_warned = None
        self.get_mute, self.set_mute = get_speaker_mute, set_speaker_mute
        self.mute_prev = None  # 音声入力アプリ が消した時だけ、消す前の状態（True=もとからミュート）
        self.mute_lock = threading.Lock()
        self.mute_failed = False
        self.closing = False  # 終了の戻しの後は、もう消さない（押した直後の待ちの間に終了した時など）

    def mute_on(self):
        """録音中は PC の音を消す（設定が入の時だけ press から呼ぶ）。消す前の状態を覚える。失敗しても録音は止めない。"""
        with self.mute_lock:
            if self.closing or self.mute_prev is not None:
                return
            try:
                prev = self.get_mute()
                if not prev:
                    self.set_mute(True)
                self.mute_prev = prev
            except Exception:
                if not self.mute_failed:  # 部品（pycaw）が無い時など。onsei.log に 1 回だけ
                    log.exception("PC の音を消せなかった（ミュートの機能は働かない）")
                    self.mute_failed = True

    def mute_off(self):
        """消す前の状態に戻す（もとからミュートなら解除しない）。設定を途中で切っても戻す。"""
        with self.mute_lock:
            prev, self.mute_prev = self.mute_prev, None
            if prev is None or prev:
                return
            try:
                self.set_mute(False)
            except Exception:
                log.exception("PC の音を元に戻せなかった")

    def shutdown_mute(self):
        """終了の時に呼ぶ。以後は消さない印を立ててから、元に戻す。"""
        with self.mute_lock:
            self.closing = True
        self.mute_off()

    def beep(self, name):
        """録音の開始・終了の音。"sound": false なら鳴らさない。失敗しても録音へは伝えない。"""
        if not self.cfg.get("sound", True):
            return
        try:
            self.play(name)
        except Exception:
            log.exception("音を鳴らせなかった")

    def tell(self, msg):
        """トレイの通知。失敗しても貼り付け・記録へは伝えない。"""
        try:
            self.notify(msg)
        except Exception:
            log.exception("トレイの通知に失敗")

    def update(self):
        """トレイの更新。失敗しても録音・認識へは伝えない。"""
        try:
            self.on_state()
        except Exception:
            log.exception("トレイの更新に失敗")

    # 状態の文字（トレイに出す）
    def state(self):
        if self.model is None:
            return "読み込み中"
        if self.recording:
            return "録音中"
        return "変換中" if self.jobs.unfinished_tasks else "待機"

    def view(self, now=None):
        """録音中の画面表示に出す中身（表示のスレッドから読むだけ）。"""
        if not self.cfg.get("overlay", True):  # 設定で切ってあれば出さない（その場で効く）
            return None
        now = time.monotonic() if now is None else now
        return overlay_view(self.recording, now - self.press_t, self.level,
                            self.notice if now < self.notice_until else "", self.jobs.unfinished_tasks > 0)

    # --- 録音 ---
    def close_stream(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    def start_capture(self):
        import sounddevice as sd
        self.frames, self.level = [], 0.0
        mic = self.cfg.get("mic")
        device = settings.find_mic(mic)
        if mic and device is None and self.mic_warned != mic:  # 選んだマイクが無い → 既定のマイクを使う
            log.warning("マイク「%s」が見つからないので、Windows の既定のマイクを使う", mic)
            self.mic_warned = mic
        try:
            self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                         callback=self.on_audio, device=device)
            self.stream.start()
        except Exception:
            self.close_stream()
            raise

    def on_audio(self, data, *_):
        self.frames.append(data.copy())
        self.level = float(np.sqrt(np.mean(data ** 2)))  # 画面表示の音量の棒に使う

    def stop_capture(self):
        try:
            self.close_stream()
            return np.concatenate(self.frames)[:, 0] if self.frames else np.zeros(0, np.float32)
        finally:
            self.frames = []

    def press(self, t, press_id=None, hwnd=None):
        """hwnd = キーを押した瞬間の前面の窓（キー監視の中で取った物）。ここへ貼る。"""
        self.press_t, self.recording = t, True
        self.rec_hwnd = self.foreground() if hwnd is None else hwnd
        self.rec_press_id = press_id
        self.update()
        beep_t = time.monotonic()
        self.beep("start")  # 鳴らしてからマイクを開く（非同期なので待たない。音が録音に入るのを減らす）
        self.start_capture()
        if self.cfg.get("mute_while_recording", False):
            if self.cfg.get("sound", True):  # 開始の音が鳴り終わってから消す（録音はもう始まっている）
                time.sleep(max(0.0, MUTE_AFTER_SOUND_SEC - (time.monotonic() - beep_t)))
            self.mute_on()

    def release(self, t):
        """録音を確定する。貼る先は、離した時でなく話し始めた時の窓（話す間に割り込んだ確認の窓へ貼らないため）。"""
        try:
            audio = self.stop_capture()
        except Exception:
            self.recording = False
            raise
        finally:
            self.mute_off()  # 捨てる時・例外の時も、終了の音より前に、必ず元に戻す
        if t - self.press_t < MIN_PRESS_SEC or audio.size == 0:
            self.recording = False
            self.update()
            self.beep("stop")  # 捨てた時も、離した合図は鳴らす
            return False
        self.jobs.put((audio, self.rec_hwnd))
        self.recording = False  # 列に積んでから下ろす（表示が「録音中→変換中」で途切れないように）
        self.update()
        self.beep("stop")  # マイクを閉じた後に鳴らす（録音には入らない）
        return True

    def check_limit(self, now):
        """押してから max_record_sec たったら、離した信号が来なくても録音を確定する。"""
        if not self.recording or now - self.press_t < self.cfg["max_record_sec"]:
            return False
        with self.key_lock:
            # 上限の直前に離していて、その「離した」がまだ列にあれば、そちらを先に処理する。
            # キー監視も同じ鍵の中で列に積むので、ここで見えない「離した」は無い
            with self.events.mutex:
                if any(e[0] == "up" for e in self.events.queue):
                    return False
            log.info("録音が上限 %s 秒に達したので確定", self.cfg["max_record_sec"])
            # 今の録音を始めた押下が、まだ押されている時だけ「離すまで待つ」にする。
            # 既に離して押し直していたら（新しい押下）、その held は下ろさない
            if self.held and self.press_id == self.rec_press_id:
                self.wait_up = True
                self.held = False
        self.release(now)
        return True

    def check_blocked(self, now):
        """管理者の確認で画面が暗い間は、キーを離しても音声入力アプリに届かない。暗くなった時点で録音を区切る
        （離した後の声や周りの会話まで録らない）。押し続けたまま戻った時は、繰り返しの信号で次の録音が始まる。"""
        if not self.recording or not self.blocked():
            return False
        with self.key_lock:
            with self.events.mutex:
                if self.events.queue:  # 離した・押し直したが列にある → そちらを先に処理する
                    return False
            self.held = False
        log.info("画面が暗くなった（管理者の確認・ロック）ので、録音を区切った")
        self.release(now)
        return True

    def watch_window(self, now):
        """前面の窓の切り替わりを覚える（戻った直後に貼らないため）。"""
        try:
            fg = self.foreground()
        except Exception:
            fg = 0
        if fg != self.fg_seen:
            # 初めて見た時は、切り替わりに数えない
            self.fg_since = now if self.fg_seen is not None else self.fg_since
            self.fg_seen = fg

    def settled(self, hwnd):
        """窓 hwnd が前に戻ってから少したち、Shift・Alt・Win も押されていないか。"""
        return (self.fg_seen in (None, hwnd) and time.monotonic() - self.fg_since >= SETTLE_SEC
                and not other_modifier_down())

    # --- キーフック（速く返す。重い処理は events 経由で別スレッド） ---
    def hook(self, ev, match):
        if self.capture is not None and ev.event_type == "down":  # 設定の「キーを登録」中
            give, self.capture = self.capture, None
            give(ev.name)
            return True
        if not match(ev):
            return True
        now = time.monotonic()
        with self.key_lock:
            if ev.event_type == "down":
                gap, self.last_down_t = now - self.last_down_t, now
                if self.wait_up and gap < REPEAT_GAP_SEC:
                    pass  # 上限で確定した後の、押しっぱなしの繰り返し → 次の録音は始めない
                elif self.updating and not self.held:
                    self.show_notice("更新中です")
                elif not self.held:
                    self.wait_up = False  # 間が空いた押下＝押し直し（離した信号が届かなかった時も、これで戻る）
                    self.held = True
                    self.press_id += 1
                    try:  # 押した瞬間の前面の窓を、ここで取る（後から取ると、その間に出た確認の窓が貼る先になる）
                        hwnd = self.foreground()
                    except Exception:
                        hwnd = HWND_UNKNOWN
                    self.events.put(("down", now, (self.press_id, hwnd)))
            elif ev.event_type == "up":
                self.wait_up = False
                if self.held:
                    self.held = False
                    self.events.put(("up", now, None))
        # suppress=true: キーの本来の働き（無変換の IME 動作）を止める／false: アプリへ素通し（右 Ctrl+C などもそのまま効く）
        return not self.cfg.get("suppress", True)

    def event_loop(self):
        while True:
            try:
                kind, t, extra = self.events.get(timeout=0.1)
            except queue.Empty:
                kind = None
            try:
                if kind == "down":
                    self.press(t, *extra)
                elif kind == "up":
                    self.release(t)
                self.watch_window(time.monotonic())
                self.check_blocked(time.monotonic())
                self.check_limit(time.monotonic())
            except Exception:
                log.exception("録音の開始・停止に失敗")
                self.recording = False
                self.mute_off()
                self.update()

    def work_loop(self):
        while True:
            try:
                audio, hwnd = self.jobs.get(timeout=0.1)
            except queue.Empty:
                self.flush_pending()
                continue
            try:
                self.process(audio, hwnd)
            except Exception:
                log.exception("認識に失敗")
            finally:
                self.jobs.task_done()
                self.update()
            self.flush_pending()  # 認識待ちが続いていても、区切りごとに見る

    def process(self, audio, hwnd):
        words = load_words()
        extra = {}
        t0 = time.perf_counter()
        try:
            text = transcribe(self.model, audio, words)
        except Exception:
            if self.device != "GPU":
                raise
            log.exception("GPU での認識に失敗。CPU int8 に切り替える")
            t1 = time.perf_counter()
            self.model, self.device = load_model(self.cfg["model"], device="cpu")
            extra["cpu_switch_sec"] = round(time.perf_counter() - t1, 2)
            self.update()
            t0 = time.perf_counter()  # 認識秒数は切り替え後の認識だけ
            text = transcribe(self.model, audio, words)
        sec = time.perf_counter() - t0
        text = tidy_spaces(text)  # 日本語の間の半角空白を消す（貼る文字・記録する文字とも）
        extra["paste"] = PASTE_PHANTOM if is_phantom(text, audio.size / SAMPLE_RATE) else self.paste(text, hwnd)
        save_record(audio, text, audio.size / SAMPLE_RATE, sec, self.device, self.cfg["model"], **extra)

    def same_window(self, hwnd):
        """今の前面の窓が、話し始めた窓と同じか。窓を取れなかった（0・HWND_UNKNOWN・例外）時は同じとみなさない。"""
        if not hwnd or hwnd == HWND_UNKNOWN:
            return False
        try:
            return self.foreground() == hwnd
        except Exception:
            return False

    def paste(self, text, hwnd):
        """貼り付けの結果を文字で返す（例外は外へ出さず、記録を飛ばさない）。"""
        if not text:
            return "文字なし"
        if hwnd and hwnd != HWND_UNKNOWN:
            back = self.same_window(hwnd)
            # 同じ窓あての文字をまだ持っている時は、追い越さないように後ろへ並べる
            waiting = any(h == hwnd for _, h, _ in self.pending)
            status = self.deliver(text, hwnd) if back and not waiting and self.settled(hwnd) else PASTE_LEFT
            if status != PASTE_LEFT:
                return status
            self.pending.append((text, hwnd, time.monotonic()))
            if not back:  # もう戻っているなら、すぐ貼るので知らせない
                self.show_notice("元の窓に戻ったら貼ります")
                self.tell("別の窓が前に出たので、まだ貼っていません。話し始めた窓に戻ると貼ります")
            return PASTE_HELD
        return self.deliver(text, None)

    def flush_pending(self):
        """持っている文字を、話し始めた窓が前に戻っていれば貼る。認識のスレッドが、手の空いた時にくり返し呼ぶ。"""
        if not self.pending:
            return
        now = time.monotonic()
        try:
            fg = self.foreground()
        except Exception:
            fg = 0
        # 期限の前に戻った窓の分は、認識待ちで見に来るのが遅れても捨てない（期限の後に戻った分は貼らない）
        fresh = [p for p in self.pending
                 if now - p[2] < HOLD_SEC or (p[1] == fg == self.fg_seen and self.fg_since - p[2] < HOLD_SEC)]
        if len(fresh) < len(self.pending):
            self.pending = fresh
            log.info("保留の文字を貼らずに終えた（%s 秒の間に窓が戻らなかった）", HOLD_SEC)
            self.tell("元の窓に戻らなかったので、貼りませんでした（設定・履歴の窓の「履歴」から写せます）")
        ready = [p for p in self.pending if p[1] == fg]
        if not ready or not self.settled(fg) or self.recording or self.held:
            return
        status = self.deliver("".join(p[0] for p in ready), fg, keep_on_fail=False)
        if status != PASTE_LEFT:  # 貼る直前にまた窓が変わった時だけ、持ち続ける
            self.pending = [p for p in self.pending if p[1] != fg]
            log.info("保留の文字の結果: %s", status)
        else:
            self.fg_since = time.monotonic()  # 待ちを数え直す

    def show_notice(self, msg):
        self.notice, self.notice_until = msg, time.monotonic() + NOTICE_SEC

    def deliver(self, text, hwnd, keep_on_fail=True):
        """窓 hwnd へ貼る。hwnd が None（話し始めた窓が分からない）なら、貼らずにクリップボードへ置く。"""
        try:
            if hwnd is None:
                status = PASTE_NO_TARGET if copy_private(text) is not None else PASTE_RACED
            else:  # Ctrl+V を送る直前にも、もう一度窓を確かめる（置いている間に移った窓へ貼らない）
                status = insert_text(text, target_ok=lambda: self.same_window(hwnd), keep_on_fail=keep_on_fail)
            if status == PASTE_NO_TARGET:
                self.show_notice("クリップボードに残しました")
                self.tell("貼る先の窓が分からないので、クリップボードへ入れました（Ctrl+V で貼れます）")
            elif status == PASTE_KEYS_FAILED_HELD:
                self.tell("貼り付けのキーを送れませんでした（設定・履歴の窓の「履歴」から写せます）")
            elif status == PASTE_KEYS_FAILED:
                log.warning("Windows が Ctrl+V の送信を拒んだ（管理者の窓など）")
                self.show_notice("クリップボードに残しました")
                self.tell("貼り付けのキーを送れませんでした。文字はクリップボードにあります（Ctrl+V で貼れます）")
            elif status == PASTE_RACED:
                self.tell("ほかのコピーと重なったので、貼りませんでした（設定・履歴の窓の「履歴」から写せます）")
            return status
        except ClipboardError as e:
            log.warning("クリップボードに置けなかったので貼らなかった: %s", e)
            self.tell("クリップボードに置けなかったので、貼りませんでした（設定・履歴の窓の「履歴」から写せます）")
            return f"見送り（クリップボードに置けない: {e}）"
        except Exception as e:
            log.exception("貼り付けに失敗")
            return f"例外: {e!r}"


def pause_for_update(app, sleep=time.sleep):
    """新しい録音を止め、話した分を文字にし終わるまで待つ（最長 90 秒）。待ちきれなければ False。"""
    app.updating = True
    for _ in range(900):
        if not (app.recording or app.held or app.jobs.unfinished_tasks):  # 持っている文字は、もう履歴にある
            return True
        sleep(0.1)
    return False


def resume_after_update(app):
    app.updating = False


def make_updater(app, base=BASE):
    """アプリの中からの更新。インストーラーで入れた物だけで働く（開発中の物は None）。"""
    if not ((base / "start.pyw").exists() and (base / ".onsei-nyuryoku-install").exists()):
        return None
    import updater
    up = updater.Updater(base, enabled=lambda: app.cfg.get("update_check", True), tell=app.tell)
    up.prepare, up.finish = lambda: pause_for_update(app), lambda: resume_after_update(app)
    return up


def make_image(color):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((6, 6, 58, 58), fill=color)
    return img


COLORS = {"読み込み中": "gray", "待機": "#2e9d4f", "録音中": "#e03131", "変換中": "#f08c00"}


def main():
    import keyboard
    import pystray
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "onsei.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    mutex = acquire_single_instance()  # 二重起動を防ぐ。終了まで持ち続ける
    if mutex is None:
        log.info("音声入力アプリ は既に起動しているので終了")
        return
    cfg, scan_codes, cfg_problem = load_config_checked(CONFIG_PATH, keyboard.key_to_scan_codes)
    if cfg_problem:  # 起動は止めない（既定に戻して動かす）
        log.warning("設定を既定に戻した: %s", cfg_problem)
    key = {"match": key_matcher(cfg["hotkey"], scan_codes)}
    try:
        ensure_sounds()
    except Exception:
        log.exception("音のファイルを作れなかった")
    app = App(cfg)
    gui_requests = queue.Queue()  # GUI のスレッドへの頼みごと（tk はそのスレッドだけで触る）

    def apply_hotkey(hotkey):
        """設定の「キーを登録」から。config に書き、その場でキーの判定を付け替える。"""
        scan_codes = set(keyboard.key_to_scan_codes(hotkey))  # 使えない名前ならここで例外
        settings.update_config(CONFIG_PATH, {"hotkey": hotkey})
        new = load_config()  # suppress の既定（無変換・変換なら止める）を決め直す
        cfg["hotkey"], cfg["suppress"] = new["hotkey"], new["suppress"]
        app.held = app.wait_up = False
        key["match"] = key_matcher(hotkey, scan_codes)
        log.info("録音のキーを %s に変更 suppress=%s", hotkey, cfg["suppress"])
        app.update()

    update = make_updater(app)
    venv_pythonw = BASE / "runtime" / "venv" / "Scripts" / "pythonw.exe"
    ctx = type("Ctx", (), dict(app=app, config_path=CONFIG_PATH, dict_path=DICT_PATH, log_dir=LOG_DIR,
                               startup_target=venv_pythonw, workdir=BASE, apply_hotkey=staticmethod(apply_hotkey),
                               find_model=staticmethod(find_model), updater=update,
                               copy_text=staticmethod(copy_private)))  # 履歴の「コピー」も、履歴・同期に載せない

    def open_settings(tab):
        return lambda *_: gui_requests.put(lambda root: settings.open_window(root, ctx, tab))

    def refresh():
        s = app.state()
        icon.icon = make_image(COLORS[s])
        icon.title = f"音声入力アプリ: {s}（{app.device}・{settings.key_label(cfg['hotkey'])}）"

    def quit_app(icon_, _item):
        keyboard.unhook_all()
        app.shutdown_mute()  # 録音中に終了しても PC の音を元に戻す
        icon_.stop()

    menu = pystray.Menu(
        pystray.MenuItem("設定・履歴…", open_settings("履歴"), default=True),  # アイコンのクリックでも開く
        pystray.MenuItem("辞書を編集…", open_settings("辞書")),
        pystray.MenuItem("記録フォルダを開く", lambda *_: os.startfile(LOG_DIR)),
        pystray.MenuItem("終了", quit_app),
    )
    icon = pystray.Icon("onsei", make_image(COLORS["読み込み中"]), "音声入力アプリ: 読み込み中", menu)
    app.on_state = refresh
    app.notify = lambda msg: icon.notify(msg, "音声入力アプリ")

    def startup(icon_):
        icon_.visible = True
        log.info("トレイ表示")
        if update:
            update.start(update.loop)
        if cfg_problem:
            app.tell(f"設定を読めなかったので、初めの設定で動かします（録音のキー: {settings.key_label(cfg['hotkey'])}）")
        # 録音中の表示は常に作り、出すかどうかは設定（overlay）を毎回見る
        threading.Thread(target=run_gui, args=(Overlay(app.view), gui_requests), daemon=True).start()
        try:
            app.model, app.device = load_model(cfg["model"])
        except Exception:
            log.exception("モデルの読み込みに失敗")
            icon_.title = "音声入力アプリ: モデルの読み込みに失敗（記録\\onsei.log）"
            return
        log.info("モデル読み込み完了 %s %s キー=%s suppress=%s", cfg["model"], app.device, cfg["hotkey"],
                 cfg["suppress"])
        app.update()
        threading.Thread(target=app.event_loop, daemon=True).start()
        threading.Thread(target=app.work_loop, daemon=True).start()
        keyboard.hook(lambda ev: app.hook(ev, key["match"]), suppress=True)  # 止めるかどうかは戻り値で決まる

    try:
        icon.run(setup=startup)
    finally:
        app.shutdown_mute()
    log.info("終了")


if __name__ == "__main__":
    main()
