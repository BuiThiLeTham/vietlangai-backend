from app.models import HeritagePost, HeritagePostComment


def serialize_post(
    post: HeritagePost,
    *,
    liked_by_me: bool,
    channel_username: str = "",
    recent_comments: list[dict] | None = None,
) -> dict:
    username = channel_username.strip().lstrip("@")
    telegram_url = (
        f"https://t.me/{username}/{post.telegram_message_id}"
        if username and post.telegram_message_id
        else None
    )
    return {
        "id": post.id,
        "author_id": post.author_id,
        "author_name": post.author_name,
        "people_slug": post.people_slug,
        "title": post.title,
        "body": post.body,
        "media_type": post.media_type,
        "media_mime": post.media_mime,
        "media_filename": post.media_filename,
        "media_url": f"/v1/heritage/media/{post.telegram_file_id}" if post.telegram_file_id else None,
        "thumb_url": (
            f"/v1/heritage/media/{post.telegram_thumb_file_id}"
            if post.telegram_thumb_file_id
            else None
        ),
        "telegram_message_id": post.telegram_message_id,
        "telegram_url": telegram_url,
        "status": post.status,
        "review_note": post.review_note,
        "like_count": post.like_count,
        "comment_count": post.comment_count,
        "liked_by_me": liked_by_me,
        "recent_comments": recent_comments or [],
        "created_at": post.created_at.isoformat() if post.created_at else None,
        "updated_at": post.updated_at.isoformat() if post.updated_at else None,
    }


def serialize_comment(comment: HeritagePostComment) -> dict:
    return {
        "id": comment.id,
        "post_id": comment.post_id,
        "user_id": comment.user_id,
        "author_name": comment.author_name,
        "body": comment.body,
        "created_at": comment.created_at.isoformat() if comment.created_at else None,
    }
