"""Normalize public fields from TikTok web API responses."""

from datetime import UTC, datetime
from urllib.parse import quote, urlsplit


def mapping(value):
    return value if isinstance(value, dict) else {}


def sequence(value):
    return value if isinstance(value, list) else []


def identifier(value):
    if type(value) is int:
        return str(value)
    return value if isinstance(value, str) and value else None


def timestamp(value):
    try:
        return datetime.fromtimestamp(int(value), UTC).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def urls(value):
    if isinstance(value, dict):
        value = value.get("urlList", value.get("url_list"))
    if isinstance(value, str):
        value = [value]
    return list(dict.fromkeys(
        url for url in sequence(value)
        if isinstance(url, str) and url.startswith(("https://", "http://"))
    ))


def author(value):
    if isinstance(value, str):
        value = {"uniqueId": value}
    user = mapping(value)
    return {
        "id": identifier(user.get("id") or user.get("uid")),
        "username": user.get("uniqueId") or user.get("unique_id"),
        "display_name": user.get("nickname"),
    }


def parse_video(item):
    video_id = identifier(item.get("id") or item.get("aweme_id"))
    if not video_id or not video_id.isascii() or not video_id.isdecimal():
        return None
    creator = author(item.get("author"))
    media = mapping(item.get("video"))
    image_post = mapping(item.get("imagePost") or item.get("image_post_info"))
    stats = mapping(item.get("statsV2")) | mapping(item.get("stats"))
    username = creator["username"]
    path = f"/@{quote(username, safe='')}" if isinstance(username, str) and username else ""
    kind = "photo" if image_post else "video"
    return {
        "id": video_id,
        "url": f"https://www.tiktok.com{path}/{kind}/{video_id}",
        "author": creator,
        "description": item.get("desc"),
        "published_at": timestamp(item.get("createTime", item.get("create_time"))),
        "likes": stats.get("diggCount"),
        "comment_count": stats.get("commentCount"),
        "views": stats.get("playCount"),
        "shares": stats.get("shareCount"),
        "favorites": stats.get("collectCount"),
        "duration_seconds": media.get("duration"),
        "cover_urls": urls(media.get("cover")) + urls(media.get("dynamicCover")),
        "video_urls": urls(media.get("playAddr")) + urls(media.get("downloadAddr")),
        "image_urls": [
            url for image in sequence(image_post.get("images"))
            for url in urls(mapping(image).get("imageURL") or mapping(image).get("display_image"))
        ],
        "hashtags": [
            tag["title"] for tag in sequence(item.get("challenges"))
            if isinstance(tag, dict) and isinstance(tag.get("title"), str)
        ],
        "music": {
            key: value for key, value in mapping(item.get("music")).items()
            if key in {"id", "title", "authorName", "original"}
        },
    }


def parse_search(payload):
    for key in ("item_list", "itemList", "data"):
        entries = payload.get(key)
        if isinstance(entries, list):
            break
    else:
        raise ValueError("Search response has no recognized results list")
    videos = []
    for entry in entries:
        entry = mapping(entry)
        item = mapping(entry.get("item") or entry.get("itemStruct") or entry.get("aweme_info") or entry)
        video = parse_video(item)
        if video:
            videos.append(video)
    if entries and not videos:
        raise ValueError("Search results contain no recognized video objects")
    return videos


def parse_comments(payload, video_id):
    entries = payload.get("comments")
    if entries is None and "comments" in payload and payload.get("total") in (0, "0"):
        entries = []
    if not isinstance(entries, list):
        raise ValueError("Comment response has no recognized comments list")
    comments = {}
    for entry in entries:
        comment = mapping(entry)
        comment_id = identifier(comment.get("cid") or comment.get("id"))
        parent_id = identifier(comment.get("aweme_id") or comment.get("awemeId"))
        if not comment_id or parent_id not in (None, video_id):
            continue
        comments.setdefault(comment_id, {
            "id": comment_id,
            "text": comment.get("text"),
            "author": author(comment.get("user")),
            "published_at": timestamp(comment.get("create_time", comment.get("createTime"))),
            "likes": comment.get("digg_count", comment.get("diggCount")),
            "reply_count": comment.get("reply_comment_total"),
            "pinned": comment.get("is_pinned"),
        })
    if entries and not comments:
        raise ValueError("Comment response contains no recognized comments for this video")
    return list(comments.values())


def api_kind(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if host != "tiktok.com" and not host.endswith(".tiktok.com"):
        return None
    path = parsed.path.rstrip("/")
    if path in {"/api/search/item/full", "/api/search/item"}:
        return "search"
    if path == "/api/comment/list":
        return "comments"
    return None
