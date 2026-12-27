"""設定・履歴の窓（タブ: 履歴・辞書・マイク・設定）と、その裏の読み書き。
窓は GUI のスレッド（overlay.run_gui）からだけ触る。上半分の関数は GUI を使わないのでテストできる。"""
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("onsei")
STARTUP_NAME = "音声入力アプリ.lnk"
DEFAULT_MIC = "Windows の既定のマイク"
KEY_LABELS = {"right ctrl": "右 Ctrl", "left ctrl": "左 Ctrl", "right shift": "右 Shift",
              "left shift": "左 Shift", "right alt": "右 Alt", "left alt": "左 Alt"}


# ---------- 設定ファイル（変えた項目だけ書き換える） ----------
def update_config(path, changes):
    """config.json の changes の項目だけを書き換え、ほかの項目は残す。一時ファイルに書いてから置き換える。"""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    data.update(changes)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)  # 途中で落ちても、元の config.json か新しい方のどちらかが残る
    return data


# ---------- 履歴 ----------
def read_history(log_path, query=""):
    """log.jsonl を新しい順に読む。壊れた行は飛ばす。query があれば文字の部分一致で絞る。"""
    rows = []
    if Path(log_path).exists():
        for line in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("text"), str):
                rows.append(row)
    rows.reverse()
    q = query.strip().lower()
    return [r for r in rows if q in r["text"].lower()] if q else rows


# ---------- マイク ----------
def input_devices(devices, hostapi):
    """入力できる機器の (番号, 名前)。同じ機器が方式ごとに重ならないよう、既定の方式（hostapi）だけにする。"""
    return [(i, d["name"]) for i, d in enumerate(devices)
            if d["max_input_channels"] > 0 and d["hostapi"] == hostapi
            and "マッパー" not in d["name"] and "Mapper" not in d["name"]]


def mic_index(name, devices, hostapi):
    """マイクの名前 → 機器の番号。名前が空・見つからない時は None（＝Windows の既定のマイク）。"""
    if not name:
        return None
    for i, n in input_devices(devices, hostapi):
        if n == name:
            return i
    return None


def find_mic(name):
    import sounddevice as sd
    return mic_index(name, sd.query_devices(), sd.default.hostapi)


# ---------- PC の起動時に立ち上げる（スタートアップのショートカット） ----------
def startup_folder():
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_enabled(folder):
    return (Path(folder) / STARTUP_NAME).exists()


def set_startup(enabled, folder, target, args, workdir):
    """入なら同じ名前のショートカットを作る（あれば上書き＝二重に作らない）。切なら消す。"""
    lnk = Path(folder) / STARTUP_NAME
    if not enabled:
        if lnk.exists():
            lnk.unlink()
        return
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()  # GUI のスレッドから呼ぶため
    s = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(lnk))
    s.TargetPath, s.Arguments, s.WorkingDirectory = str(target), args, str(workdir)
    s.Save()


# ---------- 録音のキー ----------
def hotkey_from_name(name):
    """キーの信号の名前 → config の hotkey。Esc は取り消し（None）。左右のあるキーは左右を残す。"""
    name = (name or "").strip().lower()
    if not name or name == "esc":
        return None
    if name in ("ctrl", "shift", "alt"):  # keyboard ライブラリは左のキーを "ctrl" と呼ぶ
        return "left " + name
    return name


def key_label(hotkey):
    return KEY_LABELS.get(hotkey, hotkey)


# ---------- 窓（GUI のスレッドだけで扱う） ----------
_window = [None]
TABS = ["履歴", "辞書", "マイク", "設定", "情報"]


def tell_still_running(app):
    """窓を × で閉じても終了しない事を、起動してから 1 回だけ知らせる（トレイのアイコンは「∧」の中に隠れやすい）。"""
    if not getattr(app, "told_still_running", False):
        app.told_still_running = True
        app.tell("窓を閉じました。終了はしていません。画面右下のトレイ（見えなければ「^」の中）で動いています。終了は、アイコンを右クリック→「終了」")


def info_rows(ctx):
    """「情報」タブに出す行 [(見出し, 文字, 「開く」で開くフォルダ or None)]。"""
    from version import VERSION
    app = ctx.app
    state = "読み込み中" if app.device == "?" else f"{app.device} で動作中"
    try:
        model = Path(ctx.find_model(app.cfg["model"]))
    except Exception:
        log.exception("モデルの保存先が分からなかった")
        model = None
    return [
        ("バージョン", VERSION, None),
        ("声を文字にするモデル", f"Whisper {app.cfg['model']}（{state}）", None),
        ("モデルの保存先", str(model) if model else "見つかりませんでした", model),
        ("録音と履歴の保存先", str(ctx.log_dir), Path(ctx.log_dir)),
        ("辞書のファイル", str(ctx.dict_path), Path(ctx.dict_path).parent),
        ("設定のファイル", str(ctx.config_path), Path(ctx.config_path).parent),
    ]


def copy_history_text(ctx, text):
    """履歴の文字をクリップボードへ。Windows の履歴（Win+V）と同期に載せない印を付ける（ctx.copy_text）。
    印を付けられない時は置かない（tk のクリップボードへは逃がさない）。戻り値 = 窓に出す文。"""
    try:
        if ctx.copy_text(text) is None:  # 置いた直後に別のコピーが割り込んだ（今のクリップボードは別の文字）
            return "コピーできませんでした（ほかのコピーと重なりました。もう一度押してください）"
        return "コピーしました"
    except Exception:
        log.exception("履歴の文字をクリップボードに置けなかった")
        return "コピーできませんでした（ほかのアプリがクリップボードを使用中かもしれません。少し待ってもう一度）"


def open_window(root, ctx, tab="履歴"):
    """設定・履歴の窓を開いて tab を選ぶ。開いていれば前に出すだけ。
    ctx: app（音声入力アプリ）・config_path・dict_path・log_dir・startup_target・workdir・apply_hotkey を持つもの。"""
    win = _window[0]
    if win is not None and win.winfo_exists():
        win.deiconify()
        win.lift()
        win.focus_force()
        win.notebook.select(TABS.index(tab))
        return win
    import tkinter as tk
    from tkinter import ttk
    import dict_editor
    import overlay
    before = overlay.foreground()  # 閉じた時、見えない土台ではなくこの窓へ前面を返すため
    win = tk.Toplevel(root)
    win.title("音声入力アプリ 設定・履歴")
    win.geometry("640x700")
    _window[0] = win
    ttk.Style(win).configure("TNotebook.Tab", font=("Yu Gothic UI", 11), padding=(14, 4))
    nb = ttk.Notebook(win)
    nb.pack(fill="both", expand=True, padx=6, pady=6)
    win.notebook = nb
    frames = {}
    for name in TABS:
        frames[name] = tk.Frame(nb)
        nb.add(frames[name], text=name)
    refresh_history = _history_tab(frames["履歴"], ctx)
    dict_editor.build_frame(frames["辞書"], ctx.dict_path)
    mic = _MicTab(frames["マイク"], ctx)
    _settings_tab(frames["設定"], ctx)
    refresh_info = _info_tab(frames["情報"], ctx)

    def on_tab(_event=None):
        name = TABS[nb.index("current")]
        mic.set_active(name == "マイク")  # 音量の棒は、このタブを開いている間だけ
        if name == "履歴":
            refresh_history()
        if name == "情報":
            refresh_info()
    nb.bind("<<NotebookTabChanged>>", on_tab)

    def on_close():
        mic.set_active(False)
        ctx.app.capture = None
        win.destroy()  # 閉じるのは窓だけ。アプリはトレイに残る
        root.after(50, lambda: overlay.give_back_focus(before))
        tell_still_running(ctx.app)
    win.protocol("WM_DELETE_WINDOW", on_close)
    win.close = on_close
    nb.select(TABS.index(tab))
    win.lift()
    win.focus_force()
    return win


FONT = ("Yu Gothic UI", 11)


def _history_tab(parent, ctx):
    import tkinter as tk
    from tkinter import ttk
    top = tk.Frame(parent)
    top.pack(fill="x", padx=10, pady=(10, 4))
    tk.Label(top, text="探す:", font=FONT).pack(side="left")
    query = tk.StringVar()
    tk.Entry(top, textvariable=query, font=FONT).pack(side="left", fill="x", expand=True, padx=6)
    tk.Button(top, text="更新", font=FONT, command=lambda: refresh()).pack(side="left")

    mid = tk.Frame(parent)
    mid.pack(fill="both", expand=True, padx=10)
    ttk.Style(parent).configure("Treeview", font=FONT, rowheight=26)
    tree = ttk.Treeview(mid, columns=("time", "sec", "text"), show="headings", selectmode="browse")
    for col, title, width, stretch in (("time", "時刻", 110, False), ("sec", "長さ", 60, False),
                                       ("text", "話した言葉", 400, True)):
        tree.heading(col, text=title)
        tree.column(col, width=width, stretch=stretch)
    bar = ttk.Scrollbar(mid, command=tree.yview)
    tree.config(yscrollcommand=bar.set)
    tree.pack(side="left", fill="both", expand=True)
    bar.pack(side="left", fill="y")

    bottom = tk.Frame(parent)
    bottom.pack(fill="x", padx=10, pady=(4, 10))
    msg = tk.Label(bottom, font=FONT, anchor="w")
    msg.pack(side="left")
    tk.Button(bottom, text="記録フォルダを開く", font=FONT,
              command=lambda: os.startfile(ctx.log_dir)).pack(side="right")
    tk.Button(bottom, text="録音を再生", font=FONT, command=lambda: play()).pack(side="right", padx=6)
    tk.Button(bottom, text="コピー", font=FONT, command=lambda: copy()).pack(side="right")
    rows = []

    def refresh():
        rows[:] = read_history(Path(ctx.log_dir) / "log.jsonl", query.get())
        tree.delete(*tree.get_children())
        for i, r in enumerate(rows):
            t = str(r.get("time", ""))
            tree.insert("", "end", iid=str(i), values=(t[5:16].replace("-", "/").replace("T", " "),
                                                       f"{r.get('audio_sec', '')}秒", r["text"]))
        msg.config(text=f"{len(rows)} 件")

    def selected():
        sel = tree.selection()
        return rows[int(sel[0])] if sel else None

    def copy():
        r = selected()
        if r:
            msg.config(text=copy_history_text(ctx, r["text"]))

    def play():
        import winsound
        r = selected()
        if r and r.get("wav"):
            winsound.PlaySound(str(Path(ctx.log_dir) / r["wav"]),
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)

    query.trace_add("write", lambda *_: refresh())
    refresh()
    return refresh


class _MicTab:
    def __init__(self, parent, ctx):
        import tkinter as tk
        from tkinter import ttk
        import sounddevice as sd
        self.ctx, self.parent, self.stream, self.level = ctx, parent, None, 0.0
        tk.Label(parent, text="使うマイクを選んでください（次に録音する時から使います）", font=FONT,
                 anchor="w").pack(fill="x", padx=10, pady=(12, 4))
        self.devices = input_devices(sd.query_devices(), sd.default.hostapi)
        names = [DEFAULT_MIC] + [n for _, n in self.devices]
        self.choice = tk.StringVar(value=ctx.app.cfg.get("mic") or DEFAULT_MIC)
        box = ttk.Combobox(parent, textvariable=self.choice, values=names, state="readonly", font=FONT, width=40)
        box.pack(anchor="w", padx=10)
        box.bind("<<ComboboxSelected>>", lambda _e: self.choose())
        tk.Label(parent, text="声を出して、下の棒が動けばマイクに声が届いています", font=FONT,
                 anchor="w").pack(fill="x", padx=10, pady=(18, 4))
        self.canvas = tk.Canvas(parent, width=360, height=18, bg="#3c3c3c", highlightthickness=0)
        self.canvas.pack(anchor="w", padx=10)
        self.bar = self.canvas.create_rectangle(0, 0, 0, 18, fill="#40c057", width=0)
        self.note = tk.Label(parent, font=FONT, anchor="w", fg="#666666")
        self.note.pack(fill="x", padx=10, pady=4)
        self.active = False

    def choose(self):
        name = self.choice.get()
        mic = None if name == DEFAULT_MIC else name
        update_config(self.ctx.config_path, {"mic": mic})
        self.ctx.app.cfg["mic"] = mic
        if self.active:  # 選び直したマイクで確認の録音をやり直す
            self.close()

    def set_active(self, active):
        self.active = active
        if active:
            self.tick()
        else:
            self.close()

    def close(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    def tick(self):
        """100 ミリ秒ごと。本人が録音している間は確認の録音を止め、音声入力アプリ の録音の音量を出す（ぶつからないように）。"""
        if not self.active or not self.canvas.winfo_exists():
            self.close()
            return
        from overlay import level_ratio
        try:
            if self.ctx.app.recording:
                self.close()
                level, note = self.ctx.app.level, "録音中です"
            else:
                if self.stream is None:
                    self.open()
                level, note = self.level, ""
        except Exception:
            log.exception("マイクの確認に失敗")
            self.close()
            level, note = 0.0, "このマイクは使えませんでした"
        self.canvas.coords(self.bar, 0, 0, int(360 * level_ratio(level)), 18)
        self.note.config(text=note)
        self.parent.after(100, self.tick)

    def open(self):
        import numpy as np
        import sounddevice as sd

        def on_audio(data, *_):
            self.level = float(np.sqrt(np.mean(data ** 2)))
        self.level = 0.0
        self.stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32", callback=on_audio,
                                     device=find_mic(self.ctx.app.cfg.get("mic")))
        self.stream.start()


def _update_box(parent, ctx):
    """「情報」タブの上: 変更の一覧を開く・新しい版を調べる・直した事を見て更新する。"""
    import tkinter as tk
    import webbrowser
    from updater import RELEASES_URL
    row = tk.Frame(parent)
    row.pack(fill="x")
    tk.Button(row, text="今までの変更の一覧（GitHub）", font=FONT,
              command=lambda: webbrowser.open(RELEASES_URL)).pack(side="left")
    up = getattr(ctx, "updater", None)
    if up is None:  # 開発中の物（インストーラーで入れていない）では、更新は出さない
        return
    check = tk.Button(row, text="新しい版を調べる", font=FONT, command=lambda: up.start(up.check, by_user=True))
    check.pack(side="left", padx=8)
    msg = tk.Label(parent, font=FONT, anchor="w", fg="#1864ab", wraplength=580, justify="left")
    msg.pack(fill="x", pady=(4, 0))
    notes = tk.Text(parent, font=FONT, height=5, wrap="word")
    go = tk.Button(parent, font=(FONT[0], FONT[1], "bold"), command=lambda: up.start(up.update))
    shown = [None]

    def tick():
        if not parent.winfo_exists():
            return
        msg.config(text=up.message)
        check.config(state="disabled" if up.busy else "normal")
        go.config(state="disabled" if up.busy else "normal")
        r = up.release
        if r != shown[0]:
            shown[0] = r
            notes.pack_forget()
            go.pack_forget()
            if r:
                notes.config(state="normal")
                notes.delete("1.0", "end")
                notes.insert("1.0", r["notes"] or "（説明はありません）")
                notes.config(state="disabled")
                notes.pack(fill="x", pady=4)
                go.config(text=f"{r['version']} に更新する（数分間、使えなくなります）")
                go.pack(anchor="w")
        parent.after(300, tick)
    tick()


def _info_tab(parent, ctx):
    import tkinter as tk
    top = tk.Frame(parent)
    top.pack(fill="x", padx=12, pady=(8, 0))
    _update_box(top, ctx)
    box = tk.Frame(parent)
    box.pack(fill="both", expand=True, padx=12, pady=6)

    def refresh():
        for w in box.winfo_children():
            w.destroy()
        for label, value, folder in info_rows(ctx):
            tk.Label(box, text=label, font=(FONT[0], FONT[1], "bold"), anchor="w").pack(fill="x", pady=(8, 0))
            row = tk.Frame(box)
            row.pack(fill="x")
            if folder is not None:
                tk.Button(row, text="開く", font=FONT, command=lambda f=folder: os.startfile(f)).pack(side="right", padx=(8, 0))
            text = tk.Entry(row, font=FONT, relief="flat")  # 長い場所も、選んで写せて、横に送れる
            text.insert(0, value)
            text.config(state="readonly")
            text.pack(side="left", fill="x", expand=True)
    return refresh


def _settings_tab(parent, ctx):
    import tkinter as tk
    app = ctx.app
    pad = {"padx": 12, "pady": (10, 0), "anchor": "w"}

    # ① 録音のキー
    tk.Label(parent, text="録音のキー（押している間だけ録音します）", font=FONT).pack(**pad)
    row = tk.Frame(parent)
    row.pack(fill="x", padx=24, pady=4)
    key_text = tk.Label(row, font=(FONT[0], 12, "bold"), text=key_label(app.cfg["hotkey"]), width=12, anchor="w")
    key_text.pack(side="left")
    key_msg = tk.Label(parent, font=FONT, anchor="w", fg="#1864ab")
    pending = []

    def start_capture():
        pending.clear()
        app.capture = pending.append  # キーの監視のスレッドが、次に押されたキーの名前をここへ入れる
        key_msg.config(text="登録したいキーを押してください（Esc で取り消し）")
        wait()

    def wait():
        if not parent.winfo_exists():
            return
        if not pending:
            if app.capture is not None:
                parent.after(100, wait)
            return
        hotkey = hotkey_from_name(pending[0])
        if hotkey is None:
            key_msg.config(text="取り消しました")
            return
        try:
            ctx.apply_hotkey(hotkey)
        except Exception:
            log.exception("キーを登録できなかった")
            key_msg.config(text="このキーは使えませんでした")
            return
        key_text.config(text=key_label(hotkey))
        key_msg.config(text=f"「{key_label(hotkey)}」を登録しました（すぐ使えます）")
    tk.Button(row, text="キーを登録", font=FONT, command=start_capture).pack(side="left")
    key_msg.pack(fill="x", padx=24)

    # ②③④ 入・切
    def check(text, on_change):
        var = tk.BooleanVar(value=on_change(None))
        tk.Checkbutton(parent, text=text, variable=var, font=FONT,
                       command=lambda: on_change(var.get())).pack(**pad)

    def cfg_flag(key, default=True):
        def change(value):
            if value is None:
                return bool(app.cfg.get(key, default))
            update_config(ctx.config_path, {key: value})
            app.cfg[key] = value
        return change

    def startup(value):
        folder = startup_folder()
        if value is None:
            return startup_enabled(folder)
        set_startup(value, folder, ctx.startup_target, "start.pyw", ctx.workdir)

    check("録音の始まりと終わりに音を鳴らす", cfg_flag("sound"))
    check("録音中は画面の下に表示を出す", cfg_flag("overlay"))
    check("録音中は PC の音を消す", cfg_flag("mute_while_recording", False))
    check("PC の起動時に音声入力アプリを立ち上げる", startup)
    if getattr(ctx, "updater", None):
        check("新しい版が出たら知らせる（GitHub に新しい版があるかだけを聞きます）", cfg_flag("update_check"))

    # ⑤ 録音の最長秒数
    row2 = tk.Frame(parent)
    row2.pack(fill="x", padx=12, pady=(12, 0))
    tk.Label(row2, text="1 回の録音の最長（秒）:", font=FONT).pack(side="left")
    secs = tk.StringVar(value=str(app.cfg.get("max_record_sec", 60)))

    def save_secs(*_):
        try:
            value = max(5, min(600, int(secs.get())))
        except ValueError:
            return
        update_config(ctx.config_path, {"max_record_sec": value})
        app.cfg["max_record_sec"] = value
    spin = tk.Spinbox(row2, from_=5, to=600, increment=5, textvariable=secs, width=6, font=FONT, command=save_secs)
    spin.pack(side="left", padx=6)
    spin.bind("<FocusOut>", save_secs)
    spin.bind("<Return>", save_secs)
