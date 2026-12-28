# -*- coding: utf-8 -*-
"""
홍삼빌호텔 스레드(Threads) 완전 자동 포스팅 앱  v2 (후킹 강화판)
==================================================================
v1 대비 바뀐 점
  ① 글 길이 480자 → 330자 (약 70%). 첫 줄 42자 제한.
  ② 훅(hook) 유형 8종을 매 회차 하나씩 '강제 지정'해서 첫 줄을 만든다.
  ③ 게시 후 조회수를 Threads API로 자동 수집 → 훅 유형별 평균 조회수 계산
     → 성과 좋은 훅에 가중치를 주고 25%는 새 훅을 실험한다 (자가 학습).
  ④ 생성된 글을 규칙(길이·줄바꿈·금지어·첫줄)으로 검사해서 불합격이면 재생성.

v2.1 (2026-10-06) 빈 글 게시 방지
  - Claude 가 빈 응답을 주면 후보에서 빼고 다시 요청한다. (기존에는 빈 글이
    '문제 1건'으로 계산돼 오히려 최선안으로 뽑혀 사진만 게시되는 일이 있었음)
  - 끝까지 글이 안 나오면 사진만 올리지 않고 그 회차를 실패 처리한다.
  - Claude API 일시 오류(과부하 등)는 잠깐 쉬었다가 자동 재시도한다.

v2.2 (2026-10-06) "게시됐다는데 계정에서 안 보임" 진단 기능
  - 실행할 때마다 이 토큰이 실제로 연결된 스레드 계정(@아이디)을 확인해 기록한다.
  - 게시글마다 바로 열어볼 수 있는 주소(permalink)를 posted_log.json 에 남긴다.
  - 최근 글 15개도 주소를 채워 넣고, 조회가 안 되는 글은 '조회 실패'로 표시한다.
  - 오류 메시지에 토큰이 섞여 나오지 않도록 가린다.

v2.3 (2026-10-15) 댓글 유도 강화
  - Claude 의 '생각(thinking)' 단계가 토큰을 다 써서 글이 비던 문제 수정.
  - 게시물마다 조회수와 함께 '댓글 수'도 수집한다.
  - 댓글 유도 방식(CTA)도 훅처럼 성적표를 만들어, 댓글이 많이 달린 방식에
    가중치를 주고 25%는 새 방식을 실험한다 (자가 학습).
  - 댓글 유도 방식을 '읽는 사람이 1초 안에 자기 얘기로 답할 수 있는 것' 8종으로 교체.
  - 댓글 유도 문장은 마지막에 따로 한 줄로 쓰게 하고, 규칙으로 검사한다.
    (읽는 사람이 그 장소에 가봤다고 가정하는 질문, '어떠세요' 류 막연한 질문 금지)

동작 순서:
  1. 최근 게시물 조회수 수집 → posted_log.json 갱신
  2. topics.json 에서 주제 선택(순환) + 훅 유형 선택(성과 기반) + 댓글유도 선택
  3. Claude API 로 글 생성 → 검증 → 불합격 시 최대 3회 재생성
  4. images/ 폴더에서 랜덤 3장 → 캐러셀 게시
  5. 로그 저장 (훅 유형 함께 기록)
  6. 토큰 만료 임박 시 자동 갱신

필요한 환경변수 (GitHub Secrets):
  ANTHROPIC_API_KEY      : Claude API 키
  THREADS_ACCESS_TOKEN   : Threads 장기 액세스 토큰
  THREADS_USER_ID        : Threads 사용자 ID (숫자)
  GH_PAT                 : (선택) 토큰 자동 갱신용
"""

import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

import sns_calendar  # SNS 창고(캘린더·사실 원장·교차 유도) 공통 모듈 — 창고에 못 닿으면 예전처럼 동작

# ─────────────────────────────────────────────
# 설정
# ─────────────────────────────────────────────
THREADS_API = "https://graph.threads.net/v1.0"
IMAGE_DIR = "images"
LOG_FILE = "posted_log.json"
TOKEN_FILE = ".token_meta.json"
TOPICS_FILE = "topics.json"

IMAGE_COUNT = 3
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
KST = timezone(timedelta(hours=9))

MAX_RETRY = 3            # 글 품질 미달 시 재생성 횟수
EMPTY_RETRY = 3          # Claude 가 빈 응답을 줬을 때 추가로 다시 요청하는 횟수
API_RETRY = 3            # Claude API 일시 오류(과부하·속도제한) 시 재시도 횟수
EXPLORE_RATE = 0.25      # 25%는 성과와 무관하게 새 훅 실험
MIN_SAMPLES = 2          # 훅 유형별 최소 표본 수(이하면 무조건 실험 대상)

ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
ACCESS_TOKEN = os.environ["THREADS_ACCESS_TOKEN"]
USER_ID = os.environ["THREADS_USER_ID"]
REPO = os.environ.get("GITHUB_REPOSITORY", "")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")

# 댓글 유도 방식 (topics.json 의 cta_types 가 옛날 형식(문장 목록)이면 이걸 쓴다)
# 원칙: 읽는 사람이 '지금 그 자리에서' '자기 경험·취향으로' '1초 안에' 답할 수 있어야 한다.
DEFAULT_CTAS = [
    {"id": "ab", "name": "둘 중 하나 고르기",
     "rule": "글 내용과 직결된 선택지 2개를 주고 A/B(또는 1/2)로만 답하게 한다. 두 선택지 모두 그럴듯해서 갈리게 만든다.",
     "samples": ["새벽 등산 후 낮잠 vs 늦잠 자고 바베큐, 너네는 뭐 고름? A/B로만", "여행 가면 1번 맛집 먼저 2번 숙소 먼저, 번호만"]},
    {"id": "number", "name": "숫자로 답하기",
     "rule": "읽는 사람 자신의 습관·경험을 숫자 하나로 답하게 한다.",
     "samples": ["너네 여행 가면 하루에 몇 시간 걸음? 숫자만", "1년에 국내여행 몇 번 감? 솔직하게 숫자로"]},
    {"id": "metoo", "name": "나만 그런지 확인",
     "rule": "글에 나온 내 습관·실수가 나만 그런지 묻는다. 'ㅇㅇ' 한 글자로도 답할 수 있게.",
     "samples": ["이거 나만 그런 거 아니지? 맞으면 ㅇㅇ", "여행 가서 숙소에만 있는 사람 나 말고 또 있음?"]},
    {"id": "debate", "name": "반박 유도",
     "rule": "살짝 갈릴 만한 내 의견을 단정적으로 던지고 아니라는 사람을 부른다. 지역·업체·사람 비하 금지.",
     "samples": ["단풍은 무조건 10월 말이라고 봄, 아니라는 사람?", "여행은 1박이 제일 좋다고 생각함, 반박 받음"]},
    {"id": "recommend", "name": "추천 하나만 받기",
     "rule": "읽는 사람이 아는 정보를 딱 하나만 알려달라고 한다. 범위를 좁혀서 바로 떠오르게 한다.",
     "samples": ["비 오는 날 국내여행 필살기 하나만 알려줘", "1박2일 근교 여행지 너만 아는 데 하나만"]},
    {"id": "tag", "name": "같이 갈 사람 태그",
     "rule": "글 내용에 딱 맞는 특정한 사람(누구인지 구체적으로)을 한 명만 태그하게 한다.",
     "samples": ["맨날 피곤하다는 친구 한 명 태그", "강아지 있는 친구 이거 보여줘"]},
    {"id": "blank", "name": "빈칸 채우기",
     "rule": "읽는 사람 자신의 이야기로 빈칸을 채우게 한다. 빈칸은 ___ 로 표시하고 한 단어로 답할 수 있게.",
     "samples": ["여행 가면 제일 먼저 하는 거: ___ 한 단어로", "내 인생 최고의 여행지는 ___ 지역명만"]},
    {"id": "handsup", "name": "경험 있는 사람 손",
     "rule": "글에 나온 상황을 겪어본 사람만 손들게 한다. 상황은 많은 사람이 겪어봤을 만큼 흔해야 한다.",
     "samples": ["여행 가서 길 헤매다 반나절 날려본 사람 손", "쉬러 갔다가 더 피곤해서 온 사람 손"]},
]
CTA_EXPLORE_RATE = 0.25   # 25%는 댓글 성적과 무관하게 새 방식 실험


def http_json(url, data=None, method=None):
    """간단한 HTTP 요청 헬퍼 (표준 라이브러리만 사용)"""
    if data is not None and not isinstance(data, bytes):
        data = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        # 오류 문구에 토큰이 그대로 찍히지 않도록 가린다
        safe_url = url.replace(urllib.parse.quote(ACCESS_TOKEN), "***").replace(ACCESS_TOKEN, "***")
        raise RuntimeError("HTTP " + str(e.code) + " 오류: " + safe_url + "\n응답: " + body) from e


# ─────────────────────────────────────────────
# 0. 로그 / 설정 로드
# ─────────────────────────────────────────────
def load_log():
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, encoding="utf-8") as f:
            log = json.load(f)
    else:
        log = {"count": 0, "posts": []}
    log.setdefault("count", 0)
    log.setdefault("posts", [])
    return log


def load_cfg():
    with open(TOPICS_FILE, encoding="utf-8") as f:
        cfg = json.load(f)
    ctas = cfg.get("cta_types") or []
    if not ctas or not all(isinstance(c, dict) and c.get("id") for c in ctas):
        print("[안내] topics.json 의 cta_types 가 옛날 형식이라 내장 댓글유도 8종을 사용합니다.")
        cfg["cta_types"] = DEFAULT_CTAS
    return cfg


def pick_topic(log, cfg):
    topics = cfg["topics"]
    return topics[log["count"] % len(topics)]


# ─────────────────────────────────────────────
# 0-1. 진단: 어느 계정에 올라가는지 / 글 주소 확인
# ─────────────────────────────────────────────
def check_account(log):
    """이 토큰이 실제로 연결된 스레드 계정을 확인해서 로그에 남긴다. 실패해도 게시는 계속한다."""
    try:
        res = http_json(THREADS_API + "/me?fields=id,username&access_token="
                        + urllib.parse.quote(ACCESS_TOKEN))
        username = res.get("username")
        id_match = str(res.get("id")) == str(USER_ID)
        print("▶ 이 토큰이 연결된 스레드 계정: @" + str(username)
              + " (THREADS_USER_ID 일치: " + ("예" if id_match else "아니오") + ")")
        log["account"] = {
            "username": username,
            "id_match": id_match,
            "checked_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        }
    except Exception as e:
        print("계정 확인 실패 (게시는 계속 진행): " + str(e)[:200])
    return log


def fetch_permalink(post_id):
    """게시글을 바로 열 수 있는 주소를 가져온다."""
    res = http_json(THREADS_API + "/" + str(post_id) + "?fields=id,permalink&access_token="
                    + urllib.parse.quote(ACCESS_TOKEN))
    return res.get("permalink")


def update_permalinks(log):
    """최근 15개 글 중 주소가 없는 글에 주소를 채운다. 조회가 안 되면 '조회 실패'로 표시."""
    ok = 0
    fail = 0
    for post in log["posts"][-15:]:
        pid = post.get("post_id")
        if not pid or post.get("permalink"):
            continue
        try:
            link = fetch_permalink(pid)
            if link:
                post["permalink"] = link
                post.pop("check", None)
                ok += 1
            else:
                post["check"] = "조회 실패"
                fail += 1
        except Exception:
            # 오류 원문은 파일에 남기지 않는다 (공개 저장소이므로)
            post["check"] = "조회 실패"
            fail += 1
        time.sleep(1)
    if ok or fail:
        print("▶ 최근 글 주소 확인: 정상 " + str(ok) + "건 / 조회 실패 " + str(fail) + "건")
    return log


# ─────────────────────────────────────────────
# 1. 조회수 수집 (훅 성과 학습용)
# ─────────────────────────────────────────────
def fetch_insights(post_id):
    """Threads Insights API 로 조회수(views)와 댓글 수(replies)를 가져온다."""
    url = (THREADS_API + "/" + str(post_id) + "/insights"
           + "?metric=views,replies&access_token=" + urllib.parse.quote(ACCESS_TOKEN))
    res = http_json(url)
    out = {}
    for item in res.get("data", []):
        name = item.get("name")
        if name not in ("views", "replies"):
            continue
        # 응답 형태가 두 가지라 둘 다 대응
        if "total_value" in item:
            out[name] = int(item["total_value"].get("value", 0))
        else:
            values = item.get("values") or []
            if values:
                out[name] = int(values[0].get("value", 0))
    return out


def update_views(log):
    """최근 15개 게시물의 조회수·댓글 수를 갱신한다."""
    updated = 0
    for post in log["posts"][-15:]:
        pid = post.get("post_id")
        if not pid:
            continue
        # 이미 수집했고, 게시 후 3일이 지났으면 더 안 봐도 됨(숫자 거의 고정)
        if (post.get("views") is not None and post.get("views_final")
                and post.get("replies") is not None):
            continue
        try:
            ins = fetch_insights(pid)
        except Exception as e:
            print("조회수·댓글 수집 건너뜀 (" + str(pid) + "): " + str(e))
            continue
        if not ins:
            continue
        if "views" in ins:
            post["views"] = ins["views"]
        if "replies" in ins:
            post["replies"] = ins["replies"]
        try:
            posted_at = datetime.strptime(post["at"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
            if (datetime.now(KST) - posted_at).days >= 3:
                post["views_final"] = True
        except Exception:
            pass
        updated += 1
        time.sleep(1)
    if updated:
        print("조회수·댓글 수 " + str(updated) + "건 갱신 완료")
    return log


# ─────────────────────────────────────────────
# 2. 훅 유형 선택 (성과 기반 + 실험)
# ─────────────────────────────────────────────
def hook_stats(log, hook_ids):
    """훅 유형별 (표본수, 평균 조회수)"""
    stats = {}
    for hid in hook_ids:
        stats[hid] = {"n": 0, "sum": 0}
    for post in log["posts"]:
        hid = post.get("hook")
        v = post.get("views")
        if hid in stats and isinstance(v, int):
            stats[hid]["n"] += 1
            stats[hid]["sum"] += v
    for hid in stats:
        n = stats[hid]["n"]
        stats[hid]["avg"] = (stats[hid]["sum"] / n) if n else 0.0
    return stats


def pick_hook(log, cfg):
    hooks = cfg["hook_types"]
    hook_ids = [h["id"] for h in hooks]
    stats = hook_stats(log, hook_ids)

    recent_hooks = [p.get("hook") for p in log["posts"][-3:]]  # 직전 3회와 같은 훅 금지
    candidates = [h for h in hooks if h["id"] not in recent_hooks] or hooks

    # (1) 표본이 부족한 훅이 있으면 그것부터 실험
    untested = [h for h in candidates if stats[h["id"]]["n"] < MIN_SAMPLES]
    if untested:
        chosen = random.choice(untested)
        return chosen, "실험(표본부족)", stats

    # (2) 25% 확률로 무작위 실험
    if random.random() < EXPLORE_RATE:
        chosen = random.choice(candidates)
        return chosen, "실험(랜덤)", stats

    # (3) 나머지는 평균 조회수 가중 추첨
    weights = [max(stats[h["id"]]["avg"], 1.0) ** 2 for h in candidates]
    chosen = random.choices(candidates, weights=weights, k=1)[0]
    return chosen, "성과기반", stats


def cta_stats(log, cta_ids):
    """댓글 유도 방식별 (표본수, 평균 댓글 수)"""
    stats = {cid: {"n": 0, "sum": 0, "avg": 0.0} for cid in cta_ids}
    for post in log["posts"]:
        cid = post.get("cta")
        r = post.get("replies")
        if cid in stats and isinstance(r, int):
            stats[cid]["n"] += 1
            stats[cid]["sum"] += r
    for cid in stats:
        n = stats[cid]["n"]
        stats[cid]["avg"] = (stats[cid]["sum"] / n) if n else 0.0
    return stats


def pick_cta(log, cfg):
    ctas = cfg["cta_types"]
    stats = cta_stats(log, [c["id"] for c in ctas])
    recent = [p.get("cta") for p in log["posts"][-3:]]  # 직전 3회와 같은 방식 금지
    pool = [c for c in ctas if c["id"] not in recent] or ctas

    untested = [c for c in pool if stats[c["id"]]["n"] < MIN_SAMPLES]
    if untested:
        return random.choice(untested), "실험(표본부족)", stats
    if random.random() < CTA_EXPLORE_RATE:
        return random.choice(pool), "실험(랜덤)", stats
    # 댓글이 0개인 방식도 가끔은 뽑히도록 +0.5
    weights = [(stats[c["id"]]["avg"] + 0.5) ** 2 for c in pool]
    return random.choices(pool, weights=weights, k=1)[0], "댓글성과기반", stats


# ─────────────────────────────────────────────
# 3. 글 생성 + 품질 검증
# ─────────────────────────────────────────────
# ── 2026-12-04 개편: '사람이 쓴 글'로 ──────────────────────────────
# 예전 글은 매번 같은 뼈대(첫 줄 → "서울에서 3시간…ㅋㅋ" → "난 ~라고 봄" → 댓글 유도 한 줄 → 해시태그 3개)라
# 기계가 쓴 티가 났다. 이제는 ① 호텔에서 일하는 사람의 시점으로 ② 회차마다 글의 모양을 바꾸고
# ③ 최근 글에서 되풀이된 말버릇을 자동으로 막고 ④ 이 계정에서 실제로 잘 된/묻힌 첫 줄을 참고시킨다.
DEFAULT_SHAPES = [
    {"id": "ssul", "weight": 1, "min": 110, "max": 260, "max_lines": 4,
     "rule": "짧은 썰. 첫 줄 한 방 → 빈 줄 → 본문 한 덩어리. 정리·교훈 없이 끝낸다."},
]
ASK_RATE = 0.45          # 썰·목록·한 줄 글이 질문으로 끝날 확률 (나머지는 그냥 끝낸다)
TAG_RATE = 0.5           # 해시태그 1개를 붙일 확률 (나머지는 태그 없음)
EMOJI_RATE = 0.35        # 이모지 1개를 허용할 확률
LAUGH_RATE = 0.35        # 'ㅋㅋ'를 허용할 확률
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿⬀-⯿]")
TAG_LINE_RE = re.compile(r"(#[^\s#]+\s*)+")


def pick_shape(log, cfg):
    shapes = cfg.get("shapes") or DEFAULT_SHAPES
    last = [p.get("shape") for p in log["posts"][-1:]]          # 직전 글과 같은 모양은 피한다
    pool = [s for s in shapes if s["id"] not in last] or shapes
    return random.choices(pool, weights=[s.get("weight", 1) for s in pool], k=1)[0]


def pick_style(log, cfg, shape, cta):
    """이번 글의 겉모습(질문으로 끝낼지, 태그·이모지·ㅋㅋ를 쓸지)을 코드가 정한다 → 글마다 달라진다."""
    recent = [p.get("text") or "" for p in log["posts"][-3:]]
    tag = None
    if cfg.get("hashtags") and random.random() < TAG_RATE:
        tag = cfg["hashtags"][log["count"] % len(cfg["hashtags"])]
    return {
        "ask": shape["id"] == "ask" or random.random() < ASK_RATE,
        "cta": cta,
        "tag": tag,
        "emoji": random.random() < EMOJI_RATE and not all(EMOJI_RE.search(t) for t in recent if t),
        "laugh": random.random() < LAUGH_RATE and not any("ㅋㅋ" in t for t in recent),
    }


def _body_words(text):
    lines = [ln for ln in text.split("\n") if not TAG_LINE_RE.fullmatch(ln.strip())]
    return re.sub(r"[^\w\s]", " ", " ".join(lines)).split()


def overused_phrases(log, window=12, min_posts=3, top=12):
    """최근 글 여러 편에 똑같이 나온 두 단어 묶음 = 말버릇. (표현, 나온 글 수) 목록."""
    count = {}
    for p in log["posts"][-window:]:
        w = _body_words(p.get("text") or "")
        for bg in set(zip(w, w[1:])):
            count[bg] = count.get(bg, 0) + 1
    hits = sorted(((n, " ".join(bg)) for bg, n in count.items() if n >= min_posts), reverse=True)
    return [(phrase, n) for n, phrase in hits[:top]]


def first_line_board(log, k=5):
    """이 계정에서 실제로 조회수가 높았던/낮았던 첫 줄."""
    rows = [(p["views"], (p.get("text") or "").split("\n")[0].strip())
            for p in log["posts"] if isinstance(p.get("views"), int) and p.get("text")]
    if len(rows) < 2 * k:
        return [], []
    rows.sort(reverse=True)
    return rows[:k], rows[-k:]


def build_system_prompt(cfg, hook, shape, style, log, ctx=None):
    top, bottom = first_line_board(log)
    overused = overused_phrases(log)
    cta = style["cta"]

    s = (
        "당신은 전북 진안 마이산 앞 '" + cfg["brand_name"] + "'에서 일하는 직원입니다.\n"
        "호텔 스레드 계정(@hongsamhotel)에, 일하다 틈날 때 폰으로 글을 올립니다. "
        "마케터가 아니라 매일 손님을 맞고 마이산을 보는 사람입니다.\n\n"
        "기본 정보:\n" + cfg["brand_info"] + "\n\n"
        + sns_calendar.BREAKFAST_RULE + "\n\n"
        "【시점 — 가장 먼저 지킬 것】\n"
        "- '호텔에서 일하는 사람'의 눈으로만 쓴다. 손님인 척, 여행 다녀온 사람인 척하지 않는다.\n"
        "- 쓸 수 있는 것: 일하면서 늘 보는 장면(체크인 풍경, 손님들이 자주 묻는 것·자주 놓치는 것, 천둥이와 크루, "
        "사우나·바베큐장 준비, 계절 따라 바뀌는 마이산), 직원이라 아는 요령, 직원의 솔직한 생각.\n"
        "- 지어내지 않는다: 특정 손님의 사연이나 대사, '어제·오늘 있었던' 구체적인 사건, 통계처럼 보이는 숫자"
        "(예: 10명 중 7명), 오늘의 날씨·눈·단풍 실황. 대신 '~하는 손님이 많음', '보통', '겨울엔'처럼 늘 있는 일로 쓴다.\n"
        "- 숫자·가격·시간은 아래 사실 원장에 있는 것만 쓴다.\n\n"
        "【사람이 쓴 글처럼 — 이게 이 글의 전부다】\n"
        "- 하고 싶은 말은 하나만. 여러 장점을 한 글에 담지 않는다.\n"
        "- 문장 길이를 들쭉날쭉하게. 짧은 문장 뒤에 긴 문장, 가끔 덜 끝난 문장.\n"
        "- 끝을 정리하지 않는다. 교훈·한 줄 요약·의견 선언으로 마무리하지 말고 그냥 끝낸다.\n"
        "- 형용사 대신 물건·시각·소리 같은 사소한 디테일 하나.\n"
        "- 자랑보다 투덜거림·자기 농담·머쓱함이 사람 같다.\n"
        "- 'A가 아니라 B' 같은 대칭 문장, 세 개씩 나열하는 버릇, 매끈한 광고 문장은 기계 티가 난다.\n"
        "- 호텔 이름은 굳이 안 써도 된다(계정이 이미 호텔이다). 쓰더라도 한 번, '우리 호텔'이 더 자연스럽다.\n\n"
        "【첫 줄 — 미리보기에는 첫 줄만 보인다】\n"
        "- 유형: " + hook["name"] + "\n"
        "- 규칙: " + hook["rule"] + "\n"
        "- 느낌 예시(베끼지 말 것): " + " / ".join(hook["samples"]) + "\n"
        "- 공백 포함 " + str(cfg["length"]["first_line_max"]) + "자 이내 한 문장. 해시태그·호텔 이름 금지.\n"
        "- 뜬구름(멍때리기, 조용함, 아는 사람만 아는…) 말고 눈에 그려지는 장면이나 누구나 겪은 짜증을 건드린다.\n"
        "- 결론을 다 말하지 않는다. 다음 줄을 눌러 보고 싶게 끊는다.\n"
    )
    if top:
        s += ("- 이 계정에서 실제로 조회수가 높았던 첫 줄 (예전 글이라 손님 시점이다 — 시점은 따라 하지 말고, "
              "왜 멈춰 읽었을지만 참고):\n")
        s += "".join("    · " + t + " (" + str(v) + "회)\n" for v, t in top)
        s += "- 반대로 묻힌 첫 줄 (이런 식은 피한다):\n"
        s += "".join("    · " + t + " (" + str(v) + "회)\n" for v, t in bottom)

    s += (
        "\n【이번 글의 모양 — " + shape["id"] + "】\n"
        "- " + shape["rule"] + "\n"
        "- 분량: 공백 포함 " + str(shape["min"]) + "~" + str(shape["max"]) + "자. 내용이 있는 줄은 "
        + str(shape["max_lines"]) + "줄 이내.\n\n"
        "【끝맺음】\n"
    )
    if shape["id"] == "ask":
        s += "- 글 자체가 질문이다. 마지막 문장은 물음표(?)로 끝낸다.\n"
    elif style["ask"] and cta:
        s += ("- 이번 글은 마지막 문장을 읽는 사람에게 던지는 질문으로, 물음표(?)로 끝낸다. 방식: " + cta["name"] + " — " + cta["rule"] + "\n"
              "- 느낌 예시(베끼지 말 것): " + " / ".join(cta.get("samples", [])) + "\n"
              "- 따로 떼어 쓴 '댓글 유도 문구'가 아니라 하던 말의 연장이어야 한다. 답 형식을 지시하지 않는다"
              "(‘A/B로만’, ‘숫자만’, ‘태그해’ 금지). 진안에 와본 적 없는 사람도 답할 수 있어야 한다.\n")
    else:
        s += "- 이번 글은 질문 없이 그냥 끝낸다. 댓글·태그·저장을 부탁하지 않는다.\n"

    s += (
        "\n【말투】\n"
        "- 스레드식 편한 반말(~함, ~임, ~인데, ~더라 를 섞어서). 존댓말·공지 톤 금지.\n"
        "- " + ("'ㅋㅋ'는 정말 웃긴 대목에 한 번만 가능." if style["laugh"] else "이번 글에는 'ㅋㅋ'를 쓰지 않는다.") + "\n"
        "- " + ("이모지는 많아야 1개." if style["emoji"] else "이번 글에는 이모지를 쓰지 않는다.") + "\n"
        "- " + ("맨 마지막 줄에 해시태그 " + style["tag"] + " 하나만 붙인다. 다른 태그 금지."
                if style["tag"] else "이번 글에는 해시태그를 붙이지 않는다.") + "\n\n"
        "【절대 금지】\n"
        "- 이 표현들: " + ", ".join(cfg["banned_phrases"] + cfg.get("ai_tells", [])) + "\n"
        "- 건강·숙면·홍삼 효능 같은 효과 표현, 과장 광고, 예약 유도\n"
    )
    if overused:
        s += ("- 최근 글에서 되풀이된 말버릇(이번엔 쓰지 않는다): "
              + ", ".join("'" + ph + "'" for ph, _ in overused) + "\n")
    s += "- 본문 외의 설명·따옴표·머리말. 게시글 본문만 출력한다."
    if ctx:
        s += "\n\n" + sns_calendar.prompt_block(ctx, position_hint="본문 중간이나 끝, 하던 말에 이어서")
    return s


def call_claude(system, user):
    # 2026-10-15 수정: 모델이 '생각(thinking)'에 토큰 1500개를 전부 써버려서
    # 본문이 비는 문제 → ① 생각 기능을 끄고 ② 토큰 한도를 넉넉히 올림.
    # 만약 API가 '생각 끄기' 옵션을 거부하면(400 오류) 그 옵션만 빼고 자동 재시도.
    payload = {
        "model": "claude-sonnet-5-5",
        "max_tokens": 8000,
        "temperature": 1.0,
        "thinking": {"type": "disabled"},
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    body = json.dumps(payload).encode()

    data = None
    for attempt in range(1, API_RETRY + 1):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                data = json.loads(res.read().decode())
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            # 429(속도제한)·5xx(서버 과부하)만 잠깐 쉬었다가 재시도, 그 외는 바로 실패
            if e.code in (429, 500, 502, 503, 504, 529) and attempt < API_RETRY:
                print("Claude API 일시 오류 HTTP " + str(e.code) + " → 20초 후 재시도 ("
                      + str(attempt) + "/" + str(API_RETRY) + ")")
                time.sleep(20)
                continue
            if e.code == 400 and "thinking" in payload and "thinking" in detail:
                print("  'thinking 끄기' 옵션이 거부됨 → 옵션 빼고 다시 요청")
                payload.pop("thinking", None)
                body = json.dumps(payload).encode()
                continue
            raise RuntimeError("Claude API 오류 HTTP " + str(e.code) + ": " + detail) from e
        except urllib.error.URLError as e:
            if attempt < API_RETRY:
                print("Claude API 연결 실패 → 20초 후 재시도 (" + str(attempt) + "/" + str(API_RETRY) + ")")
                time.sleep(20)
                continue
            raise RuntimeError("Claude API 연결 실패: " + str(e)) from e

    blocks = data.get("content") or []
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    if not text:
        # 원인 추적용: 왜 비었는지 실행 로그에 남긴다
        print("  ※ Claude 빈 응답 — stop_reason=" + str(data.get("stop_reason"))
              + ", 블록=" + str([b.get("type") for b in blocks])
              + ", 출력토큰=" + str((data.get("usage") or {}).get("output_tokens")))
    return text


def validate(text, cfg, ctx=None, shape=None, style=None, log=None):
    """글이 규칙을 지켰는지 검사. 통과하면 빈 리스트, 아니면 문제 목록을 돌려준다."""
    L = cfg["length"]
    shape = shape or {"id": "ssul", "min": L["min"], "max": L["max"], "max_lines": 4}
    style = style or {"ask": False, "tag": None, "emoji": True, "laugh": True}
    problems = []

    if not text:
        return ["빈 글"]

    if len(text) > shape["max"]:
        problems.append("너무 김 (" + str(len(text)) + "자 > " + str(shape["max"]) + "자)")
    if len(text) < shape["min"]:
        problems.append("너무 짧음 (" + str(len(text)) + "자 < " + str(shape["min"]) + "자)")

    lines = text.split("\n")
    chunks = [ln for ln in lines if ln.strip()]
    body = [ln.strip() for ln in chunks if not TAG_LINE_RE.fullmatch(ln.strip())]
    first = lines[0].strip()
    if "#" in first:
        problems.append("첫 줄에 해시태그")
    if len(body) > 1 and len(first) > L["first_line_max"]:
        problems.append("첫 줄이 김 (" + str(len(first)) + "자, " + str(L["first_line_max"]) + "자 이내)")
    if cfg["brand_name"] in first:
        problems.append("첫 줄에 호텔 이름")
    if len(body) > shape["max_lines"]:
        problems.append("줄이 " + str(len(body)) + "개 (최대 " + str(shape["max_lines"]) + "개) — 문장마다 줄바꿈하지 말 것")
    if len(re.findall(r"\n\s*\n", text)) > 2:
        problems.append("빈 줄이 너무 많음")

    for bad in cfg["banned_phrases"]:
        if bad in text:
            problems.append("금지 표현: " + bad)
    for bad in cfg.get("ai_tells", []):
        if bad in text:
            problems.append("기계 티 나는 표현: '" + bad.strip() + "' — 다른 말로")
    for bad in cfg.get("guest_voice", []):
        if bad in text:
            problems.append("손님인 척하는 표현: '" + bad.strip() + "' — 호텔에서 일하는 사람 시점으로")
    if re.search(r"(습니다|세요|해요|이에요|예요)[\s.!?~]*(\n|$)", text):
        problems.append("존댓말 문장이 있음 — 반말로")

    tags = re.findall(r"#[^\s#]+", text)
    if style["tag"]:
        if tags != [style["tag"]]:
            problems.append("해시태그는 맨 끝에 " + style["tag"] + " 하나만")
    elif tags:
        problems.append("이번 글은 해시태그 없이")
    n_emoji = len(EMOJI_RE.findall(text))
    if n_emoji > (1 if style["emoji"] else 0):
        problems.append("이모지 " + str(n_emoji) + "개 — " + ("1개까지만" if style["emoji"] else "이번 글은 이모지 없이"))
    if "ㅋㅋ" in text and not style["laugh"]:
        problems.append("이번 글은 'ㅋㅋ' 없이")
    if text.count("ㅋㅋ") > 1:
        problems.append("'ㅋㅋ'가 두 번 이상")

    last = body[-1] if body else ""
    if style["ask"] and "?" not in last:
        problems.append("마지막 문장이 읽는 사람에게 던지는 질문이 아님")
    if not style["ask"] and re.search(r"댓글|태그|저장", last):
        problems.append("이번 글은 댓글·태그·저장을 부탁하지 않고 끝낸다")

    if log:
        mine = " ".join(_body_words(text))
        for ph, n in overused_phrases(log, min_posts=4, top=8):
            if ph in mine:
                problems.append("최근 글 " + str(n) + "편에 나온 말버릇: '" + ph + "' — 다른 말로")
        firsts = [(p.get("text") or "").split("\n")[0].strip() for p in log["posts"][-30:]]
        if first in firsts:
            problems.append("예전 글과 첫 줄이 같음")

    if text.startswith('"') or text.startswith("'"):
        problems.append("따옴표로 시작")

    problems += sns_calendar.check_cross(text, ctx)   # 교차 유도·시간 표현·옛 사우나 정보·없는 가격
    return problems


def generate_post(topic, cfg, log, hook, shape, style, ctx=None):
    # 예전 글 전문을 보여주면 그 뼈대를 따라 쓰게 된다 → 겹침 방지용으로 첫 줄만 보여준다
    firsts = [(p.get("text") or "").split("\n")[0].strip() for p in log["posts"][-10:] if p.get("text")]
    recent_block = "\n".join("- " + f for f in firsts) if firsts else "(없음)"

    system = build_system_prompt(cfg, hook, shape, style, log, ctx)
    base_user = (
        "오늘 쓸 거리: " + topic + "\n"
        "(쓸 거리는 출발점일 뿐이다. 거기서 가장 사소하고 구체적인 한 조각만 골라 쓴다.)\n\n"
        "최근에 올린 글의 첫 줄 (소재·말투·문장 틀이 겹치지 않게):\n" + recent_block + "\n\n"
        "스레드 게시글 본문만 출력해 주세요."
    )

    best = None
    user = base_user
    attempt = 0
    empty_left = EMPTY_RETRY
    while attempt < MAX_RETRY:
        text = call_claude(system, user)
        # 혹시 따옴표로 감싸서 오면 벗겨낸다
        text = text.strip().strip('"').strip("'").strip()

        # 빈 응답은 후보로 치지 않는다. 기본 요청으로 되돌려 다시 받는다.
        if not text:
            if empty_left <= 0:
                print("빈 응답이 계속됨 → 재요청 중단")
                break
            empty_left -= 1
            print("빈 응답 → 5초 후 다시 요청 (남은 재요청 " + str(empty_left) + "회)")
            user = base_user
            time.sleep(5)
            continue

        attempt += 1
        problems = validate(text, cfg, ctx, shape, style, log)
        print("생성 " + str(attempt) + "회차: " + str(len(text)) + "자, 문제 " + str(len(problems)) + "건")
        if not problems:
            return text
        print("  → " + " / ".join(problems))
        if best is None or len(problems) < len(best[1]):
            best = (text, problems)
        # 반려된 글을 먼저 보여주고, 맨 끝은 반드시 '다시 써라'는 지시로 끝낸다
        user = (
            base_user + "\n\n"
            "[직전 시도가 반려되었습니다]\n"
            "반려된 글:\n" + text + "\n\n"
            "반려 사유:\n"
            "- " + "\n- ".join(problems) + "\n\n"
            "위 사유를 전부 고쳐서 게시글 본문을 처음부터 다시 써서 본문만 출력하세요."
        )

    # 쓸 수 있는 글이 하나도 없으면 사진만 올리지 않고 이번 회차를 실패 처리한다
    if best is None:
        raise RuntimeError(
            "글 생성 실패: Claude 가 빈 응답만 돌려주었습니다. "
            "사진만 올라가는 것을 막기 위해 이번 회차는 게시하지 않습니다."
        )

    # 규칙을 완전히 통과한 글이 없으면 그나마 문제 적은 글을 쓰되 길이만 강제로 자른다
    text = best[0]
    print("규칙 완전 통과 실패 → 최선안 사용 후 길이 보정")
    if len(text) > cfg["length"]["max"]:
        text = text[: cfg["length"]["max"]].rstrip()
    return text


# ─────────────────────────────────────────────
# 4. 랜덤 이미지 3장 → 공개 URL
# ─────────────────────────────────────────────
def pick_images(cfg=None):
    # 1순위: 구글 드라이브 공유 폴더 (topics.json 의 drive_folder_id). 대표님이 폴더에 사진을 넣고 빼면 그대로 반영된다.
    # 폴더를 못 읽으면(공유 해제·3장 미만·네트워크) 아래 예전 방식(저장소 images/ 폴더)으로 발행한다.
    folder_id = (cfg or {}).get("drive_folder_id")
    api_key = os.environ.get("GDRIVE_API_KEY")
    if folder_id and api_key:
        try:
            import drive_images
            return drive_images.pick(folder_id, api_key, REPO, BRANCH, "threads_cache", IMAGE_COUNT)
        except Exception as e:
            print("⚠️ 드라이브 폴더 사진 사용 실패 → images/ 폴더로 대체: " + str(e)[:200])
    files = [
        f for f in os.listdir(IMAGE_DIR)
        if os.path.splitext(f)[1].lower() in IMAGE_EXTS
    ]
    if len(files) < IMAGE_COUNT:
        raise RuntimeError(
            "images/ 폴더에 이미지가 " + str(len(files)) + "장뿐입니다. 최소 "
            + str(IMAGE_COUNT) + "장이 필요합니다."
        )
    chosen = random.sample(files, IMAGE_COUNT)
    urls = [
        "https://raw.githubusercontent.com/" + REPO + "/" + BRANCH + "/"
        + IMAGE_DIR + "/" + urllib.parse.quote(f)
        for f in chosen
    ]
    return chosen, urls


# ─────────────────────────────────────────────
# 5. Threads 캐러셀 게시
# ─────────────────────────────────────────────
def post_to_threads(text, image_urls):
    # 마지막 안전장치: 글이 비어 있으면 절대 게시하지 않는다
    if not text or not text.strip():
        raise RuntimeError("게시 중단: 글 내용이 비어 있습니다.")

    child_ids = []
    for url in image_urls:
        res = http_json(THREADS_API + "/" + USER_ID + "/threads", {
            "media_type": "IMAGE",
            "image_url": url,
            "is_carousel_item": "true",
            "access_token": ACCESS_TOKEN,
        })
        child_ids.append(res["id"])
        time.sleep(3)

    res = http_json(THREADS_API + "/" + USER_ID + "/threads", {
        "media_type": "CAROUSEL",
        "children": ",".join(child_ids),
        "text": text,
        "access_token": ACCESS_TOKEN,
    })
    creation_id = res["id"]

    time.sleep(35)
    res = http_json(THREADS_API + "/" + USER_ID + "/threads_publish", {
        "creation_id": creation_id,
        "access_token": ACCESS_TOKEN,
    })
    return res["id"]


# ─────────────────────────────────────────────
# 5-1. 스레드 → 인스타: 내 글에 답글로 오늘 인스타 글 주소를 단다 (2026-12-04)
#      본문에 계정 이름을 넣으면 광고 티가 나서, 사람들이 하듯 답글로 잇는다. 하루 한 번(2회차).
# ─────────────────────────────────────────────
IG_REPLY_SLOT = 2
IG_REPLY_LINES = [
    "사진은 인스타에 더 올려둠 {url}",
    "오늘 올린 사진은 여기 {url}",
    "사진 더 보고 싶으면 인스타로 {url}",
    "인스타엔 사진 위주로 올리는 중 {url}",
]


def reply_instagram_link(post_id, slot):
    if slot != IG_REPLY_SLOT:
        return None
    ig = sns_calendar.latest_post("ig_hotel", today_only=True)
    if not ig or not ig.get("permalink"):
        print("오늘 인스타 글 주소가 없어 답글 생략")
        return None
    try:
        time.sleep(20)                       # 방금 올린 글이 자리 잡을 시간
        res = http_json(THREADS_API + "/" + USER_ID + "/threads", {
            "media_type": "TEXT",
            "text": random.choice(IG_REPLY_LINES).format(url=ig["permalink"]),
            "reply_to_id": post_id,
            "access_token": ACCESS_TOKEN,
        })
        time.sleep(5)
        res = http_json(THREADS_API + "/" + USER_ID + "/threads_publish", {
            "creation_id": res["id"],
            "access_token": ACCESS_TOKEN,
        })
        print("인스타 연결 답글 등록: " + str(res.get("id")))
        return res.get("id")
    except Exception as e:
        print("인스타 연결 답글 실패 (게시는 완료됨): " + str(e)[:200])
        return None


# ─────────────────────────────────────────────
# 6. 토큰 자동 갱신
# ─────────────────────────────────────────────
def refresh_token_if_needed():
    meta = {}
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            meta = json.load(f)
    last = meta.get("refreshed_at")
    if last:
        days = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).days
        if days < 40:
            return None

    try:
        res = http_json(
            "https://graph.threads.net/refresh_access_token"
            "?grant_type=th_refresh_token&access_token=" + urllib.parse.quote(ACCESS_TOKEN)
        )
        new_token = res["access_token"]
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump({"refreshed_at": datetime.now(timezone.utc).isoformat()}, f)
        print("토큰이 갱신되었습니다.")
        return new_token
    except Exception as e:
        print("토큰 갱신 실패 (다음 실행에서 재시도): " + str(e))
        return None


def update_github_secret(new_token):
    pat = os.environ.get("GH_PAT")
    if not pat or not new_token:
        if new_token:
            print("GH_PAT 미설정: GitHub Secrets 의 THREADS_ACCESS_TOKEN 을 수동으로 교체해 주세요.")
        return
    try:
        from base64 import b64encode
        from nacl import encoding, public

        def gh_api(path, method="GET", body=None):
            req = urllib.request.Request(
                "https://api.github.com" + path,
                data=json.dumps(body).encode() if body else None,
                method=method,
                headers={
                    "Authorization": "Bearer " + pat,
                    "Accept": "application/vnd.github+json",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as res:
                raw = res.read().decode()
                return json.loads(raw) if raw else {}

        key = gh_api("/repos/" + REPO + "/actions/secrets/public-key")
        pk = public.PublicKey(key["key"].encode(), encoding.Base64Encoder())
        sealed = public.SealedBox(pk).encrypt(new_token.encode())
        gh_api(
            "/repos/" + REPO + "/actions/secrets/THREADS_ACCESS_TOKEN",
            method="PUT",
            body={"encrypted_value": b64encode(sealed).decode(), "key_id": key["key_id"]},
        )
        print("새 토큰이 GitHub Secrets 에 자동 저장되었습니다.")
    except Exception as e:
        print("Secrets 자동 저장 실패, 수동 교체 필요: " + str(e))


# ─────────────────────────────────────────────
# 메인
# ─────────────────────────────────────────────
def main():
    cfg = load_cfg()
    log = load_log()

    # 0) 진단: 어느 계정에 올라가는지, 최근 글이 실제로 살아 있는지 확인
    log = check_account(log)
    log = update_permalinks(log)

    # 1) 지난 글들의 조회수부터 수집 (훅 성과 학습 재료)
    log = update_views(log)

    # 1-1) SNS 창고에서 이번 주 테마·사실 원장·교차 유도 대상 읽기 (못 읽으면 None → 예전처럼)
    slot = sns_calendar.resolve_slot()
    ctx = sns_calendar.attach_partner(sns_calendar.load_context("threads_hotel", slot))

    # 2) 이번 회차 재료 선택
    topic = pick_topic(log, cfg)
    hook, reason, stats = pick_hook(log, cfg)
    cta, cta_reason, cstats = pick_cta(log, cfg)
    shape = pick_shape(log, cfg)
    style = pick_style(log, cfg, shape, cta)
    if not style["ask"] or shape["id"] == "ask":
        cta = None                           # 질문으로 끝내지 않는 글·질문 글은 댓글 유도 방식을 기록하지 않는다

    print("이번 회차 소재: " + topic)
    print("이번 회차 훅: " + hook["name"] + " [" + hook["id"] + "] — 선택근거: " + reason)
    print("이번 회차 모양: " + shape["id"] + " / 질문으로 끝냄: " + str(style["ask"]) + " / 태그: " + str(style["tag"])
          + " / 이모지: " + str(style["emoji"]) + " / ㅋㅋ: " + str(style["laugh"]))
    print("이번 회차 댓글유도: " + ((cta["name"] + " [" + cta["id"] + "] — 선택근거: " + cta_reason) if cta else "없음"))
    print("훅별 성적표 (표본수 / 평균조회수):")
    for h in cfg["hook_types"]:
        s = stats[h["id"]]
        print("  - " + h["id"].ljust(9) + " n=" + str(s["n"]) + " avg=" + str(round(s["avg"], 1)))
    print("댓글유도별 성적표 (표본수 / 평균댓글수):")
    for c in cfg["cta_types"]:
        s = cstats[c["id"]]
        print("  - " + c["id"].ljust(9) + " n=" + str(s["n"]) + " avg=" + str(round(s["avg"], 2)))

    # 3) 글 생성
    text = generate_post(topic, cfg, log, hook, shape, style, ctx)
    text = sns_calendar.ensure_breakfast_notice(text, "casual")   # 조식 글에는 화·수·목 안내 필수
    print("\n최종 글 (" + str(len(text)) + "자):\n" + text + "\n")

    # 4) 이미지 + 게시
    chosen, urls = pick_images(cfg)
    print("선택된 이미지: " + str(chosen))
    post_id = post_to_threads(text, urls)
    print("게시 완료! post id = " + str(post_id))

    # 방금 올린 글의 주소 확인 (실패해도 넘어간다)
    permalink = None
    try:
        time.sleep(5)
        permalink = fetch_permalink(post_id)
        print("▶ 게시글 주소: " + str(permalink))
    except Exception as e:
        print("게시글 주소 확인 실패: " + str(e)[:200])

    # 4-1) 스레드 → 인스타 연결 답글 (하루 한 번)
    ig_reply = reply_instagram_link(post_id, slot)

    # 5) 로그 저장
    log["count"] += 1
    log["posts"].append({
        "at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "topic": topic,
        "hook": hook["id"],
        "cta": cta["id"] if cta else None,
        "shape": shape["id"],
        "voice": "staff",
        "text": text,
        "len": len(text),
        "images": chosen,
        "post_id": post_id,
        "permalink": permalink,
        "views": None,
        "replies": None,
        "views_final": False,
        "slot": slot,
        "cross": ctx["cross"]["target"] if (ctx and ctx.get("cross")) else None,
        "ig_reply": ig_reply,
    })
    log["posts"] = log["posts"][-60:]
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)

    # 5-1) 교차 유도 기록 (창고) — 실패해도 발행은 유지
    sns_calendar.log_cross("threads_hotel", post_id, permalink, slot, ctx, text)

    # 6) 토큰 갱신 체크
    new_token = refresh_token_if_needed()
    update_github_secret(new_token)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패: " + str(e), file=sys.stderr)
        sys.exit(1)
