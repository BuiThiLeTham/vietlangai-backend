def _login(client, email: str, password: str) -> dict:
    return client.post("/v1/auth/login", json={"email": email, "password": password}).json()


def test_heritage_feed_full_lifecycle_and_moderation(client, fake_telegram):
    member = client.post(
        "/v1/auth/register",
        json={
            "email": "heritage-member@ngonsacviet.example.com",
            "password": "Member1234",
            "display_name": "Y Nhu",
        },
    ).json()
    m_headers = {"Authorization": f"Bearer {member['access_token']}"}

    # Empty post fails
    empty = client.post("/v1/heritage/posts", headers=m_headers, data={"body": "   "})
    assert empty.status_code == 400

    # Create text, image, and video posts
    text_res = client.post(
        "/v1/heritage/posts",
        headers=m_headers,
        data={"people_slug": "tay", "title": "Hát Then đầu xuân", "body": "Lễ hội Lồng Tồng tại quê hương."},
    )
    assert text_res.status_code == 201, text_res.text
    text_post = text_res.json()
    assert text_post["status"] == "pending"
    assert text_post["media_type"] == "text"
    assert text_post["telegram_message_id"] is not None

    img_bytes = b"\x89PNG\r\n\x1a\nFAKEPNGDATA123456"
    img_res = client.post(
        "/v1/heritage/posts",
        headers=m_headers,
        data={"people_slug": "ede", "title": "Nhà dài", "body": "Kiến trúc gỗ truyền thống"},
        files={"file": ("nha_dai.png", img_bytes, "image/png")},
    )
    assert img_res.status_code == 201, img_res.text
    img_post = img_res.json()
    assert img_post["media_type"] == "image"
    assert img_post["media_url"].startswith("/v1/heritage/media/")

    vid_bytes = b"0123456789ABCDEFVIDEO"
    vid_res = client.post(
        "/v1/heritage/posts",
        headers=m_headers,
        data={"people_slug": "bahnar", "title": "Cồng chiêng", "body": "Âm vang đại ngàn"},
        files={"file": ("chieng.mp4", vid_bytes, "video/mp4")},
    )
    assert vid_res.status_code == 201, vid_res.text
    vid_post = vid_res.json()
    assert vid_post["media_type"] == "video"

    # Public feed stays empty before approval, mine shows all 3
    public_before = client.get("/v1/heritage/posts")
    assert public_before.status_code == 200
    assert public_before.json() == []

    mine = client.get("/v1/heritage/posts", params={"mine": "true", "status": "all"}, headers=m_headers)
    assert mine.status_code == 200
    assert len(mine.json()) == 3

    # Member cannot review or list pending queue
    assert client.get("/v1/heritage/posts", params={"status": "pending"}, headers=m_headers).status_code == 403
    assert (
        client.post(
            f"/v1/heritage/posts/{img_post['id']}/review",
            headers=m_headers,
            json={"status": "approved"},
        ).status_code
        == 403
    )

    # Reviewer reviews queue
    reviewer = _login(client, "demo@ngonsacviet.example.com", "Demo1234")
    r_headers = {"Authorization": f"Bearer {reviewer['access_token']}"}
    queue = client.get("/v1/heritage/posts", params={"status": "pending"}, headers=r_headers)
    assert queue.status_code == 200
    assert len(queue.json()) == 3

    app_img = client.post(
        f"/v1/heritage/posts/{img_post['id']}/review",
        headers=r_headers,
        json={"status": "approved", "review_note": "Ảnh chuẩn văn hóa"},
    )
    assert app_img.status_code == 200
    assert app_img.json()["status"] == "approved"
    assert img_post["telegram_message_id"] in fake_telegram.approved

    app_vid = client.post(
        f"/v1/heritage/posts/{vid_post['id']}/review",
        headers=r_headers,
        json={"status": "approved"},
    )
    assert app_vid.status_code == 200

    rej_txt = client.post(
        f"/v1/heritage/posts/{text_post['id']}/review",
        headers=r_headers,
        json={"status": "rejected", "review_note": "Thiếu chi tiết"},
    )
    assert rej_txt.status_code == 200
    assert rej_txt.json()["status"] == "rejected"
    assert text_post["telegram_message_id"] in fake_telegram.deleted

    # Public feed now shows only the 2 approved posts
    public_after = client.get("/v1/heritage/posts")
    assert public_after.status_code == 200
    ids = {row["id"] for row in public_after.json()}
    assert ids == {img_post["id"], vid_post["id"]}

    # Media proxy + HTTP Range 206 support for video streaming
    full_img = client.get(img_post["media_url"])
    assert full_img.status_code == 200
    assert full_img.content == img_bytes

    ranged = client.get(vid_post["media_url"], headers={"Range": "bytes=0-7"})
    assert ranged.status_code == 206
    assert ranged.content == vid_bytes[:8]
    assert ranged.headers["content-range"] == f"bytes 0-7/{len(vid_bytes)}"

    # Like toggle + comments
    like1 = client.post(f"/v1/heritage/posts/{img_post['id']}/like", headers=m_headers)
    assert like1.status_code == 200
    assert like1.json() == {"liked": True, "like_count": 1}

    cmt = client.post(
        f"/v1/heritage/posts/{img_post['id']}/comments",
        headers=r_headers,
        json={"body": "Nhà dài đẹp quá!"},
    )
    assert cmt.status_code == 201
    assert cmt.json()["author_name"] == "Demo Reviewer"

    comments = client.get(f"/v1/heritage/posts/{img_post['id']}/comments")
    assert comments.status_code == 200
    assert len(comments.json()) == 1

    unlike = client.post(f"/v1/heritage/posts/{img_post['id']}/like", headers=m_headers)
    assert unlike.status_code == 200
    assert unlike.json() == {"liked": False, "like_count": 0}

    # Admin stats includes heritage_posts_by_status
    stats = client.get("/v1/admin/stats", headers=r_headers)
    assert stats.status_code == 200
    assert stats.json()["heritage_posts_by_status"] == {"pending": 0, "approved": 2, "rejected": 1}

    # Author can delete their own post (and Telegram message is cleaned up)
    del_res = client.delete(f"/v1/heritage/posts/{vid_post['id']}", headers=m_headers)
    assert del_res.status_code == 204
    assert vid_post["telegram_message_id"] in fake_telegram.deleted

    # Multi-ethnic post translation endpoint
    tr_en = client.post(f"/v1/heritage/posts/{img_post['id']}/translate", json={"target_lang": "en"})
    assert tr_en.status_code == 200, tr_en.text
    assert tr_en.json()["target_lang"] == "en"
    assert tr_en.json()["translated_title"] == "Hello"

    tr_rad = client.post(f"/v1/heritage/posts/{img_post['id']}/translate", json={"target_lang": "rad"})
    assert tr_rad.status_code == 200, tr_rad.text
    assert tr_rad.json()["translated_title"]
    assert tr_rad.json()["translated_body"]


def test_translate_falls_back_gracefully_when_ml_returns_422(client):
    from app.integrations.ml_client import MlError, get_ml_client
    from app.main import app

    class MissingLangMl:
        async def translate(self, body: dict) -> dict:
            raise MlError(422, {"code": "model_not_ready", "message": "Chưa có mô hình."})

    app.dependency_overrides[get_ml_client] = lambda: MissingLangMl()
    res = client.post(
        "/v1/translate",
        json={"text": "Tôi yêu bạn quá đi", "source_lang": "vi", "target_lang": "hmn"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["engine"] in ("verified-corpus", "community-pending")
    assert body["warnings"]
