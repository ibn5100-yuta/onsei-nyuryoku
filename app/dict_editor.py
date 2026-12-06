"""辞書（辞書.txt・1 行 1 語・UTF-8）の読み書きと、編集の画面。"""
import os
from pathlib import Path


def read_words(path):
    if not Path(path).exists():
        return []
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    return [w.strip() for w in lines if w.strip()]


def save_words(path, words):
    """一時ファイルに書いてから置き換える（途中で落ちても、元の辞書か新しい方のどちらかが残る）。"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(w + "\n" for w in words), encoding="utf-8")
    os.replace(tmp, path)


def add_word(path, word):
    """語を足して保存する。戻り値 = (足せたか・理由, 今の語の一覧)。空・重複は足さない。"""
    word = word.strip()
    words = read_words(path)
    if not word:
        return "空の語は追加できません", words
    if word in words:
        return f"「{word}」はもう登録されています", words
    words.append(word)
    save_words(path, words)
    return "", words


def remove_word(path, word):
    words = read_words(path)
    if word in words:
        words.remove(word)
        save_words(path, words)
    return words


def build_frame(parent, path):
    """辞書の画面を parent（設定・履歴の窓の「辞書」タブ）の中に作る。GUI のスレッドから呼ぶ。"""
    import tkinter as tk
    font = ("Yu Gothic UI", 11)
    tk.Label(parent, font=font, anchor="w", justify="left",
             text="聞き間違えやすい言葉（人の名前・専門用語など）を登録すると、正しく書かれやすくなります。").pack(
        fill="x", padx=10, pady=(10, 0))
    top = tk.Frame(parent)
    top.pack(fill="x", padx=10, pady=(6, 4))
    entry = tk.Entry(top, font=font, width=22)
    entry.pack(side="left", fill="x", expand=True)
    tk.Button(top, text="追加", font=font, width=6, command=lambda: add()).pack(side="left", padx=(6, 0))

    msg = tk.Label(parent, font=font, fg="#c92a2a", anchor="w")
    msg.pack(fill="x", padx=10)
    mid = tk.Frame(parent)
    mid.pack(fill="both", expand=True, padx=10)
    box = tk.Listbox(mid, font=font, height=12, activestyle="none")
    bar = tk.Scrollbar(mid, command=box.yview)
    box.config(yscrollcommand=bar.set)
    box.pack(side="left", fill="both", expand=True)
    bar.pack(side="left", fill="y")

    bottom = tk.Frame(parent)
    bottom.pack(fill="x", padx=10, pady=(4, 10))
    count = tk.Label(bottom, font=font, anchor="w")
    count.pack(side="left")
    tk.Button(bottom, text="選んだ語を削除", font=font, command=lambda: delete()).pack(side="right")

    def show(words):
        box.delete(0, "end")
        for w in words:
            box.insert("end", w)
        count.config(text=f"登録数: {len(words)} 語（次の発話から効きます）")

    def add(_event=None):
        reason, words = add_word(path, entry.get())
        msg.config(text=reason)
        if not reason:
            entry.delete(0, "end")
            show(words)
            box.see("end")

    def delete():
        sel = box.curselection()
        if sel:
            show(remove_word(path, box.get(sel[0])))
            msg.config(text="")

    entry.bind("<Return>", add)
    show(read_words(path))
    return entry
