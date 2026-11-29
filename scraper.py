import os
import re
import time
import random
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# 선택 사항: GitHub Secrets에 등록 시 초특급 정보글 자동 알림 발송
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

KST = timezone(timedelta(hours=9))

GALLERIES = [
    {"id": "thesingularity", "name": "특갤"},
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://gall.dcinside.com/",
}

DELETED_MARKERS = (
    "해당 게시물은 삭제되었습니다",
    "존재하지 않는 게시물",
    "정상적인 접근이 아닙니다",
)

SPAM_KEYWORDS = (
    "싱갤", "실베", "주갤", "야갤", "설거지", "한녀", "한남",
    "펨코", "개드립", "에펨", "폰허브", "야동", "섹스",
)
GOOD_SUBJECTS = ("정보", "번역", "뉴스", "분석", "논문", "리뷰", "팁")
AI_KEYWORDS = (
    "gpt", "claude", "gemini", "llm", "ai", "모델", "논문", "로컬",
    "api", "에이전트", "벤치", "딥시크", "deepseek", "엔비디아", "nvidia",
    "오픈소스", "프롬프트", "파인튜닝", "rag", "mcp", "클로드", "제미나이",
)


def is_trash_meta(
    title: str,
    subject: str,
    views: int,
    recommend: int,
    comments: int,
    is_fluid: bool,
    is_recommend_tab: bool = False,
) -> bool:
    """목록 수치(조회·추천·댓글 비율)로 어그로/똥글 판별 (True면 제외)"""
    t_clean = title.strip()
    t_lower = t_clean.lower()

    if any(bad in t_lower for bad in SPAM_KEYWORDS):
        return True

    # 개념글 탭에서 수집된 글은 통과 기준 완화
    if is_recommend_tab:
        return False

    is_quality_topic = (
        any(s in subject for s in GOOD_SUBJECTS)
        or any(k in t_lower for k in AI_KEYWORDS)
    )

    if len(t_clean) <= 4 and not is_quality_topic:
        return True

    # 댓글 폭격 분탕글 차단
    if comments >= 10 and comments > (recommend + 1) * 2.0:
        return True

    # 조회수 대비 추천율 저조 낚시글 차단
    if views >= 150 and (recommend / views) < 0.02 and not is_quality_topic:
        return True

    # 유동닉 단순 일상글 컷오프
    if is_fluid and recommend < 3 and not is_quality_topic:
        return True

    return False


def parse_dc_date(date_el):
    now_utc = datetime.now(timezone.utc)
    if not date_el:
        return now_utc.isoformat()

    title_attr = (date_el.get("title") or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt_kst = datetime.strptime(title_attr, fmt).replace(tzinfo=KST)
            return dt_kst.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass

    txt = date_el.get_text(strip=True)
    m = re.match(r"^(\d{1,2}):(\d{2})$", txt)
    if m:
        now_kst = datetime.now(KST)
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            dt_kst = now_kst.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if dt_kst > now_kst + timedelta(minutes=5):
                dt_kst -= timedelta(days=1)
            return dt_kst.astimezone(timezone.utc).isoformat()

    return now_utc.isoformat()


def extract_first_external_link(body_el) -> str:
    """본문 내 의미 있는 외부 소스 링크 추출 (디시 내부/이미지 링크 제외)"""
    for a in body_el.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href.startswith("http"):
            continue
        if any(skip in href for skip in ("dcinside.com", "dccon", "javascript:")):
            continue
        return href
    return ""


def fetch_post_content(gal_id: str, post_no: int, title: str, subject: str, is_recommend_tab: bool = False):
    """정상 본문이면 문자열 반환, 삭제되었거나 알맹이 없는 똥글이면 None 반환"""
    view_url = f"https://gall.dcinside.com/mgallery/board/view/?id={gal_id}&no={post_no}"
    try:
        resp = requests.get(view_url, headers=HEADERS, timeout=12)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            return ""
        if any(marker in resp.text for marker in DELETED_MARKERS):
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        body_el = soup.select_one("div.write_div")
        if not body_el:
            return ""

        ext_link = extract_first_external_link(body_el)
        has_media_or_link = bool(body_el.select("img")) or bool(ext_link)

        for tag in body_el.select("script, style, .og-div"):
            tag.decompose()
        text = re.sub(r"\s+", " ", body_el.get_text(" ", strip=True))

        is_quality_topic = (
            is_recommend_tab
            or any(s in subject for s in GOOD_SUBJECTS)
            or any(k in title.lower() for k in AI_KEYWORDS)
        )
        if len(text) < 50 and not has_media_or_link and not is_quality_topic:
            return None

        if ext_link:
            return f"[LINK:{ext_link}] {text}"[:1500]
        return text[:1500]
    except Exception as e:
        print(f"[{gal_id}_{post_no}] 본문 수집 실패: {e}")
        return ""


def fetch_gallery_page(gal_id: str, gal_name: str, page: int, recommend_only: bool = False):
    url = f"https://gall.dcinside.com/mgallery/board/lists/?id={gal_id}&page={page}"
    if recommend_only:
        url += "&exception_mode=recommend"

    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    rows = soup.select("tr.ub-content.us-post")
    items = []

    for row in rows:
        num_el = row.select_one("td.gall_num")
        if not num_el:
            continue
        num_text = num_el.get_text(strip=True)
        if not num_text.isdigit():
            continue

        post_no = int(num_text)
        subject_el = row.select_one("td.gall_subject")
        subject = subject_el.get_text(strip=True) if subject_el else ""

        title_el = row.select_one("td.gall_tit a")
        if not title_el:
            continue

        comments = 0
        reply_box = title_el.select_one("span.reply_num")
        if reply_box:
            c_txt = re.sub(r"[^\d]", "", reply_box.get_text(strip=True))
            comments = int(c_txt) if c_txt.isdigit() else 0
            reply_box.decompose()

        title = re.sub(r"\s+", " ", title_el.get_text(strip=True))

        writer_el = row.select_one("td.gall_writer")
        author = writer_el.get("data-nick", "") if writer_el else ""
        is_fluid = bool(writer_el.get("data-ip")) if writer_el else True

        rec_el = row.select_one("td.gall_recommend")
        view_el = row.select_one("td.gall_count")
        recommend = int(rec_el.get_text(strip=True)) if rec_el and rec_el.get_text(strip=True).isdigit() else 0
        views = int(view_el.get_text(strip=True)) if view_el and view_el.get_text(strip=True).isdigit() else 0

        if is_trash_meta(title, subject, views, recommend, comments, is_fluid, recommend_only):
            continue

        date_el = row.select_one("td.gall_date")
        created_at = parse_dc_date(date_el)
        mobile_url = f"https://m.dcinside.com/board/{gal_id}/{post_no}"

        items.append({
            "id": f"{gal_id}_{post_no}",
            "gallery_id": gal_id,
            "gallery_name": gal_name,
            "post_no": post_no,
            "subject": subject,
            "title": title,
            "url": mobile_url,
            "author": author,
            "created_at": created_at,
            "recommend": recommend,
            "views": views,
            "_is_rec_tab": recommend_only,
        })

    return items


def fetch_gallery(gal_id: str, gal_name: str, pages=(1, 2, 3)):
    merged = {}
    # 1. 일반글 1~3페이지 수집
    for p in pages:
        for item in fetch_gallery_page(gal_id, gal_name, p, recommend_only=False):
            merged[item["id"]] = item
        time.sleep(random.uniform(0.7, 1.3))

    # 2. 개념글 1페이지 병행 수집 (묻힌 알짜 정보글 누락 방지)
    try:
        for item in fetch_gallery_page(gal_id, gal_name, 1, recommend_only=True):
            merged[item["id"]] = item
        time.sleep(random.uniform(0.7, 1.3))
    except Exception as e:
        print(f"[{gal_name}] 개념글 수집 스킵: {e}")

    return list(merged.values())


def send_hot_alerts(hot_posts: list):
    """신규 초특급 정보글(추천 15 이상) 발생 시 디스코드/텔레그램 웹훅 알림"""
    if not hot_posts or (not DISCORD_WEBHOOK_URL and not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)):
        return

    lines = ["🔥 **[특갤 핵심 정보글 알림]**"]
    for p in hot_posts[:5]:
        lines.append(f"- [{p['title']}]({p['url']}) (추천 {p['recommend']} / 조회 {p['views']})")
    msg = "\n".join(lines)

    if DISCORD_WEBHOOK_URL:
        try:
            requests.post(DISCORD_WEBHOOK_URL, json={"content": msg}, timeout=8)
        except Exception as e:
            print(f"디스코드 알림 실패: {e}")

    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            tg_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            requests.post(
                tg_url,
                json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "Markdown"},
                timeout=8,
            )
        except Exception as e:
            print(f"텔레그램 알림 실패: {e}")


def cleanup_old_posts():
    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    res = (
        supabase.table("dc_posts")
        .delete()
        .eq("feedback", 0)
        .lt("created_at", cutoff)
        .execute()
    )
    deleted_cnt = len(res.data) if res.data else 0
    print(f"1일 경과 미평가 글 {deleted_cnt}건 자동 정리 완료")


def main():
    for g in GALLERIES:
        try:
            posts = fetch_gallery(g["id"], g["name"], pages=(1, 2, 3))
            print(f"[{g['name']}] 1차 필터 통과 {len(posts)}건 수집 완료")
        except Exception as e:
            print(f"[{g['name']}] 목록 수집 오류: {e}")
            continue

        if not posts:
            continue

        ids = [p["id"] for p in posts]
        existing = (
            supabase.table("dc_posts")
            .select("id,feedback,created_at,content")
            .in_("id", ids)
            .execute()
        )
        existing_map = {row["id"]: row for row in (existing.data or [])}

        valid_posts = []
        deleted_during_fetch = []
        new_hot_posts = []
        new_content_count = 0

        for p in posts:
            is_rec_tab = p.pop("_is_rec_tab", False)
            prev = existing_map.get(p["id"])
            p["feedback"] = prev.get("feedback", 0) if prev else 0

            if prev and prev.get("content"):
                p["content"] = prev["content"]
                valid_posts.append(p)
            else:
                content = fetch_post_content(
                    p["gallery_id"],
                    p["post_no"],
                    p["title"],
                    p["subject"],
                    is_rec_tab,
                )
                if content is None:
                    deleted_during_fetch.append(p["id"])
                else:
                    p["content"] = content
                    valid_posts.append(p)
                    if p["recommend"] >= 10:
                        new_hot_posts.append(p)
                new_content_count += 1
                time.sleep(random.uniform(0.4, 0.85))

        if valid_posts:
            supabase.table("dc_posts").upsert(valid_posts, on_conflict="id").execute()
        if deleted_during_fetch:
            supabase.table("dc_posts").delete().in_("id", deleted_during_fetch).execute()

        send_hot_alerts(new_hot_posts)
        print(f"총 {len(valid_posts)}건 반영 완료 (신규 본문: {new_content_count}건, 필터 제외: {len(deleted_during_fetch)}건)")
        time.sleep(1.0)

    cleanup_old_posts()


if __name__ == "__main__":
    main()
