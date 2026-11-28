"""Populate local dev.db Heritage feed AND Telegram channel @ngonsacviet with rich ethnic posts."""

from __future__ import annotations

import argparse
import asyncio
import mimetypes
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ensure SQLite dev DB and auto-seed defaults if run standalone
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/dev.db")
os.environ.setdefault("DB_SSL_REQUIRE", "false")
os.environ.setdefault("AUTO_SEED", "true")
os.environ.setdefault("SEED_DEMO_USER", "true")
os.environ.setdefault("SEED_ADMIN_USER", "true")
os.environ.setdefault("SEED_MOCK_DATA", "true")

from sqlalchemy import delete, func, select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_session, init_db, shutdown_db  # noqa: E402
from app.integrations.telegram_storage import TelegramChannelStorage, format_channel_text  # noqa: E402
from app.models import HeritagePost, HeritagePostComment, HeritagePostLike, User  # noqa: E402
from app.seed import seed  # noqa: E402

ASSETS_DIR = ROOT.parent / "fe" / "assets" / "branding"

SEED_POSTS = [
    {
        "author_email": "lan.nguyen@ngonsacviet.example.com",
        "people_slug": "ede",
        "title": "Không gian văn hóa đại ngàn Tây Nguyên",
        "body": (
            "Khoảnh khắc mây núi và âm hưởng đại ngàn Tây Nguyên — nơi sử thi Đăm Săn, "
            "nhà dài gỗ và nhịp cồng chiêng Ê Đê được gìn giữ qua nhiều thế hệ."
        ),
        "media_type": "video",
        "asset": "ngonsacviet-intro.mp4",
        "status": "approved",
        "hours_ago": 18,
        "likes": [
            "admin@ngonsacviet.example.com",
            "demo@ngonsacviet.example.com",
            "hung.tran@ngonsacviet.example.com",
        ],
        "comments": [
            ("demo@ngonsacviet.example.com", "Thước phim rất có không khí đại ngàn!"),
            ("hung.tran@ngonsacviet.example.com", "Nghe tiếng gió núi mà nhớ Tây Nguyên quá."),
            ("admin@ngonsacviet.example.com", "Đã kiểm duyệt và lưu trữ vào kho di sản Ngôn Sắc Việt."),
        ],
    },
    {
        "author_email": "hung.tran@ngonsacviet.example.com",
        "people_slug": "tay",
        "title": "Hát Then và tiếng đàn Tính bên suối đầu xuân Cao Bằng",
        "body": (
            "Mỗi dịp lễ hội Lồng Tồng, bà con người Tày lại khoác áo chàm, tấu đàn Tính "
            "và cất lên làn điệu Then cầu mùa màng tươi tốt, bản mường bình yên."
        ),
        "media_type": "image",
        "asset": "auth-backdrop.jpg",
        "status": "approved",
        "hours_ago": 14,
        "likes": [
            "admin@ngonsacviet.example.com",
            "demo@ngonsacviet.example.com",
            "lan.nguyen@ngonsacviet.example.com",
            "mai.pham@ngonsacviet.example.com",
        ],
        "comments": [
            ("lan.nguyen@ngonsacviet.example.com", "Áo chàm và đàn Tính đẹp quá!"),
            ("mai.pham@ngonsacviet.example.com", "Rất trân quý tư liệu về nghi lễ Lồng Tồng."),
        ],
    },
    {
        "author_email": "lan.nguyen@ngonsacviet.example.com",
        "people_slug": "bahnar",
        "title": "Nhà rông và nhịp cồng chiêng mừng lúa mới Tây Nguyên",
        "body": (
            "Mái nhà rông cao vút giữa buôn làng Gia Lai – Kon Tum là biểu tượng gắn kết "
            "cộng đồng Ba Na trong mọi mùa lễ hội và sinh hoạt sử thi Hơmon."
        ),
        "media_type": "image",
        "asset": "splash.jpg",
        "status": "approved",
        "hours_ago": 10,
        "likes": [
            "admin@ngonsacviet.example.com",
            "hung.tran@ngonsacviet.example.com",
            "mai.pham@ngonsacviet.example.com",
        ],
        "comments": [
            ("hung.tran@ngonsacviet.example.com", "Bức ảnh nhà rông ấm áp thật sự."),
            ("demo@ngonsacviet.example.com", "Cộng đồng Ba Na vừa có cả audio 654h trên hệ thống nữa!"),
        ],
    },
    {
        "author_email": "demo@ngonsacviet.example.com",
        "people_slug": "cham",
        "title": "Tháp cổ và nét chữ Akhar Thrah lưu truyền qua ngàn năm",
        "body": (
            "Hệ văn tự cổ Akhar Thrah của đồng bào Chăm Ninh Thuận – Bình Thuận được lưu giữ "
            "trên lá buông, bia đá và đang được số hóa song song cùng bản phiên âm Latin."
        ),
        "media_type": "image",
        "asset": "auth-scene.jpg",
        "status": "approved",
        "hours_ago": 6,
        "likes": [
            "admin@ngonsacviet.example.com",
            "lan.nguyen@ngonsacviet.example.com",
        ],
        "comments": [
            ("admin@ngonsacviet.example.com", "Chữ Akhar Thrah cần bảo tồn cả lớp chữ cổ lẫn học liệu song ngữ."),
            ("hung.tran@ngonsacviet.example.com", "Tuyệt vời, vừa tra từ điển vừa xem hình ảnh di sản."),
        ],
    },
    {
        "author_email": "mai.pham@ngonsacviet.example.com",
        "people_slug": "khmer",
        "title": "Đêm hội Ok Om Bok và nghệ thuật sân khấu Dù Kê Nam Bộ",
        "body": (
            "Vào rằm tháng Mười âm lịch, đồng bào Khmer Sóc Trăng – Trà Vinh rộn ràng lễ cúng trăng "
            "Ok Om Bok, đua ghe Ngo trên sông và thưởng thức những vở ca kịch Dù Kê truyền thống."
        ),
        "media_type": "text",
        "asset": None,
        "status": "approved",
        "hours_ago": 4,
        "likes": [
            "admin@ngonsacviet.example.com",
            "demo@ngonsacviet.example.com",
            "lan.nguyen@ngonsacviet.example.com",
        ],
        "comments": [
            ("lan.nguyen@ngonsacviet.example.com", "Mong sớm có dịp đi xem đua ghe Ngo ở Sóc Trăng!"),
        ],
    },
    {
        "author_email": "hung.tran@ngonsacviet.example.com",
        "people_slug": "hmong",
        "title": "Sắc thổ cẩm và tiếng khèn phiên chợ vùng cao Hà Giang",
        "body": (
            "Những bộ váy lanh nhuộm chàm vẽ sáp ong của phụ nữ H'Mông luôn nổi bật giữa sương sớm "
            "cao nguyên đá Đồng Văn – Mèo Vạc."
        ),
        "media_type": "image",
        "asset": "app_icon.jpg",
        "status": "pending",
        "hours_ago": 2,
        "likes": [],
        "comments": [],
    },
    {
        "author_email": "lan.nguyen@ngonsacviet.example.com",
        "people_slug": "muong",
        "title": "Sử thi Đẻ đất đẻ nước trong đêm hội cồng sắc bùa Hòa Bình",
        "body": (
            "Tiếng cồng chiêng Mường vang lên cùng những trường ca Mo Mường kể lại huyền tích "
            "khai thiên lập địa từ ngàn xưa của vùng đất Hòa Bình."
        ),
        "media_type": "text",
        "asset": None,
        "status": "pending",
        "hours_ago": 1,
        "likes": [],
        "comments": [],
    },
]


async def run_seed(reset: bool = False) -> None:
    settings = get_settings()
    (ROOT / "data").mkdir(parents=True, exist_ok=True)
    await init_db(settings.database_url)
    tg = TelegramChannelStorage(
        bot_token=settings.telegram_bot_token,
        channel_id=settings.telegram_channel_id,
        channel_username=settings.telegram_channel_username,
    )
    if not tg.is_configured:
        raise RuntimeError("Telegram chưa được cấu hình trong .env.")

    try:
        async for session in get_session():
            await seed(session)
            if reset:
                existing_posts = (await session.scalars(select(HeritagePost))).all()
                for row in existing_posts:
                    await tg.delete_message(chat_id=row.telegram_chat_id, message_id=row.telegram_message_id)
                await session.execute(delete(HeritagePostComment))
                await session.execute(delete(HeritagePostLike))
                await session.execute(delete(HeritagePost))
                await session.commit()

            count = await session.scalar(select(func.count()).select_from(HeritagePost)) or 0
            if count > 0 and not reset:
                print(f"Database already has {count} HeritagePost rows. Use --reset to recreate.")
                return

            users_by_email = {
                u.email: u for u in (await session.scalars(select(User))).all()
            }
            reviewer = users_by_email.get("admin@ngonsacviet.example.com") or next(iter(users_by_email.values()))
            now = datetime.now(timezone.utc)

            for idx, item in enumerate(SEED_POSTS, start=1):
                author = users_by_email.get(item["author_email"]) or reviewer
                created_at = now - timedelta(hours=item["hours_ago"])
                media_bytes: bytes | None = None
                media_mime: str | None = None
                filename: str | None = None
                if item["asset"]:
                    asset_path = ASSETS_DIR / item["asset"]
                    if not asset_path.is_file():
                        raise FileNotFoundError(f"Thiếu tệp media mẫu: {asset_path}")
                    media_bytes = asset_path.read_bytes()
                    filename = asset_path.name
                    media_mime = mimetypes.guess_type(filename)[0] or (
                        "video/mp4" if item["media_type"] == "video" else "image/jpeg"
                    )

                post = HeritagePost(
                    author_id=author.id,
                    author_name=author.display_name,
                    people_slug=item["people_slug"],
                    title=item["title"],
                    body=item["body"],
                    media_type=item["media_type"],
                    media_mime=media_mime,
                    media_filename=filename,
                    status=item["status"],
                    reviewer_id=reviewer.id if item["status"] == "approved" else None,
                    like_count=len(item["likes"]),
                    comment_count=len(item["comments"]),
                    created_at=created_at,
                    updated_at=created_at,
                )
                session.add(post)
                await session.flush()

                pub = await tg.publish_post(
                    post_id=post.id,
                    author_name=post.author_name,
                    people_slug=post.people_slug,
                    title=post.title,
                    body=post.body,
                    media_type=post.media_type,
                    media_bytes=media_bytes,
                    filename=filename,
                    content_type=media_mime,
                    status=post.status,
                )
                post.telegram_chat_id = pub.get("chat_id")
                post.telegram_message_id = pub.get("message_id")
                post.telegram_file_id = pub.get("file_id")
                post.telegram_thumb_file_id = pub.get("thumb_file_id")

                if post.status == "approved":
                    await tg.mark_approved(
                        chat_id=post.telegram_chat_id,
                        message_id=post.telegram_message_id,
                        has_media=post.media_type in ("image", "video"),
                        caption_or_text=format_channel_text(
                            post_id=post.id,
                            author_name=post.author_name,
                            people_slug=post.people_slug,
                            title=post.title,
                            body=post.body,
                            status="approved",
                            has_media=post.media_type in ("image", "video"),
                        ),
                    )

                for email in item["likes"]:
                    liker = users_by_email.get(email)
                    if liker is not None:
                        session.add(
                            HeritagePostLike(
                                post_id=post.id,
                                user_id=liker.id,
                                created_at=created_at + timedelta(minutes=10),
                            )
                        )

                for c_idx, (c_email, c_body) in enumerate(item["comments"], start=1):
                    commenter = users_by_email.get(c_email)
                    if commenter is not None:
                        session.add(
                            HeritagePostComment(
                                post_id=post.id,
                                user_id=commenter.id,
                                author_name=commenter.display_name,
                                body=c_body,
                                created_at=created_at + timedelta(minutes=15 * c_idx),
                            )
                        )

                await session.commit()
                print(
                    f"[{idx}/{len(SEED_POSTS)}] Seeded {post.status:8s} {post.media_type:5s} "
                    f"({post.people_slug}) tg_msg={post.telegram_message_id} file={bool(post.telegram_file_id)}"
                )
            break
    finally:
        await shutdown_db()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="Clear existing HeritagePost rows and re-seed")
    args = parser.parse_args()
    asyncio.run(run_seed(reset=args.reset))


if __name__ == "__main__":
    main()
