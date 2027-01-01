import os
import re
import html
import time
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

KST = timezone(timedelta(hours=9))
HOT_RECOMMEND_THRESHOLD = 10

GALLERIES = [
    {"id": "thesingularity", "name": "특갤"},
    {"id": "ai_utilize", "name": "AI활용"},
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

# scraper.py 상단 session 설정 부분 교체
session = requests.Session()
session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://gall.dcinside.com/",
    "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Upgrade-Insecure-Requests": "1",
})


def load_blocked_rules():
    """Supabase user_weights에서 -500 이하 차단 규칙(작성자/말머리/키워드) 로드"""
    blocked_authors = set()
    blocked_subjects = set()
    blocked_keywords = set()
    try:
        res = supabase.table("user_weights").select("token,score").lte("score", -500).execute()
        for row in (res.data or []):
            tok = (row.get("token") or "").strip().lower()
            if tok.startswith("author:"):
                blocked_authors.add(tok[7:])
            elif tok.startswith("sub:"):
                blocked_subjects.add(tok[4:])
            elif tok:
                blocked_keywords.add(tok)
    except Exception as e:
        print(f"차단 목록 로드 실패: {e}")
    return blocked_authors, blocked_subjects, blocked_keywords


def is_trash_meta(
    title: str,
    subject: str,
    author_display: str,
    author_key: str,
    views: int,
    recommend: int,
    comments: int,
    is_fluid: bool,
    blocked_rules: tuple,
    is_recommend_tab: bool = False,
) -> bool:
    blocked_authors, blocked_subjects, blocked_keywords = blocked_rules
    t_clean = title.strip()
    t_lower = t_clean.lower()

    if author_key and author_key.lower() in blocked_authors:
        return True
    if author_display and author_display.lower() in blocked_authors:
        return True
    if subject and subject.lower() in blocked_subjects:
        return True
    if any(kw in t_lower for kw in blocked_keywords):
        return True

    if any(bad in t_lower for bad in SPAM_KEYWORDS):
        return True
    if is_recommend_tab:
        return False

    is_quality_topic = (
        any(s in subject for s in GOOD_SUBJECTS)
        or any(k in t_lower for k in AI_KEYWORDS)
    )

    if len(t_clean) <= 4 and not is_quality_topic:
        return True
    if comments >= 10 and comments > (recommend + 1) * 2.0:
        return True
    if views >= 150 and (recommend / views) < 0.02 and not is_quality_topic:
        return True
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
    for a in body_el.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href.startswith("http"):
            continue
        if any(skip in href for skip in ("dcinside.com", "dccon", "javascript:")):
            continue
        return href
    return ""


def clean_body_text(body_el) -> str:
    """줄바꿈(<br>, <p>, <div>, <li>)을 보존하고 HTML 엔티티를 복원하여 깔끔한 텍스트 추출"""
    for tag in body_el.select("script, style, .og-div"):
        tag.decompose()

    for br in body_el.find_all("br"):
        br.replace_with("\n")

    for block in body_el.find_all(["p", "div", "li", "blockquote", "tr"]):
        block.append("\n")

    raw_text = html.unescape(body_el.get_text())
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in raw_text.splitlines()]
    joined = "\n".join(lines)
    # 3줄 이상 연속 빈 줄을 2줄(문단 구분)로 정리
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def fetch_post_content(
    gal_id: str,
    post_no: int,
    title: str,
    subject: str,
    blocked_keywords: set,
    is_recommend_tab: bool = False,
):
    view_url = f"https://gall.dcinside.com/mgallery/board/view/?id={gal_id}&no={post_no}"
    time.sleep(random.uniform(0.15, 0.35))
    try:
        resp = session.get(view_url, timeout=10)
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
        text = clean_body_text(body_el)

        if any(kw in text.lower() for kw in blocked_keywords):
            return None

        is_quality_topic = (
            is_recommend_tab
            or any(s in subject for s in GOOD_SUBJECTS)
            or any(k in title.lower() for k in AI_KEYWORDS)
        )
        if len(text.replace("\n", "")) < 50 and not has_media_or_link and not is_quality_topic:
            return None

        if ext_link:
            return f"[LINK:{ext_link}] {text}"[:1500]
        return text[:1500]
    except Exception as e:
        print(f"[{gal_id}_{post_no}] 본문 수집 실패: {e}")
        return ""


def fetch_gallery_page(
    gal_id: str,
    gal_name: str,
    page: int,
    blocked_rules: tuple,
    recommend_only: bool = False,
):
    url = f"https://gall.dcinside.com/mgallery/board/lists/?id={gal_id}&page={page}"
    if recommend_only:
        url += "&exception_mode=recommend"

    resp = session.get(url, timeout=12)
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
        subject = html.unescape(subject_el.get_text(strip=True)) if subject_el else ""

        title_el = row.select_one("td.gall_tit a")
        if not title_el:
            continue

        comments = 0
        reply_box = title_el.select_one("span.reply_num")
        if reply_box:
            c_txt = re.sub(r"[^\d]", "", reply_box.get_text(strip=True))
            comments = int(c_txt) if c_txt.isdigit() else 0
            reply_box.decompose()

        title = html.unescape(re.sub(r"\s+", " ", title_el.get_text(strip=True)))

        writer_el = row.select_one("td.gall_writer")
        nick = html.unescape((writer_el.get("data-nick") or "").strip()) if writer_el else ""
        uid = (writer_el.get("data-uid") or "").strip() if writer_el else ""
        ip = (writer_el.get("data-ip") or "").strip() if writer_el else ""
        is_fluid = bool(ip)

        if uid:
            author_display = f"{nick}({uid})"
            author_key = uid
        elif ip:
            author_display = f"{nick}({ip})"
            author_key = f"{nick}({ip})"
        else:
            author_display = nick
            author_key = nick

        rec_el = row.select_one("td.gall_recommend")
        view_el = row.select_one("td.gall_count")
        recommend = int(rec_el.get_text(strip=True)) if rec_el and rec_el.get_text(strip=True).isdigit() else 0
        views = int(view_el.get_text(strip=True)) if view_el and view_el.get_text(strip=True).isdigit() else 0

        if is_trash_meta(
            title, subject, author_display, author_key,
            views, recommend, comments, is_fluid, blocked_rules, recommend_only
        ):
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
            "author": author_display,
            "created_at": created_at,
            "recommend": recommend,
            "views": views,
            "_is_rec_tab": recommend_only,
        })

    return items


def fetch_gallery(gal_id: str, gal_name: str, blocked_rules: tuple, pages=(1, 2)):
    merged = {}
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [
            executor.submit(fetch_gallery_page, gal_id, gal_name, p, blocked_rules, False)
            for p in pages
        ]
        futures.append(executor.submit(fetch_gallery_page, gal_id, gal_name, 1, blocked_rules, True))

        for fut in as_completed(futures):
            try:
                for item in fut.result():
                    existing_item = merged.get(item["id"])
                    if not existing_item or item["recommend"] >= existing_item["recommend"]:
                        merged[item["id"]] = item
            except Exception as e:
                print(f"[{gal_name}] 페이지 수집 일부 실패: {e}")

    return list(merged.values())


def send_hot_alerts(hot_posts: list):
    if not hot_posts:
        print("텔레그램 알림 대상 없음 (기준 추천수 미달)")
        return
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("텔레그램 환경변수(TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) 미설정으로 알림 건너뜀")
        return

    t_lines = ["🔥 <b>[특갤 핵심 정보글 알림]</b>"]
    for p in hot_posts[:5]:
        tag = "🚀 승격" if p.get("_promoted") else "🆕 신규"
        safe_title = html.escape(p["title"])
        safe_url = html.escape(p["url"], quote=True)
        t_lines.append(f'- [{tag}] <a href="{safe_url}">{safe_title}</a> (추천 {p["recommend"]} / 조회 {p["views"]})')

    try:
        tg_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        resp = session.post(
            tg_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": "\n".join(t_lines),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=6,
        )
        if resp.ok:
            print(f"텔레그램 알림 {len(hot_posts[:5])}건 발송 완료")
        else:
            print(f"텔레그램 응답 오류 ({resp.status_code}): {resp.text}")
    except Exception as e:
        print(f"텔레그램 알림 실패: {e}")


def cleanup_old_data():
    now_utc = datetime.now(timezone.utc)

    post_cutoff = (now_utc - timedelta(days=1)).isoformat()
    res_posts = (
        supabase.table("dc_posts")
        .delete()
        .eq("feedback", 0)
        .lt("created_at", post_cutoff)
        .execute()
    )
    deleted_posts = len(res_posts.data) if res_posts.data else 0

    token_cutoff = (now_utc - timedelta(days=30)).isoformat()
    res_tokens = (
        supabase.table("user_weights")
        .delete()
        .gte("score", -2)
        .lte("score", 2)
        .lt("updated_at", token_cutoff)
        .execute()
    )
    deleted_tokens = len(res_tokens.data) if res_tokens.data else 0

    print(f"자동 정리 완료: 만료 글 {deleted_posts}건, 자투리 토큰 {deleted_tokens}건 삭제")


def main():
    blocked_rules = load_blocked_rules()
    blocked_keywords = blocked_rules[2]

    for g in GALLERIES:
        try:
            posts = fetch_gallery(g["id"], g["name"], blocked_rules, pages=(1, 2))
            print(f"[{g['name']}] 1차 필터 통과 {len(posts)}건 수집 완료")
        except Exception as e:
            print(f"[{g['name']}] 목록 수집 오류: {e}")
            continue

        if not posts:
            continue

        ids = [p["id"] for p in posts]
        existing = (
            supabase.table("dc_posts")
            .select("id,feedback,created_at,content,recommend")
            .in_("id", ids)
            .execute()
        )
        existing_map = {row["id"]: row for row in (existing.data or [])}

        valid_posts = []
        deleted_during_fetch = []
        hot_alert_posts = []
        to_fetch = []

        for p in posts:
            is_rec_tab = p.pop("_is_rec_tab", False)
            prev = existing_map.get(p["id"])
            p["feedback"] = prev.get("feedback", 0) if prev else 0

            if prev and prev.get("content"):
                p["content"] = prev["content"]
                valid_posts.append(p)

                prev_rec = prev.get("recommend") or 0
                if prev_rec < HOT_RECOMMEND_THRESHOLD and p["recommend"] >= HOT_RECOMMEND_THRESHOLD:
                    p["_promoted"] = True
                    hot_alert_posts.append(p)
            else:
                to_fetch.append((p, is_rec_tab))

        with ThreadPoolExecutor(max_workers=4) as executor:
            future_map = {
                executor.submit(
                    fetch_post_content,
                    p["gallery_id"],
                    p["post_no"],
                    p["title"],
                    p["subject"],
                    blocked_keywords,
                    is_rec_tab,
                ): p
                for p, is_rec_tab in to_fetch
            }

            for fut in as_completed(future_map):
                p = future_map[fut]
                content = fut.result()
                if content is None:
                    deleted_during_fetch.append(p["id"])
                else:
                    p["content"] = content
                    valid_posts.append(p)
                    if p["recommend"] >= HOT_RECOMMEND_THRESHOLD:
                        p["_promoted"] = False
                        hot_alert_posts.append(p)

        alerts_to_send = [dict(item) for item in hot_alert_posts]
        for p in valid_posts:
            p.pop("_promoted", None)

        if valid_posts:
            supabase.table("dc_posts").upsert(valid_posts, on_conflict="id").execute()
        if deleted_during_fetch:
            supabase.table("dc_posts").delete().in_("id", deleted_during_fetch).execute()

        send_hot_alerts(alerts_to_send)
        print(f"총 {len(valid_posts)}건 반영 완료 (신규 본문: {len(to_fetch)}건, 필터 제외: {len(deleted_during_fetch)}건)")

    cleanup_old_data()


if __name__ == "__main__":
    main()
