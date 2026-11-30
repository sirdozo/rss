from asyncio import Lock
from html import escape, unescape
from json import dumps
from re import DOTALL, IGNORECASE, findall
from re import match as re_match
from re import sub as re_sub
from time import time
from urllib.parse import parse_qs, quote, urljoin, urlparse
from xml.etree import ElementTree as ET

from niquests import AsyncSession
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import (
    API_HASH,
    API_ID,
    BOT_TOKEN,
    BTN_PER_ROW,
    CACHE_TTL,
    FEED_URL,
    MAX_DEPTH,
    MAX_LINKS,
    MAX_PAGE,
    POST_CACHE_TTL,
    SCRAPE_POST,
    USER_AGENT,
)

app = Client("tamilmv_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

_cache = {"t": 0.0, "data": None}
_lock = Lock()
_post_cache = {}

KNOWN_KEYS = {"title", "link", "guid", "pubDate", "description", "postUrl", "fileCount"}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def esc(v) -> str:
    return escape(str(v))


def short(text, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def is_url(v) -> bool:
    return isinstance(v, str) and re_match(r"https?://\S+$", v.strip()) is not None


def is_empty(v) -> bool:
    return v is None or v == "" or v == [] or v == {}


def is_container(v) -> bool:
    return isinstance(v, (dict, list))


def label_of(key) -> str:
    return esc(str(key).replace("_", " ").replace("-", " ").strip().title())


def anchor(url: str, text: str = "Link") -> str:
    return f'<a href="{escape(url.strip(), quote=True)}">{esc(text)}</a>'


def fmt_scalar(v) -> str:
    if isinstance(v, bool):
        return "Yes" if v else "No"
    s = str(v).strip()
    if is_url(s):
        return anchor(s)
    if s.startswith("magnet:"):
        return f"<code>{esc(s[:1500])}</code>"
    return esc(short(s, 400))


def to_py(el):
    text = (el.text or "").strip()
    attrs = {local(k): v for k, v in el.attrib.items()}
    kids = list(el)
    if not kids and not attrs:
        return text
    data = dict(attrs)
    if text:
        data["text"] = text
    for kid in kids:
        name = local(kid.tag)
        val = to_py(kid)
        if name in data:
            if isinstance(data[name], list):
                data[name].append(val)
            else:
                data[name] = [data[name], val]
        else:
            data[name] = val
    return data


def parse_feed(content: bytes) -> dict:
    root = ET.fromstring(content)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("Invalid RSS: channel missing")
    meta, items = {}, []
    for child in channel:
        name = local(child.tag)
        if name == "item":
            value = to_py(child)
            items.append(value if isinstance(value, dict) else {"title": str(value)})
        else:
            meta[name] = to_py(child)
    return {"meta": meta, "items": items}


async def get_feed(force: bool = False) -> dict:
    async with _lock:
        fresh = time() - _cache["t"] < CACHE_TTL
        if not force and _cache["data"] and fresh:
            return _cache["data"]
        last_error = None
        for _ in range(2):
            try:
                async with AsyncSession(timeout=30) as client:
                    response = await client.get(FEED_URL)
                response.raise_for_status()
                data = parse_feed(response.content)
                _cache["data"] = data
                _cache["t"] = time()
                return data
            except Exception as error:
                last_error = error
        if _cache["data"]:
            return _cache["data"]
        raise last_error


def magnet_name(magnet: str) -> str:
    dn = parse_qs(urlparse(magnet).query).get("dn")
    return dn[0] if dn else "Magnet"


def compact_magnet(magnet: str) -> str:
    if len(magnet) <= 1200:
        return magnet
    q = parse_qs(urlparse(magnet).query)
    xt = q.get("xt", [""])[0]
    dn = q.get("dn", [""])[0]
    return f"magnet:?xt={xt}" + (f"&dn={quote(dn)}" if dn else "")


def parse_post_links(html: str, base_url: str) -> dict:
    magnets, seen = [], set()
    for m in findall(r'href=["\'](magnet:\?[^"\']+)["\']', html, IGNORECASE):
        m = unescape(m).strip()
        if m not in seen:
            seen.add(m)
            magnets.append(m)

    torrents, seen_t = [], set()
    pattern = r'<a[^>]+href=["\']([^"\']*attachment\.php[^"\']*)["\'][^>]*>(.*?)</a>'
    for href, label in findall(pattern, html, IGNORECASE | DOTALL):
        link = urljoin(base_url, unescape(href).strip())
        name = unescape(re_sub(r"<[^>]+>", "", label)).strip()
        if link not in seen_t:
            seen_t.add(link)
            torrents.append((link, name))

    return {"magnets": magnets, "torrents": torrents}


async def get_post_links(url: str) -> dict | None:
    now = time()
    hit = _post_cache.get(url)
    if hit and now - hit[0] < POST_CACHE_TTL:
        return hit[1]
    try:
        async with AsyncSession(timeout=30) as client:
            response = await client.get(url, headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        result = parse_post_links(response.text, url)
    except Exception:
        return None
    _post_cache[url] = (now, result)
    return result


def post_lines(links: dict) -> list[str]:
    out = []
    if links["magnets"]:
        out.append("<b>🧲 Magnet Links:</b>")
        for i, m in enumerate(links["magnets"][:MAX_LINKS], 1):
            out.append(f"{i}. {esc(short(magnet_name(m), 90))}")
            out.append(f"<code>{esc(compact_magnet(m))}</code>")
    if links["torrents"]:
        if out:
            out.append("")
        out.append("<b>📦 Torrent Files:</b>")
        for i, (href, name) in enumerate(links["torrents"][:MAX_LINKS], 1):
            out.append(f"{i}. {anchor(href, short(name or 'Torrent', 80))}")
    if not out:
        out.append("<i>No download links found on the post page.</i>")
    return out


def needs_scrape(item: dict) -> bool:
    count = str(item.get("fileCount") or "0").strip()
    has_extra = any(k not in KNOWN_KEYS and not is_empty(v) for k, v in item.items())
    return count in ("0", "") and not has_extra


def render(value, depth: int = 0) -> list[str]:
    pad = "  " * depth
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            if is_empty(v):
                continue
            lbl = f"<b>{label_of(k)}:</b>"
            if is_container(v):
                if depth >= MAX_DEPTH:
                    raw = dumps(v, ensure_ascii=False, default=str)
                    out.append(f"{pad}{lbl} <code>{esc(short(raw, 200))}</code>")
                else:
                    sub = render(v, depth + 1)
                    if sub:
                        out.append(f"{pad}{lbl}")
                        out.extend(sub)
            else:
                out.append(f"{pad}{lbl} {fmt_scalar(v)}")
    elif isinstance(value, list):
        for i, item in enumerate(value, 1):
            if is_empty(item):
                continue
            if is_container(item):
                sub = render(item, depth + 1)
                if sub:
                    out.append(f"{pad}<b>#{i}</b>")
                    out.extend(sub)
            else:
                out.append(f"{pad}• {fmt_scalar(item)}")
    else:
        out.append(f"{pad}{fmt_scalar(value)}")
    return out


def item_lines(item: dict, idx: int, total: int, extra: list[str] | None) -> list[str]:
    lines = [f"<b>{esc(item.get('title') or 'Untitled')}</b>", ""]
    lines.append(f"<b>🔢 Post:</b> {idx + 1}/{total}")

    pub = item.get("pubDate")
    if pub:
        lines.append(f"<b>📅 Published:</b> {esc(pub)}")

    post_url = item.get("postUrl") or item.get("link")
    if is_url(post_url):
        lines.append(f"<b>🔗 Source:</b> {anchor(post_url, 'Open Post')}")

    lines.append(f"<b>📁 Files:</b> {esc(item.get('fileCount', 0))}")

    desc = re_sub(r"\s+", " ", str(item.get("description") or "")).strip()
    if desc:
        lines.extend(["", "<b>📝 Description:</b>", f"<i>{esc(short(desc, 700))}</i>"])

    extras = {k: v for k, v in item.items() if k not in KNOWN_KEYS}
    body = render(extras)
    if body:
        lines.extend(["", *body])

    if extra:
        lines.extend(["", *extra])
    return lines


def paginate(lines: list[str]) -> list[str]:
    pages, cur, size = [], [], 0
    for line in lines:
        if cur and size + len(line) + 1 > MAX_PAGE:
            pages.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        pages.append("\n".join(cur))
    return pages or ["No details."]


def index_view(data: dict) -> tuple[str, InlineKeyboardMarkup]:
    meta, items = data["meta"], data["items"]
    title = meta.get("title") if isinstance(meta.get("title"), str) else "RSS Feed"
    lines = [f"<b>{esc(title)}</b>"]
    if isinstance(meta.get("lastBuildDate"), str):
        lines.append(f"<i>Updated: {esc(meta['lastBuildDate'])}</i>")
    lines.append(f"<b>Total posts:</b> {len(items)}")
    lines.append("")
    for i, it in enumerate(items, 1):
        lines.append(f"<b>{i}.</b> {esc(short(it.get('title') or 'Untitled', 110))}")
    lines.extend(["", "<i>Tap a number to view full details.</i>"])

    buttons = [
        InlineKeyboardButton(str(i), callback_data=f"tmv:o:{i - 1}:0")
        for i in range(1, len(items) + 1)
    ]
    rows = [buttons[i : i + BTN_PER_ROW] for i in range(0, len(buttons), BTN_PER_ROW)]
    rows.append([InlineKeyboardButton("🔄 Refresh", callback_data="tmv:r")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def detail_view(
    data: dict, idx: int, page: int, extra: list[str] | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    items = data["items"]
    item = items[idx]
    pages = paginate(item_lines(item, idx, len(items), extra))
    page = max(0, min(page, len(pages) - 1))

    rows = []
    if len(pages) > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️", callback_data=f"tmv:o:{idx}:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page + 1}/{len(pages)}", callback_data="tmv:n"))
        if page < len(pages) - 1:
            nav.append(InlineKeyboardButton("➡️", callback_data=f"tmv:o:{idx}:{page + 1}"))
        rows.append(nav)

    pn = []
    if idx > 0:
        pn.append(InlineKeyboardButton("⏮ Prev Post", callback_data=f"tmv:o:{idx - 1}:0"))
    if idx < len(items) - 1:
        pn.append(InlineKeyboardButton("Next Post ⏭", callback_data=f"tmv:o:{idx + 1}:0"))
    if pn:
        rows.append(pn)

    last = [InlineKeyboardButton("📋 All Posts", callback_data="tmv:l")]
    post_url = item.get("postUrl") or item.get("link")
    if is_url(post_url):
        last.append(InlineKeyboardButton("🌐 Open", url=post_url.strip()))
    rows.append(last)

    return pages[page], InlineKeyboardMarkup(rows)


async def safe_edit(msg: Message, text: str, markup: InlineKeyboardMarkup):
    try:
        await msg.edit_text(
            text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except MessageNotModified:
        pass


@app.on_message(filters.command(["start", "tamilmv"]))
async def tamilmv_cmd(_, message: Message):
    wait = await message.reply_text(
        "<i>Fetching latest TamilMV posts...</i>",
        parse_mode=ParseMode.HTML,
    )
    try:
        data = await get_feed()
        text, markup = index_view(data)
    except Exception:
        await wait.edit_text(
            "<b>Error:</b> <code>Could not fetch the RSS feed right now.</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await safe_edit(wait, text, markup)


@app.on_callback_query(filters.regex(r"^tmv:"))
async def tamilmv_cb(_, query: CallbackQuery):
    parts = query.data.split(":")
    action = parts[1]

    if action == "n":
        return await query.answer()

    try:
        data = await get_feed(force=(action == "r"))
    except Exception:
        return await query.answer("Could not fetch the feed.", show_alert=True)

    if action in ("l", "r"):
        text, markup = index_view(data)
        await safe_edit(query.message, text, markup)
        return await query.answer("Refreshed" if action == "r" else None)

    if action == "o":
        idx, page = int(parts[2]), int(parts[3])
        if not 0 <= idx < len(data["items"]):
            return await query.answer(
                "Post not found, refresh the list.", show_alert=True
            )

        await query.answer()
        item = data["items"][idx]
        extra = None

        if SCRAPE_POST and needs_scrape(item):
            link = item.get("postUrl") or item.get("link")
            if is_url(link):
                links = await get_post_links(link.strip())
                extra = (
                    post_lines(links)
                    if links is not None
                    else ["<i>Could not load links from the post page.</i>"]
                )

        text, markup = detail_view(data, idx, page, extra)
        await safe_edit(query.message, text, markup)
        return

    await query.answer()


if __name__ == "__main__":
    app.run()
