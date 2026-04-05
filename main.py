# ==================== ИМПОРТЫ ====================
from fastapi import FastAPI, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, time
from typing import Optional
from pydantic import BaseModel
from passlib.context import CryptContext
import asyncpg
import jwt
import uuid

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
# ==================== КОНФИГУРАЦИЯ ====================
ADMIN_UUID = "11111111-1111-1111-1111-111111111111"
USER_UUID = "22222222-2222-2222-2222-222222222222"
JWT_SECRET = "mysecretkey"  # должно совпадать с JWT_SECRET в docker-compose.yml

# ==================== МОДЕЛИ (Pydantic) ====================
class DummyLoginRequest(BaseModel):
    role: str  # "admin" или "user"

class TokenResponse(BaseModel):
    token: str

class RoomCreateRequest(BaseModel):
    name: str
    description: Optional[str] = None
    capacity: Optional[int] = None

class ScheduleCreateRequest(BaseModel):
    daysOfWeek: list[int]
    startTime: str   # формат "HH:MM"
    endTime: str
# Дополнительные модели для бронирований
class BookingCreateRequest(BaseModel):
    slotId: str
    createConferenceLink: Optional[bool] = False

class BookingResponse(BaseModel):
    id: str
    slotId: str
    userId: str
    status: str
    conferenceLink: Optional[str] = None
    createdAt: Optional[datetime] = None

class PaginationResponse(BaseModel):
    page: int
    pageSize: int
    total: int
class RegisterRequest(BaseModel):
    email: str
    password: str
    role: str  # admin или user

class LoginRequest(BaseModel):
    email: str
    password: str

# ==================== РАБОТА С БАЗОЙ ДАННЫХ ====================
async def init_db():
    """Создаёт таблицы при первом запуске"""
    conn = await asyncpg.connect("postgresql://postgres:postgres@db/booking")
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id UUID PRIMARY KEY,
            email VARCHAR(255) UNIQUE,
            password_hash VARCHAR(255),
            role VARCHAR(10) NOT NULL,
            created_at TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS rooms (
            id UUID PRIMARY KEY,
            name VARCHAR(255) NOT NULL,
            description TEXT,
            capacity INT,
            created_at TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS schedules (
            id UUID PRIMARY KEY,
            room_id UUID REFERENCES rooms(id) ON DELETE CASCADE,
            days_of_week INT[] NOT NULL,
            start_time TIME NOT NULL,
            end_time TIME NOT NULL,
            created_at TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS slots (
            id UUID PRIMARY KEY,
            room_id UUID REFERENCES rooms(id),
            start_time TIMESTAMP NOT NULL,
            end_time TIMESTAMP NOT NULL,
            UNIQUE(room_id, start_time)
        );
        CREATE TABLE IF NOT EXISTS bookings (
            id UUID PRIMARY KEY,
            slot_id UUID REFERENCES slots(id),
            user_id UUID REFERENCES users(id),
            status VARCHAR(20) DEFAULT 'active',
            conference_link TEXT,
            created_at TIMESTAMP
        );
    """)
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_slots_room_start ON slots(room_id, start_time);")
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_bookings_slot_status ON bookings(slot_id, status);")
    await conn.close()

async def get_db():
    """Возвращает соединение с БД (будет использоваться в эндпоинтах)"""
    conn = await asyncpg.connect("postgresql://postgres:postgres@db/booking")
    try:
        yield conn
    finally:
        await conn.close()

# ==================== ГЕНЕРАЦИЯ СЛОТОВ ====================
async def generate_slots_for_room(room_id: str, db, days_ahead=90):
    """Создаёт слоты для переговорки на ближайшие days_ahead дней на основе расписания"""
    schedule = await db.fetchrow("SELECT days_of_week, start_time, end_time FROM schedules WHERE room_id = $1", uuid.UUID(room_id))
    if not schedule:
        return
    days_of_week = schedule["days_of_week"]
    start_time = schedule["start_time"]
    end_time = schedule["end_time"]

    today = datetime.utcnow().date()
    for i in range(days_ahead):
        current_date = today + timedelta(days=i)
        weekday = current_date.isoweekday()  # 1=пн, 7=вс
        if weekday not in days_of_week:
            continue
        start_datetime = datetime.combine(current_date, start_time)
        end_datetime = datetime.combine(current_date, end_time)
        current = start_datetime
        while current + timedelta(minutes=30) <= end_datetime:
            slot_start = current
            slot_end = current + timedelta(minutes=30)
            slot_id = uuid.uuid4()
            await db.execute(
                """
                INSERT INTO slots (id, room_id, start_time, end_time)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (room_id, start_time) DO NOTHING
                """,
                slot_id, uuid.UUID(room_id), slot_start, slot_end
            )
            current += timedelta(minutes=30)

# ==================== АВТОРИЗАЦИЯ (JWT) ====================
def create_jwt(user_id: str, role: str) -> str:
    payload = {
        "user_id": user_id,
        "role": role,
        "exp": datetime.utcnow() + timedelta(hours=24)
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")

security = HTTPBearer()

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    token = credentials.credentials
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return {"user_id": payload["user_id"], "role": payload["role"]}
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

# ==================== LIFESPAN (СТАРТ/СТОП ПРИЛОЖЕНИЯ) ====================
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Выполняется при запуске сервера
    await init_db()
    yield
    # Здесь можно закрыть соединения, но для простоты опустим

# ==================== СОЗДАНИЕ ПРИЛОЖЕНИЯ FASTAPI ====================
app = FastAPI(lifespan=lifespan)

# ==================== ЭНДПОИНТЫ ====================
@app.get("/_info")
async def info():
    """Проверка работоспособности"""
    return {"status": "ok"}

@app.post("/dummyLogin", response_model=TokenResponse)
async def dummy_login(req: DummyLoginRequest):
    if req.role not in ["admin", "user"]:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "INVALID_REQUEST", "message": "role must be admin or user"}}
        )
    user_id = ADMIN_UUID if req.role == "admin" else USER_UUID
    token = create_jwt(user_id, req.role)
    return TokenResponse(token=token)

@app.post("/rooms/create", status_code=201)
async def create_room(
    room_data: RoomCreateRequest,
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Только admin может создавать переговорки"""
    if user["role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Admin only"}}
        )
    room_id = uuid.uuid4()
    await db.execute(
        "INSERT INTO rooms (id, name, description, capacity, created_at) VALUES ($1, $2, $3, $4, $5)",
        room_id, room_data.name, room_data.description, room_data.capacity, datetime.utcnow()
    )
    return {
        "room": {
            "id": str(room_id),
            "name": room_data.name,
            "description": room_data.description,
            "capacity": room_data.capacity,
            "created_at": datetime.utcnow().isoformat()
        }
    }

@app.get("/rooms/list")
async def list_rooms(user = Depends(get_current_user), db = Depends(get_db)):
    """Список всех переговорок (admin и user)"""
    rows = await db.fetch("SELECT id, name, description, capacity, created_at FROM rooms ORDER BY created_at")
    rooms = []
    for row in rows:
        rooms.append({
            "id": str(row["id"]),
            "name": row["name"],
            "description": row["description"],
            "capacity": row["capacity"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None
        })
    return {"rooms": rooms}

@app.post("/rooms/{room_id}/schedule/create", status_code=201)
async def create_schedule(
    room_id: str,
    schedule_data: ScheduleCreateRequest,
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Только admin, один раз на переговорку. После создания генерирует слоты."""
    if user["role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Admin only"}}
        )
    # Проверяем существование комнаты
    room = await db.fetchrow("SELECT id FROM rooms WHERE id = $1", uuid.UUID(room_id))
    if not room:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "ROOM_NOT_FOUND", "message": "Room not found"}}
        )
    # Проверяем, нет ли уже расписания
    existing = await db.fetchval("SELECT id FROM schedules WHERE room_id = $1", uuid.UUID(room_id))
    if existing:
        raise HTTPException(
            status_code=409,
            detail={"error": {"code": "SCHEDULE_EXISTS", "message": "Schedule already exists for this room"}}
        )
    # Валидация daysOfWeek (1..7)
    for d in schedule_data.daysOfWeek:
        if d < 1 or d > 7:
            raise HTTPException(
                status_code=400,
                detail={"error": {"code": "INVALID_REQUEST", "message": "daysOfWeek must be between 1 and 7"}}
            )
    # Вставляем расписание
    schedule_id = uuid.uuid4()
    start_time_obj = datetime.strptime(schedule_data.startTime, "%H:%M").time()
    end_time_obj = datetime.strptime(schedule_data.endTime, "%H:%M").time()
    await db.execute(
        "INSERT INTO schedules (id, room_id, days_of_week, start_time, end_time, created_at) VALUES ($1, $2, $3, $4, $5, $6)",
        schedule_id, uuid.UUID(room_id), schedule_data.daysOfWeek, start_time_obj, end_time_obj, datetime.utcnow()
    )

    # Генерируем слоты на 90 дней вперёд
    await generate_slots_for_room(room_id, db, days_ahead=90)
    return {
        "schedule": {
            "id": str(schedule_id),
            "roomId": room_id,
            "daysOfWeek": schedule_data.daysOfWeek,
            "startTime": schedule_data.startTime,
            "endTime": schedule_data.endTime
        }
    }
# ==================== ВНЕШНИЙ СЕРВИС КОНФЕРЕНЦИЙ (МОК) ====================
async def create_conference_link() -> str:
    import random
    if random.random() < 0.2:
        raise Exception("Conference service unavailable")
    return f"https://meet.example.com/{uuid.uuid4().hex[:8]}"

@app.get("/rooms/{room_id}/slots/list")
async def list_free_slots(
    room_id: str,
    date: str,  # обязательный параметр query
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Возвращает свободные слоты на указанную дату (UTC)."""
    # Проверяем существование комнаты
    room = await db.fetchrow("SELECT id FROM rooms WHERE id = $1", uuid.UUID(room_id))
    if not room:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "ROOM_NOT_FOUND", "message": "Room not found"}}
        )
    # Парсим дату
    try:
        target_date = datetime.fromisoformat(date).date()
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "INVALID_REQUEST", "message": "Invalid date format, use YYYY-MM-DD"}}
        )
    start_of_day = datetime.combine(target_date, datetime.min.time())
    end_of_day = start_of_day + timedelta(days=1)

    # Выбираем слоты, у которых нет активной брони
    rows = await db.fetch(
        """
        SELECT s.id, s.room_id, s.start_time, s.end_time
        FROM slots s
        LEFT JOIN bookings b ON s.id = b.slot_id AND b.status = 'active'
        WHERE s.room_id = $1 AND s.start_time >= $2 AND s.start_time < $3
          AND b.id IS NULL
        ORDER BY s.start_time
        """,
        uuid.UUID(room_id), start_of_day, end_of_day
    )
    slots = []
    for row in rows:
        slots.append({
            "id": str(row["id"]),
            "roomId": str(row["room_id"]),
            "start": row["start_time"].isoformat(),
            "end": row["end_time"].isoformat()
        })
    return {"slots": slots}

@app.post("/bookings/create", status_code=201)
async def create_booking(
    booking_data: BookingCreateRequest,
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Только user. Создаёт бронь на слот, опционально добавляет ссылку на конференцию."""
    if user["role"] != "user":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Only users can create bookings"}}
        )
    # Проверяем существование слота
    slot = await db.fetchrow("SELECT id, start_time, end_time, room_id FROM slots WHERE id = $1", uuid.UUID(booking_data.slotId))
    if not slot:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "SLOT_NOT_FOUND", "message": "Slot not found"}}
        )
    # Проверяем, что слот не в прошлом
    if slot["start_time"] < datetime.utcnow():
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "INVALID_REQUEST", "message": "Cannot book a slot in the past"}}
        )
    # Проверяем, нет ли уже активной брони на этот слот
    existing_booking = await db.fetchval(
        "SELECT id FROM bookings WHERE slot_id = $1 AND status = 'active'",
        slot["id"]
    )
    if existing_booking:
        raise HTTPException(
            status_code=409,
            detail={"error": {"code": "SLOT_ALREADY_BOOKED", "message": "Slot is already booked"}}
        )
    # Создаём бронь
    booking_id = uuid.uuid4()
    conference_link = None
    if booking_data.createConferenceLink:
        try:
            conference_link = await create_conference_link()
        except Exception as e:
            # По заданию: нужно продумать поведение при сбоях.
            # Я выбираю: бронь создаётся, но без ссылки, а ошибка логируется.
            # В README опишу это решение.
            print(f"Failed to create conference link: {e}")
            # Можно также поднять 500, но по условию "необходимо продумать" – оставляем без ссылки.
    await db.execute(
        "INSERT INTO bookings (id, slot_id, user_id, status, conference_link, created_at) VALUES ($1, $2, $3, $4, $5, $6)",
        booking_id, slot["id"], uuid.UUID(user["user_id"]), "active", conference_link, datetime.utcnow()
    )
    return {
        "booking": {
            "id": str(booking_id),
            "slotId": str(slot["id"]),
            "userId": user["user_id"],
            "status": "active",
            "conferenceLink": conference_link,
            "createdAt": datetime.utcnow().isoformat()
        }
    }

@app.post("/bookings/{booking_id}/cancel")
async def cancel_booking(
    booking_id: str,
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Отмена брони (только владелец). Идемпотентна. Возвращает полный объект брони."""
    if user["role"] != "user":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Only users can cancel bookings"}}
        )
    
    # Получаем текущую бронь со всеми полями
    booking = await db.fetchrow(
        """
        SELECT id, slot_id, user_id, status, conference_link, created_at
        FROM bookings
        WHERE id = $1
        """,
        uuid.UUID(booking_id)
    )
    if not booking:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "BOOKING_NOT_FOUND", "message": "Booking not found"}}
        )
    
    # Проверяем владельца
    if str(booking["user_id"]) != user["user_id"]:
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Cannot cancel another user's booking"}}
        )
    
    # Если уже отменена, возвращаем её же (идемпотентность)
    if booking["status"] == "cancelled":
        return {
            "booking": {
                "id": str(booking["id"]),
                "slotId": str(booking["slot_id"]),
                "userId": str(booking["user_id"]),
                "status": booking["status"],
                "conferenceLink": booking["conference_link"],
                "createdAt": booking["created_at"].isoformat() if booking["created_at"] else None
            }
        }
    
    # Иначе обновляем статус
    await db.execute(
        "UPDATE bookings SET status = 'cancelled' WHERE id = $1",
        booking["id"]
    )
    
    # Получаем обновлённую бронь (теперь статус cancelled)
    updated_booking = await db.fetchrow(
        """
        SELECT id, slot_id, user_id, status, conference_link, created_at
        FROM bookings
        WHERE id = $1
        """,
        booking["id"]
    )
    
    return {
        "booking": {
            "id": str(updated_booking["id"]),
            "slotId": str(updated_booking["slot_id"]),
            "userId": str(updated_booking["user_id"]),
            "status": updated_booking["status"],
            "conferenceLink": updated_booking["conference_link"],
            "createdAt": updated_booking["created_at"].isoformat() if updated_booking["created_at"] else None
        }
    }

@app.get("/bookings/list")
async def list_all_bookings(
    page: int = 1,
    pageSize: int = 20,
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Список всех броней с пагинацией (только admin)."""
    if user["role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Admin only"}}
        )
    if page < 1:
        page = 1
    if pageSize < 1:
        pageSize = 20
    if pageSize > 100:
        pageSize = 100
    offset = (page - 1) * pageSize
    # Получаем общее количество
    total = await db.fetchval("SELECT COUNT(*) FROM bookings")
    # Получаем брони с JOIN на слоты, чтобы получить slotId и время (хотя бы для порядка)
    rows = await db.fetch(
        """
        SELECT b.id, b.slot_id, b.user_id, b.status, b.conference_link, b.created_at,
               s.start_time, s.end_time
        FROM bookings b
        LEFT JOIN slots s ON b.slot_id = s.id
        ORDER BY b.created_at DESC
        LIMIT $1 OFFSET $2
        """,
        pageSize, offset
    )
    bookings = []
    for row in rows:
        bookings.append({
            "id": str(row["id"]),
            "slotId": str(row["slot_id"]) if row["slot_id"] else None,
            "userId": str(row["user_id"]),
            "status": row["status"],
            "conferenceLink": row["conference_link"],
            "createdAt": row["created_at"].isoformat() if row["created_at"] else None
        })
    return {
        "bookings": bookings,
        "pagination": {
            "page": page,
            "pageSize": pageSize,
            "total": total
        }
    }

@app.get("/bookings/my")
async def my_bookings(
    user = Depends(get_current_user),
    db = Depends(get_db)
):
    """Список броней текущего пользователя на будущие слоты."""
    if user["role"] != "user":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "FORBIDDEN", "message": "Only users can view their bookings"}}
        )
    now = datetime.utcnow()
    rows = await db.fetch(
        """
        SELECT b.id, b.slot_id, b.status, b.conference_link, b.created_at,
               s.start_time, s.end_time
        FROM bookings b
        JOIN slots s ON b.slot_id = s.id
        WHERE b.user_id = $1 AND b.status = 'active' AND s.start_time >= $2
        ORDER BY s.start_time
        """,
        uuid.UUID(user["user_id"]), now
    )
    bookings = []
    for row in rows:
        bookings.append({
            "id": str(row["id"]),
            "slotId": str(row["slot_id"]),
            "userId": user["user_id"],
            "status": row["status"],
            "conferenceLink": row["conference_link"],
            "createdAt": row["created_at"].isoformat() if row["created_at"] else None
        })
    return {"bookings": bookings}

@app.post("/register", status_code=201)
async def register(req: RegisterRequest, db = Depends(get_db)):
    if req.role not in ["admin", "user"]:
        raise HTTPException(400, detail={"error": {"code": "INVALID_REQUEST", "message": "Invalid role"}})
    # Проверяем, не занят ли email
    existing = await db.fetchval("SELECT id FROM users WHERE email = $1", req.email)
    if existing:
        raise HTTPException(400, detail={"error": {"code": "INVALID_REQUEST", "message": "Email already registered"}})
    user_id = uuid.uuid4()
    hashed_password = pwd_context.hash(req.password)
    await db.execute(
        "INSERT INTO users (id, email, password_hash, role, created_at) VALUES ($1, $2, $3, $4, $5)",
        user_id, req.email, hashed_password, req.role, datetime.utcnow()
    )
    return {"user": {"id": str(user_id), "email": req.email, "role": req.role, "createdAt": datetime.utcnow().isoformat()}}

@app.post("/login", response_model=TokenResponse)
async def login(req: LoginRequest, db = Depends(get_db)):
    user = await db.fetchrow("SELECT id, email, password_hash, role FROM users WHERE email = $1", req.email)
    if not user:
        raise HTTPException(401, detail={"error": {"code": "UNAUTHORIZED", "message": "Invalid credentials"}})
    if not pwd_context.verify(req.password, user["password_hash"]):
        raise HTTPException(401, detail={"error": {"code": "UNAUTHORIZED", "message": "Invalid credentials"}})
    token = create_jwt(str(user["id"]), user["role"])
    return TokenResponse(token=token)