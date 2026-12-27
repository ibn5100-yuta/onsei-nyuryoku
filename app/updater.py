"""新しい版を調べて、本人がボタンを押した時だけ更新する（インストーラーで入れた物だけで働く）。
通信するのは、GitHub の公開ページに「いちばん新しい版は何か」を聞く時と、更新の ZIP を落とす時だけ。声・文字・設定は送らない。"""
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from version import VERSION

log = logging.getLogger("onsei")

REPO = "ibn5100-yuta/onsei-nyuryoku"
RELEASES_URL = f"https://github.com/{REPO}/releases"          # 今までの変更の一覧
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
FIRST_CHECK_SEC = 15          # 起動してから最初に調べるまで（モデルの読み込みとぶつけない）
CHECK_EVERY_SEC = 24 * 3600
MAX_ZIP = 50 * 1024 * 1024    # 配布物は 1 MB も無い。これより大きければ想定外として止める


class UpdateError(Exception):
    """画面にそのまま出せる文を持つ失敗。"""


def parse_version(text):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(text).strip())
    return tuple(int(n) for n in m.groups()) if m else None


def http_get(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "onsei-nyuryoku-updater",
                                               "Accept": "application/vnd.github+json, application/octet-stream"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("落とした物が大きすぎるので、中止しました")
    return data


def pick_release(data, current=VERSION):
    """GitHub の返事 → 新しい版の {version, notes, url, sha256}。今より新しくなければ None。新しいのに使えなければ UpdateError。"""
    new = parse_version(data.get("tag_name", ""))
    if new is None or new <= parse_version(current) or data.get("draft") or data.get("prerelease"):
        return None
    version = ".".join(map(str, new))
    for a in data.get("assets", []):
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest")))
        url = str(a.get("browser_download_url"))
        if a.get("name") == f"onsei-nyuryoku-{version}.zip" and digest and url.startswith(f"{RELEASES_URL}/download/"):
            return {"version": version, "notes": str(data.get("body") or "").replace("\r\n", "\n").strip(),
                    "url": url, "sha256": digest.group(1)}
    # 更新に使う ZIP が付いていない・確かめる値が無い（公開の途中など）
    raise UpdateError(f"新しい版 {version} がありますが、ここからは更新できません。GitHub のページから入れ直してください")


def unpack(data, release, folder):
    """ZIP の中身を確かめて folder に広げ、インストーラーの場所を返す。"""
    if hashlib.sha256(data).hexdigest() != release["sha256"]:
        raise UpdateError("落とした物が、公開されている物と一致しませんでした。安全のため中止しました")
    folder = Path(folder).resolve()
    zip_path = folder / "update.zip"
    zip_path.write_bytes(data)
    out = folder / "files"
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not (out / name).resolve().is_relative_to(out):
                raise UpdateError("更新の中身が想定と違うので、中止しました")
        z.extractall(out)
    found = list(out.glob("installer/install.ps1")) + list(out.glob("*/installer/install.ps1"))
    if len(found) != 1:
        raise UpdateError("更新の中身が想定と違うので、中止しました")
    text = (found[0].parent.parent / "app" / "version.py").read_text(encoding="utf-8")
    if f'VERSION = "{release["version"]}"' not in text:
        raise UpdateError("更新の版の番号が合わないので、中止しました")
    return found[0]


def run_installer(script, install_dir):
    """インストーラーを別の窓で動かす（このアプリはインストーラーが閉じ、終わったら起動し直す）。"""
    # 本体の「モデルは落とさない（HF_HUB_OFFLINE）」などを引き継ぐと、新しい版で要るモデルを取れない
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("HF_")}
    return subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                      "-InstallDir", str(install_dir), "-Update"],
                     cwd=str(script.parent), env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)


class Updater:
    """調べる・落とすは別のスレッド。画面（GUI のスレッド）は message・release・busy を読むだけ。"""

    def __init__(self, install_dir, enabled=lambda: True, tell=lambda msg: None, get=http_get, run=run_installer):
        self.install_dir, self.enabled, self.tell, self.get, self.run = install_dir, enabled, tell, get, run
        self.release, self.busy, self.message = None, False, ""
        self.told = None
        self.prepare, self.finish = lambda: True, lambda: None  # 録音を止めて待つ・また使えるようにする（本体が差し替える）
        self.lock = threading.Lock()

    def _begin(self, message):
        with self.lock:
            if self.busy:
                return False
            self.busy, self.message = True, message
            return True

    def check(self, by_user=False):
        """新しい版を調べる。自動の時は、つながらなくても何も出さない。"""
        if not self._begin("新しい版を調べています…" if by_user else self.message):
            return
        try:
            self.release = pick_release(json.loads(self.get(API_URL, 2 * 1024 * 1024)))
            if self.release:
                self.message = f"新しい版 {self.release['version']} があります"
                if self.told != self.release["version"] and not by_user:
                    self.told = self.release["version"]
                    self.tell(f"新しい版 {self.told} が出ました。設定・履歴の窓の「情報」から更新できます")
            else:
                self.message = "いちばん新しい版です" if by_user else ""
        except UpdateError as e:
            self.release, self.message = None, str(e)
        except Exception as e:
            log.info("新しい版を調べられなかった: %r", e)
            if by_user:
                self.message = "調べられませんでした。インターネットにつながっているか確かめてください"
        finally:
            self.busy = False

    def update(self):
        """本人が「更新する」を押した時だけ呼ぶ。"""
        release = self.release
        if not release or not self._begin("新しい版をダウンロードしています…"):
            return
        try:
            data = self.get(release["url"], MAX_ZIP)
            script = unpack(data, release, tempfile.mkdtemp(prefix="onsei-nyuryoku-update-"))
            self.message = "話した分を文字にし終わるのを待っています…"
            if not self.prepare():
                raise UpdateError("録音か変換が終わらないので、更新を始めませんでした。少し待ってもう一度押してください")
            self.message = "更新の窓が開きます。終わると、自動で起動し直します"
            self.run(script, self.install_dir).wait()
            # うまくいけば、途中でこのアプリは閉じられる。ここへ来た＝入れ替わらなかった
            self.message = "更新できませんでした。前の版のまま使えます"
        except UpdateError as e:
            log.warning("更新を中止: %s", e)
            self.message = str(e)
        except Exception:
            log.exception("更新に失敗")
            self.message = "更新できませんでした。少し待ってもう一度押すか、GitHub のページから入れ直してください"
        finally:
            self.finish()
            self.busy = False

    def start(self, job, *args, **kw):
        threading.Thread(target=job, args=args, kwargs=kw, daemon=True).start()

    def loop(self, sleep=time.sleep):
        sleep(FIRST_CHECK_SEC)
        while True:
            if self.enabled():
                self.check()
            sleep(CHECK_EVERY_SEC)
