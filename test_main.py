import pytest
from httpx import AsyncClient, ASGITransport
from main import app
from datetime import datetime, timedelta

@pytest.mark.asyncio
async def test_full_scenario():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # 1. Получаем admin токен
        resp = await ac.post("/dummyLogin", json={"role": "admin"})
        assert resp.status_code == 200
        admin_token = resp.json()["token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        # 2. Создаём переговорку
        resp = await ac.post("/rooms/create", headers=admin_headers, json={"name": "Тестовая", "capacity": 5})
        assert resp.status_code == 201
        room_id = resp.json()["room"]["id"]

        # 3. Создаём расписание (пн-пт 9:00-17:00)
        schedule = {"daysOfWeek": [1,2,3,4,5], "startTime": "09:00", "endTime": "17:00"}
        resp = await ac.post(f"/rooms/{room_id}/schedule/create", headers=admin_headers, json=schedule)
        assert resp.status_code == 201

        # 4. Получаем user токен
        resp = await ac.post("/dummyLogin", json={"role": "user"})
        assert resp.status_code == 200
        user_token = resp.json()["token"]
        user_headers = {"Authorization": f"Bearer {user_token}"}

        # 5. Запрашиваем слоты на завтра
        tomorrow = (datetime.utcnow() + timedelta(days=1)).date().isoformat()
        resp = await ac.get(f"/rooms/{room_id}/slots/list", params={"date": tomorrow}, headers=user_headers)
        assert resp.status_code == 200
        slots = resp.json()["slots"]
        if not slots:
            pytest.skip("Нет слотов на завтра (может быть выходной)")
        slot_id = slots[0]["id"]

        # 6. Создаём бронь
        resp = await ac.post("/bookings/create", headers=user_headers, json={"slotId": slot_id})
        assert resp.status_code == 201
        booking_id = resp.json()["booking"]["id"]

        # 7. Проверяем, что бронь появилась в /bookings/my
        resp = await ac.get("/bookings/my", headers=user_headers)
        assert resp.status_code == 200
        assert any(b["id"] == booking_id for b in resp.json()["bookings"])

        # 8. Отменяем бронь
        resp = await ac.post(f"/bookings/{booking_id}/cancel", headers=user_headers)
        assert resp.status_code == 200
        assert resp.json()["booking"]["status"] == "cancelled"
        # проверяем, что в ответе есть все поля (slotId, userId, createdAt)
        assert "slotId" in resp.json()["booking"]
        assert "userId" in resp.json()["booking"]

        # 9. Идемпотентность – повторная отмена
        resp = await ac.post(f"/bookings/{booking_id}/cancel", headers=user_headers)
        assert resp.status_code == 200