"""
techionn — ربات ایده‌های استارتاپی جهان

هدف کانال: خبر استارتاپ‌های دنیا که هنوز مشابهشان در ایران نیست،
تا از روی آن‌ها برای اجرای ایده در ایران الهام گرفته شود.

تفاوت با نسخه‌ی قبلی:
- فقط منابع تخصصی استارتاپی خارجی (منابع عمومی و ایرانی حذف شدند).
- هر خبر قبل از ارسال با دو امتیاز سنجیده می‌شود: کیفیت/تازگی ایده و
  قابلیت بومی‌سازی در ایران. فقط خبرهای بالای آستانه منتشر می‌شوند.
- در هر اجرا حداکثر چند پست برتر منتشر می‌شود، نه هر خبری که رد شود.
- قالب پست ثابت است و بخش «فرصت در ایران» دارد.
- هیستوری فقط بعد از ارسال موفق به تلگرام ذخیره می‌شود و یک بار در
  پایان اجرا push می‌شود.
"""

import calendar
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone

import feedparser
import google.generativeai as genai
import requests
from bs4 import BeautifulSoup

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-3.5-flash-lite")

HISTORY_FILE = "history.txt"
HISTORY_MAX_LINES = 5000
TELEGRAM_CAPTION_LIMIT = 1024
SAFE_SLEEP = 3

# --- تنظیمات کیفیت (قابل تغییر) ---
LOOKBACK_HOURS = 4        # پنجره‌ی بررسی خبرها
MAX_POSTS_PER_RUN = 3     # سقف پست در هر اجرا (هر ۲ ساعت)
MAX_SCORED_PER_RUN = 40   # سقف خبرهایی که با مدل امتیازدهی می‌شوند
MIN_SCORE = 7             # حداقل امتیاز کیفیت/تازگی ایده (از ۱۰)
MIN_IRAN_FIT = 5          # حداقل قابلیت بومی‌سازی در ایران (از ۱۰)

# فقط منابع تخصصی استارتاپی. منابع عمومی (The Verge، Wired، WSJ، CNBC،
# VentureBeat، Zoomit و ...) و منابع ایرانی عمداً حذف شده‌اند؛ چون هدف
# کانال ایده گرفتن از استارتاپ‌های خارج از ایران است.
RSS_URLS = [
    "https://techcrunch.com/category/startups/feed/",   # آمریکا/جهان
    "https://news.crunchbase.com/feed/",                # تأمین مالی جهان
    "https://sifted.eu/feed/",                          # اروپا
    "https://www.eu-startups.com/feed/",                # اروپا
    "https://siliconcanals.com/feed/",                  # اروپا
    "https://www.techinasia.com/feed",                  # آسیا
    "https://e27.co/index_wp.php/feed/",                # جنوب‌شرق آسیا
    "https://inc42.com/feed/",                          # هند
    "https://www.wamda.com/rss",                        # خاورمیانه و شمال آفریقا
    "https://www.menabytes.com/feed/",                  # خاورمیانه و شمال آفریقا
    "https://disrupt-africa.com/feed/",                 # آفریقا
    "https://techcabal.com/feed/",                      # آفریقا
]

# فیلتر ارزان قبل از مدل: تیتر/خلاصه باید دست‌کم یک نشانه‌ی استارتاپی
# داشته باشد تا سهمیه‌ی مدل روی خبرهای بی‌ربط هدر نرود.
STARTUP_SIGNAL = re.compile(
    r"\b(startup|start-up|raises?|raised|funding|seed|series [a-e]\b|pre-seed|"
    r"acquir\w+|launch\w*|founder|venture|unicorn|valuation|accelerator|"
    r"incubator|scaleup|scale-up|fintech|healthtech|edtech|agritech|"
    r"proptech|insurtech|logistics platform|marketplace|saas)\b",
    re.IGNORECASE,
)

# خبرهای غول‌های فناوری و موضوعات بی‌ربط، حتی اگر از منبع استارتاپی بیایند.
BLOCKLIST = re.compile(
    r"\b(iphone|ipad|macbook|windows \d+|android \d+|galaxy s\d+|pixel \d+|"
    r"playstation|xbox|nintendo|stock price|share price|gold price|"
    r"bitcoin price|ethereum price|box office|movie|series finale)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- هیستوری
def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def commit_history(new_lines):
    """خطوط جدید را اضافه و هیستوری را یک بار در پایان اجرا push می‌کند."""
    if not new_lines:
        return
    try:
        lines = (load_history() + new_lines)[-HISTORY_MAX_LINES:]
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        def git(*args):
            return subprocess.run(["git", *args], capture_output=True, text=True)

        git("config", "--global", "user.name", "News Bot")
        git("config", "--global", "user.email", "bot@noreply.github.com")
        git("add", HISTORY_FILE)
        if git("diff", "--cached", "--quiet").returncode == 0:
            print("History unchanged; nothing to commit.")
            return
        git("commit", "-m", "Update history")
        for attempt in range(3):
            push = git("push")
            if push.returncode == 0:
                print("History pushed.")
                return
            print(f"Push failed (attempt {attempt + 1}): {push.stderr.strip()}")
            git("pull", "--rebase")
        print("WARNING: history could not be pushed; posts may repeat next run.")
    except Exception as e:
        print(f"History commit error: {e}")


# ---------------------------------------------------------------- تلگرام
def _post_to_telegram(method, data):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    try:
        resp = requests.post(url, data=data, timeout=30)
        if resp.ok:
            return True
        print(f"Telegram {method} rejected ({resp.status_code}): {resp.text[:300]}")
        return False
    except Exception as e:
        print(f"Send Error: {e}")
        return False


def send_to_telegram(message, image_url=None):
    """True فقط وقتی تلگرام پیام را واقعاً قبول کرده باشد."""
    if image_url and len(message) <= TELEGRAM_CAPTION_LIMIT:
        if _post_to_telegram("sendPhoto", {
            "chat_id": CHANNEL_ID, "photo": image_url,
            "caption": message, "parse_mode": "Markdown",
        }):
            return True
        if _post_to_telegram("sendPhoto", {
            "chat_id": CHANNEL_ID, "photo": image_url, "caption": message,
        }):
            return True

    text = message if len(message) <= 4096 else message[:4093] + "..."
    if _post_to_telegram("sendMessage", {
        "chat_id": CHANNEL_ID, "text": text, "parse_mode": "Markdown",
    }):
        return True
    return _post_to_telegram("sendMessage", {"chat_id": CHANNEL_ID, "text": text})


# ---------------------------------------------------------------- مدل
def _ask(prompt):
    res = model.generate_content(prompt).text
    time.sleep(SAFE_SLEEP)
    return res


def score_news(title, summary):
    """امتیازدهی سخت‌گیرانه. خروجی: dict یا None اگر خبر رد شود."""
    prompt = f"""
Role: Strict scout for a Persian Telegram channel whose ONLY purpose is:
discovering startups around the world whose idea does NOT yet exist in Iran,
so readers can get inspired to build a local version in Iran.

News title: "{title}"
Summary: "{summary[:1500]}"

Score this news. Be strict: most news should be rejected.

REJECT (score low) if any of these apply:
- It is not about a specific named startup/scaleup (general tech news,
  market reports, opinion, policy, events, awards, fund announcements
  without a specific startup, listicles/roundups).
- The company is a big tech giant or large public corporation
  (Google, Apple, Microsoft, Meta, Amazon, Nvidia, OpenAI, Tesla, ...)
  UNLESS the story is that giant acquiring/investing in a named startup.
- Consumer gadget/app updates, crypto prices, stock market, politics,
  celebrity, entertainment, sports.
- The idea cannot plausibly be built in Iran: depends on foreign
  regulation/licences, huge capital (semiconductors, rockets, fusion),
  defence, or infrastructure Iran does not have.
- An equivalent service is already well established in Iran
  (e.g. ride-hailing, food delivery, general e-commerce marketplaces,
  classifieds, music streaming) unless the model is clearly different.

Score high only when: a named startup, a concrete event (funding, launch,
growth numbers, acquisition, expansion), a novel or clearly explained
business model/product, and a realistic Iran-localization angle.

Reply in EXACTLY this format, nothing else:
SCORE: <0-10 quality/novelty of the startup idea and event>
IRAN_FIT: <0-10 how realistically this could be built/localized in Iran>
STARTUP: <startup name, or NONE>
COUNTRY: <country or region, or UNKNOWN>
"""
    try:
        text = _ask(prompt)
    except Exception as e:
        print(f"Scoring error: {e}")
        return None

    def grab(label, cast=str):
        m = re.search(rf"{label}:\s*(.+)", text, re.IGNORECASE)
        if not m:
            return None
        value = m.group(1).strip()
        try:
            return cast(value)
        except (TypeError, ValueError):
            return None

    score = grab("SCORE", lambda v: int(re.search(r"\d+", v).group()))
    iran_fit = grab("IRAN_FIT", lambda v: int(re.search(r"\d+", v).group()))
    startup = grab("STARTUP")
    if score is None or iran_fit is None or not startup or startup.upper() == "NONE":
        return None
    return {
        "score": score,
        "iran_fit": iran_fit,
        "startup": startup,
        "country": grab("COUNTRY") or "نامشخص",
    }


def check_is_duplicate_topic(new_title, history_lines):
    recent = [line.split("|", 1)[1] for line in history_lines[-100:]
              if "|" in line]
    if not recent:
        return False
    prompt = f"""
List of recently posted titles: {recent}
New title: "{new_title}"
Is the new title about the SAME startup AND SAME event as any in the list?
Reply ONLY with YES or NO.
"""
    try:
        return "YES" in _ask(prompt).strip().upper()
    except Exception as e:
        print(f"Duplicate-check error: {e}")
        return False


def generate_post(title, content, scored, link):
    prompt = f"""
Role: Editor of a Persian Telegram channel (@techionn) about startup ideas
from around the world that could be built in Iran.

Original title: {title}
Startup: {scored['startup']} ({scored['country']})
Article content: {content[:6000]}

Write the post in clear, professional Persian, in EXACTLY this structure:

🚀 *<نام استارتاپ> — <کشور>*
<یک جمله: این استارتاپ دقیقاً چه کار می‌کند و خبرش چیست>

💰 *اتفاق خبر:* <مبلغ جذب سرمایه/رشد/خرید و جزئیات مهم؛ فقط اگر در متن هست، وگرنه این بخش را حذف کن>
🧩 *مدل کسب‌وکار:* <درآمدش از کجاست و مشتری‌اش کیست؛ فقط بر اساس متن>
💡 *چرا جالب است:* <نکته‌ی تازه یا متفاوت ایده در ۱-۲ جمله>
🇮🇷 *فرصت در ایران:* <اگر در ایران ساخته شود چه شکلی می‌شود، مشتری ایرانی‌اش کیست و مهم‌ترین مانعش چیست؛ ۲-۳ جمله، واقع‌بینانه و بدون اغراق>

🔗 منبع: {link}
#استارتاپ_جهان #ایده_استارتاپی
🆔 @techionn

Rules:
- Do NOT invent facts, numbers, funding or users that are not in the article.
  The Iran section is analysis, clearly framed as an opportunity, not a fact.
- No greeting, no slang, no clickbait. Keep the whole post under 950 characters.
- Keep the startup name in Latin letters as written above.
"""
    try:
        return _ask(prompt).strip()
    except Exception as e:
        print(f"Generation error: {e}")
        return None


# ---------------------------------------------------------------- فیدها
def clean_text(html_text):
    if not html_text:
        return ""
    return BeautifulSoup(html_text, "html.parser").get_text(" ", strip=True)


def extract_image(entry):
    try:
        if "media_content" in entry:
            return entry.media_content[0]["url"]
        for link in entry.get("links", []):
            if link.get("type", "").startswith("image/") and link.get("href"):
                return link["href"]
        html_text = ""
        if "content" in entry:
            html_text += entry.content[0].value
        html_text += entry.get("summary", "")
        if html_text:
            for img in BeautifulSoup(html_text, "html.parser").find_all("img"):
                src = img.get("src", "")
                if src and "icon" not in src and "emoji" not in src:
                    return src
    except Exception:
        pass
    return None


def fetch_candidates(history_links):
    """خبرهای تازه‌ی همه‌ی منابع را جمع می‌کند (بدون امتیازدهی)."""
    threshold = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    candidates = []
    for url in RSS_URLS:
        try:
            resp = requests.get(
                url, timeout=20,
                headers={"User-Agent": "Mozilla/5.0 (techionn news bot)"},
            )
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"Feed error {url}: {e}")
            continue

        for entry in feed.entries:
            link = entry.get("link")
            title = entry.get("title", "").strip()
            if not link or not title or link in history_links:
                continue
            published = entry.get("published_parsed") or entry.get("updated_parsed")
            if not published:
                continue
            pub_date = datetime.fromtimestamp(
                calendar.timegm(published), tz=timezone.utc)
            if pub_date < threshold:
                continue

            summary = clean_text(entry.get("summary", ""))
            haystack = f"{title} {summary}"
            if BLOCKLIST.search(haystack):
                continue
            if not STARTUP_SIGNAL.search(haystack):
                continue

            content = summary
            if "content" in entry:
                content = clean_text(entry.content[0].value) or summary
            candidates.append({
                "title": title,
                "link": link,
                "summary": summary,
                "content": content,
                "image": extract_image(entry),
            })
    return candidates


def check_feeds():
    history_lines = load_history()
    history_links = {line.split("|", 1)[0] for line in history_lines}
    seen_lines = []  # خبرهای بررسی‌شده تا دوباره امتیازدهی نشوند

    candidates = fetch_candidates(history_links)
    print(f"{len(candidates)} candidates after pre-filter")

    scored = []
    for cand in candidates[:MAX_SCORED_PER_RUN]:
        result = score_news(cand["title"], cand["summary"] or cand["title"])
        seen_lines.append(f"{cand['link']}|{cand['title']}")
        if not result:
            continue
        print(f"  {result['score']}/{result['iran_fit']}  {cand['title'][:80]}")
        if result["score"] >= MIN_SCORE and result["iran_fit"] >= MIN_IRAN_FIT:
            scored.append({**cand, **result})

    # بهترین‌ها اول؛ سقف پست در هر اجرا
    scored.sort(key=lambda c: (c["score"] + c["iran_fit"]), reverse=True)

    posted = 0
    for cand in scored:
        if posted >= MAX_POSTS_PER_RUN:
            break
        if check_is_duplicate_topic(cand["title"], history_lines + seen_lines):
            continue
        post = generate_post(cand["title"], cand["content"], cand, cand["link"])
        if not post:
            # ارسال نشد؛ از seen حذفش کن تا اجرای بعدی دوباره تلاش شود
            seen_lines = [l for l in seen_lines
                          if not l.startswith(cand["link"] + "|")]
            continue
        if send_to_telegram(post, cand["image"]):
            posted += 1
            print(f"Posted: {cand['title'][:80]}")
        else:
            seen_lines = [l for l in seen_lines
                          if not l.startswith(cand["link"] + "|")]

    print(f"Posted {posted} of {len(scored)} above-threshold candidates")
    commit_history(seen_lines)


if __name__ == "__main__":
    check_feeds()
