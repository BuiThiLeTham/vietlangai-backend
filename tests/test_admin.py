def _login(client, email: str, password: str) -> dict:
    return client.post("/v1/auth/login", json={"email": email, "password": password}).json()


def test_admin_stats_and_user_roles(client):
    member = client.post(
        "/v1/auth/register",
        json={
            "email": "member-admin-test@ngonsacviet.example.com",
            "password": "Member1234",
            "display_name": "Member Test",
        },
    ).json()
    member_headers = {"Authorization": f"Bearer {member['access_token']}"}
    denied = client.get("/v1/admin/stats", headers=member_headers)
    assert denied.status_code == 403

    reviewer = _login(client, "demo@ngonsacviet.example.com", "Demo1234")
    rev_headers = {"Authorization": f"Bearer {reviewer['access_token']}"}
    stats = client.get("/v1/admin/stats", headers=rev_headers)
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert "contributions_by_status" in body
    assert "users_by_role" in body

    users_forbidden = client.get("/v1/admin/users", headers=rev_headers)
    assert users_forbidden.status_code == 403

    admin = _login(client, "admin@ngonsacviet.example.com", "Admin1234")
    admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
    users = client.get("/v1/admin/users", headers=admin_headers)
    assert users.status_code == 200, users.text
    emails = {row["email"] for row in users.json()}
    assert "admin@ngonsacviet.example.com" in emails
    assert "demo@ngonsacviet.example.com" in emails

    target = next(row for row in users.json() if row["email"] == "member-admin-test@ngonsacviet.example.com")
    promoted = client.patch(
        f"/v1/admin/users/{target['id']}/role",
        headers=admin_headers,
        json={"role": "reviewer"},
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["role"] == "reviewer"

    me = client.get("/v1/auth/me", headers=admin_headers).json()
    demote_self = client.patch(
        f"/v1/admin/users/{me['id']}/role",
        headers=admin_headers,
        json={"role": "member"},
    )
    assert demote_self.status_code == 400


def test_admin_lessons_and_demo_seed(client):
    reviewer = _login(client, "demo@ngonsacviet.example.com", "Demo1234")
    headers = {"Authorization": f"Bearer {reviewer['access_token']}"}

    stats = client.get("/v1/admin/stats", headers=headers)
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert body["lessons"] >= 1
    assert body["contributions_by_status"]["pending"] >= 1
    assert body["users"] >= 4

    lessons = client.get("/v1/admin/lessons", headers=headers)
    assert lessons.status_code == 200, lessons.text
    rows = lessons.json()
    assert rows
    lesson_id = rows[0]["id"]

    detail = client.get(f"/v1/admin/lessons/{lesson_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert "phrases" in detail.json()

    patched = client.patch(
        f"/v1/admin/lessons/{lesson_id}",
        headers=headers,
        json={"title_vi": "Làm quen (đã cập nhật)", "level": "intermediate"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title_vi"] == "Làm quen (đã cập nhật)"
    assert patched.json()["level"] == "intermediate"

    created = client.post(
        f"/v1/admin/lessons/{lesson_id}/phrases",
        headers=headers,
        json={
            "native_text": "bản ghi bài học · số ba",
            "vi_text": "Ba",
            "en_text": "Three",
            "verified": False,
        },
    )
    assert created.status_code == 201, created.text
    phrase_id = created.json()["id"]
    assert created.json()["vi_text"] == "Ba"

    verified = client.patch(
        f"/v1/admin/phrases/{phrase_id}",
        headers=headers,
        json={"verified": True},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["verified"] is True

    deleted = client.delete(f"/v1/admin/phrases/{phrase_id}", headers=headers)
    assert deleted.status_code == 204

    pending = client.get("/v1/contributions", params={"status": "pending"}, headers=headers)
    assert pending.status_code == 200, pending.text
    natives = {row["source_text"] for row in pending.json()}
    assert any(text.startswith("bản ghi cộng đồng") for text in natives)
    assert not any(text.startswith("DEMO_") for text in natives)
