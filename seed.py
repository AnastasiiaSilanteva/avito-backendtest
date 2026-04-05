import asyncio
import asyncpg
import uuid
from datetime import datetime, timedelta, time

async def seed():
    conn = await asyncpg.connect("postgresql://postgres:postgres@db:5432/booking")
    
    # Фиксированные UUID
    admin_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    user_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
    
    # Добавляем пользователей
    await conn.execute("""
        INSERT INTO users (id, email, password_hash, role, created_at)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (id) DO NOTHING
    """, admin_id, "admin@example.com", "", "admin", datetime.utcnow())
    
    await conn.execute("""
        INSERT INTO users (id, email, password_hash, role, created_at)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (id) DO NOTHING
    """, user_id, "user@example.com", "", "user", datetime.utcnow())
    
    # Создаём тестовую переговорку
    room_id = uuid.uuid4()
    await conn.execute("""
        INSERT INTO rooms (id, name, description, capacity, created_at)
        VALUES ($1, $2, $3, $4, $5)
    """, room_id, "Конференц-зал А", "Вместительный зал", 20, datetime.utcnow())
    
    # Создаём расписание (будни 9:00-18:00) – преобразуем строки в time
    start_time_obj = datetime.strptime("09:00", "%H:%M").time()
    end_time_obj = datetime.strptime("18:00", "%H:%M").time()
    
    schedule_id = uuid.uuid4()
    await conn.execute("""
        INSERT INTO schedules (id, room_id, days_of_week, start_time, end_time, created_at)
        VALUES ($1, $2, $3, $4, $5, $6)
    """, schedule_id, room_id, [1,2,3,4,5], start_time_obj, end_time_obj, datetime.utcnow())
    
    # Генерируем слоты на 7 дней вперёд
    today = datetime.utcnow().date()
    for i in range(7):
        current_date = today + timedelta(days=i)
        if current_date.isoweekday() not in [1,2,3,4,5]:
            continue
        start_dt = datetime.combine(current_date, start_time_obj)
        end_dt = datetime.combine(current_date, end_time_obj)
        current = start_dt
        while current + timedelta(minutes=30) <= end_dt:
            slot_start = current
            slot_end = current + timedelta(minutes=30)
            slot_id = uuid.uuid4()
            await conn.execute("""
                INSERT INTO slots (id, room_id, start_time, end_time)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (room_id, start_time) DO NOTHING
            """, slot_id, room_id, slot_start, slot_end)
            current += timedelta(minutes=30)
    
    await conn.close()
    print("✅ Seed completed: users, room, schedule, and slots added.")

if __name__ == "__main__":
    asyncio.run(seed())