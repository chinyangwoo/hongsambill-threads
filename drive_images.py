# -*- coding: utf-8 -*-
"""
drive_images.py — 구글 드라이브 공유 폴더에서 사진을 무작위로 골라 공개 주소로 만든다.
(홍삼빌 스레드용, 2026-12-04)

- 폴더는 '링크가 있는 모든 사용자 - 뷰어' 로 공유돼 있어야 한다 (API 키만으로 읽는다).
- 고른 사진은 JPG로 바꿔 저장소의 캐시 폴더에 올린다. 스레드는 공개 주소의 사진만 받기 때문이다.
- 어떤 단계든 실패하면 예외를 던진다. 부르는 쪽이 예전 images/ 폴더로 돌아간다.
"""
import io
import json
import os
import random
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

DRIVE_API = "https://www.googleapis.com/drive/v3"
KST = timezone(timedelta(hours=9))
MAX_SIDE = 1440          # 긴 변 최대 픽셀
CACHE_KEEP_DAYS = 3      # 이 기간이 지난 캐시 사진은 지운다


def _get_json(url):
    with urllib.request.urlopen(url, timeout=60) as res:
        return json.loads(res.read().decode())


def list_images(folder_id, api_key):
    q = f"'{folder_id}' in parents and trashed = false and mimeType contains 'image/'"
    files, token = [], None
    while True:
        params = {"q": q, "fields": "nextPageToken,files(id,name,mimeType,size)",
                  "pageSize": 1000, "key": api_key}
        if token:
            params["pageToken"] = token
        res = _get_json(f"{DRIVE_API}/files?{urllib.parse.urlencode(params)}")
        files += res.get("files", [])
        token = res.get("nextPageToken")
        if not token:
            return files


def _download(file_id, api_key):
    url = f"{DRIVE_API}/files/{file_id}?alt=media&key={api_key}"
    with urllib.request.urlopen(url, timeout=120) as res:
        return res.read()


def _to_jpg(raw):
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))   # 휴대폰 회전 정보 반영
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88, optimize=True)
    return out.getvalue()


def _prune(cache_dir):
    cutoff = time.time() - CACHE_KEEP_DAYS * 86400
    for f in os.listdir(cache_dir):
        p = os.path.join(cache_dir, f)
        # 파일 이름이 날짜로 시작한다 (체크아웃 직후에는 수정 시각이 모두 '지금'이라 이름으로 판단)
        try:
            stamp = datetime.strptime(f[:13], "%Y%m%d_%H%M").replace(tzinfo=KST).timestamp()
        except ValueError:
            continue
        if stamp < cutoff:
            os.remove(p)


def _push(cache_dir, names, branch):
    def git(*args):
        subprocess.run(["git", *args], check=True)
    git("config", "user.name", "auto-post-bot")
    git("config", "user.email", "bot@users.noreply.github.com")
    git("add", "-A", cache_dir)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode != 0:
        git("commit", "-m", f"{cache_dir}: {', '.join(names)}")
        for attempt in range(1, 6):          # 다른 작업과 겹치면 다시 시도
            try:
                git("pull", "--rebase", "origin", branch)
                git("push", "origin", f"HEAD:{branch}")
                break
            except subprocess.CalledProcessError:
                if attempt == 5:
                    raise
                print(f"사진 푸시 실패 ({attempt}/5) — 10초 후 재시도")
                time.sleep(10)
    time.sleep(10)                           # 공개 주소에 반영될 시간


def pick(folder_id, api_key, repo, branch, cache_dir, count=3):
    """드라이브 폴더에서 count 장을 골라 (원본 파일 이름 목록, 공개 주소 목록)을 돌려준다."""
    files = list_images(folder_id, api_key)
    if len(files) < count:
        raise RuntimeError(
            f"드라이브 폴더에서 사진을 {len(files)}장만 읽었습니다 (최소 {count}장). "
            "폴더가 '링크가 있는 모든 사용자'로 공유돼 있는지 확인하세요.")
    chosen = random.sample(files, count)
    os.makedirs(cache_dir, exist_ok=True)
    _prune(cache_dir)
    stamp = datetime.now(KST).strftime("%Y%m%d_%H%M")
    names, urls = [], []
    for i, f in enumerate(chosen, 1):
        jpg = _to_jpg(_download(f["id"], api_key))
        name = f"{stamp}_{i}.jpg"
        with open(os.path.join(cache_dir, name), "wb") as fp:
            fp.write(jpg)
        names.append(name)
        urls.append(f"https://raw.githubusercontent.com/{repo}/{branch}/{cache_dir}/{name}")
        print(f"   {f['name']} → {name} ({len(jpg) // 1024} KB)")
    _push(cache_dir, names, branch)
    print(f"🖼️ 드라이브 폴더 사진 {len(files)}장 중 {count}장 선택")
    return [f["name"] for f in chosen], urls


def resolve_folder(cfg, api_key, count=3):
    """설정의 drive_folder_id 를 읽을 수 있으면 그 폴더를, 못 읽으면 drive_folder_id_fallback(예전 폴더)을 돌려준다.
    새 폴더의 공유가 풀리거나 사진이 모자라도 발행이 멈추지 않게 하는 안전장치."""
    primary, fallback = cfg.get("drive_folder_id"), cfg.get("drive_folder_id_fallback")
    try:
        n = len(list_images(primary, api_key))
        if n >= count:
            return primary
        print(f"⚠️ 새 사진 폴더에서 {n}장만 읽힘 (공유 설정 확인 필요)")
    except Exception as e:
        print("⚠️ 새 사진 폴더를 읽지 못함: " + str(e)[:150])
    if fallback:
        print("   → 예전 사진 폴더로 대체")
        return fallback
    return primary
