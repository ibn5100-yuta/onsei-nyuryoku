"""声を文字にする AI（モデル）の版を、作者が確かめた版（Hugging Face のコミット）に固定する。
取得（インストーラーの setup_helper.py）と読み込み（本体の load_model）の両方がここを見る。
新しい版にする時は、作者の PC で確かめてから、ここのコミットを書き換える。
ここに無いモデル（設定で別のモデルにした時）は固定しない（None＝取得済みの物を使う）。"""

MODEL_REVISIONS = {
    "large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",  # mobiuslabsgmbh/faster-whisper-large-v3-turbo
    "small": "536b0662742c02347bc0e980a01041f333bce120",           # Systran/faster-whisper-small
}


def revision_for(name):
    return MODEL_REVISIONS.get(name)
