# -*- coding: utf-8 -*-
"""
조식이 들어간 기존 게시물 정리 (대표 지시 2026-12-28)

스레드·인스타그램·페이스북 계정에 올라가 있는 글을 전부 읽어,
본문에 '조식' 또는 '세미뷔페'가 들어간 글을 찾는다.
  DRY_RUN=true  → 찾기만 하고 목록을 출력한다 (기본값)
  DRY_RUN=false → 찾은 글을 삭제한다
삭제는 되돌릴 수 없다. 결과는 한 줄에 하나씩 RESULT {json} 으로 출력한다.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

KEYWORD = re.compile(r"조식|세미\s*뷔페")
DRY_RUN = os.environ.get("DRY_RUN", "true").strip().lower() != "false"
ONLY = [c.strip() for c in os.environ.get("CHANNELS", "threads,instagram,facebook").split(",") if c.strip()]


def call(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RuntimeError("HTTP " + str(e.code) + ": " + body[:400]) from e


def list_all(first_url, text_key):
    items, url, pages = [], first_url, 0
    while url and pages < 100:
        res = call(url)
        for it in res.get("data", []):
            items.append(it)
        url = (res.get("paging") or {}).get("next")
        pages += 1
        time.sleep(0.3)
    return items


CHANNELS = {
    "threads": {
        "token": "THREADS_ACCESS_TOKEN",
        "list": "https://graph.threads.net/v1.0/me/threads?fields=id,text,permalink,timestamp&limit=100&access_token={t}",
        "delete": "https://graph.threads.net/v1.0/{id}?access_token={t}",
        "text": "text", "link": "permalink", "time": "timestamp",
    },
    "instagram": {
        "token": "INSTAGRAM_ACCESS_TOKEN",
        "list": "https://graph.instagram.com/v21.0/me/media?fields=id,caption,permalink,timestamp&limit=100&access_token={t}",
        "delete": "https://graph.instagram.com/v21.0/{id}?access_token={t}",
        "text": "caption", "link": "permalink", "time": "timestamp",
    },
    "facebook": {
        "token": "FB_PAGE_ACCESS_TOKEN",
        "list": "https://graph.facebook.com/v21.0/me/posts?fields=id,message,permalink_url,created_time&limit=100&access_token={t}",
        "delete": "https://graph.facebook.com/v21.0/{id}?access_token={t}",
        "text": "message", "link": "permalink_url", "time": "created_time",
    },
}


def main():
    print("모드:", "찾기만(DRY_RUN)" if DRY_RUN else "삭제 실행")
    for name in ONLY:
        ch = CHANNELS[name]
        token = urllib.parse.quote(os.environ.get(ch["token"], ""), safe="")
        if not token:
            print("RESULT " + json.dumps({"channel": name, "error": "토큰 없음"}, ensure_ascii=False))
            continue
        try:
            posts = list_all(ch["list"].format(t=token), ch["text"])
        except Exception as e:
            print("RESULT " + json.dumps({"channel": name, "error": "목록 읽기 실패: " + str(e)}, ensure_ascii=False))
            continue
        hits = [p for p in posts if KEYWORD.search(p.get(ch["text"]) or "")]
        print("RESULT " + json.dumps({"channel": name, "total": len(posts), "matched": len(hits)}, ensure_ascii=False))
        for p in hits:
            row = {
                "channel": name, "id": p["id"], "at": p.get(ch["time"]), "link": p.get(ch["link"]),
                "first_line": (p.get(ch["text"]) or "").strip().split("\n")[0][:60],
            }
            if DRY_RUN:
                row["status"] = "found"
            else:
                try:
                    res = call(ch["delete"].format(id=p["id"], t=token), method="DELETE")
                    row["status"] = "deleted" if res.get("success") in (True, "true") else "unknown: " + json.dumps(res)[:200]
                except Exception as e:
                    row["status"] = "failed: " + str(e)[:300]
                time.sleep(1)
            print("RESULT " + json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
