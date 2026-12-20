"""
Control-test: сервис для проведения тестирования студентов по Wi-Fi.

Логика:
- Студент открывает "/", вводит имя, подключается по WebSocket "/ws/student".
- Преподаватель открывает "/teacher", задаёт ожидаемое число студентов,
  видит счётчик подключённых в реальном времени, загружает тест в формате
  GIFT, может начать тест (кнопка активна, когда подключено >= ожидаемого,
  либо принудительно).
- После старта всем студентам рассылается первый вопрос теста.
- Студенты отвечают по одному вопросу за раз, ответы сохраняются на сервере.
- Преподаватель может выгрузить результаты после завершения теста.

Важно: сервис держит состояние в памяти одного процесса. Запускать строго
ОДНИМ процессом uvicorn, без gunicorn с несколькими воркерами.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
from starlette.responses import StreamingResponse
import logging
from decimal import Decimal, InvalidOperation
import re
import uuid
import time
from datetime import datetime, timezone
from urllib.parse import quote
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from dataclasses import dataclass, field

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from app.report import build_report, upload_name
from app import wifi_access, ai_warning
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    wifi_access.reset_session()
    wifi_task = asyncio.create_task(enforce_wifi_access())
    yield
    wifi_task.cancel()
    with suppress(asyncio.CancelledError):
        await wifi_task
    for task in (state.timer_task, state.report_task):
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="Control Test", lifespan=lifespan)

app.add_middleware(wifi_access.WifiAccessMiddleware, test_start=lambda: wifi_penalty_start())
app.add_middleware(ai_warning.AIWarningMiddleware)

APP_DIR = Path(__file__).resolve().parent
if (APP_DIR / "static").is_dir():
    app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


# ---------------------------------------------------------------------------
# GIFT-парсер (упрощённая версия: multiple choice, true/false, short answer)
# ---------------------------------------------------------------------------

@dataclass
class Answer:
    text: str
    correct: bool


@dataclass
class Question:
    id: str
    title: str
    text: str
    qtype: str  # "multiple_choice" | "true_false" | "short_answer"
    answers: list[Answer] = field(default_factory=list)
    numeric_answers: list[tuple[str, str]] = field(default_factory=list)

    def matching_choices(self):
        return sorted({a.text.split(' -> ', 1)[1] for a in self.answers})

    def to_public_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "text": self.text,
            "type": "short_answer" if self.qtype == "numerical" else self.qtype,
            "multiple": self.qtype == "multiple_choice" and sum(a.correct for a in self.answers) > 1,
            "answers": ([a.text.split(' -> ', 1)[0] for a in self.answers] if self.qtype == 'matching'
                        else [a.text for a in self.answers] if self.qtype == 'multiple_choice' or self.qtype == 'true_false' else []),
            "matching_choices": self.matching_choices() if self.qtype == 'matching' else [],
        }

    def check(self, given) -> bool:
        if self.qtype == 'numerical':
            try:
                number = Decimal(str(given).strip().replace(',', '.'))
                return number.is_finite() and any(abs(number - Decimal(n)) <= Decimal(t)
                                                  for n, t in self.numeric_answers)
            except (InvalidOperation, ValueError):
                return False
        if self.qtype == 'matching':
            choices = self.matching_choices()
            expected = [choices.index(a.text.split(' -> ', 1)[1]) for a in self.answers]
            return given == expected
        if self.qtype == "short_answer":
            given_norm = str(given).strip().lower()
            correct_texts = {a.text.strip().lower() for a in self.answers if a.correct}
            return given_norm in correct_texts
        if self.qtype == "true_false":
            correct = next((a.text for a in self.answers if a.correct), "TRUE")
            return str(given).strip().upper() == correct.upper()
        correct_indices = {i for i, a in enumerate(self.answers) if a.correct}
        if isinstance(given, list):
            given_indices = {int(x) for x in given}
        else:
            given_indices = {int(given)}
        return given_indices == correct_indices


_TITLE_RE = re.compile(r"^::(.*?)::\s*(.*)$", re.DOTALL)
_COMMENT_RE = re.compile(r"^\s*//.*$", re.MULTILINE)


def _strip_comments(text: str) -> str:
    return _COMMENT_RE.sub("", text)


def _split_blocks(text: str) -> list[str]:
    text = _strip_comments(text)
    raw_blocks = re.split(r"\n\s*\n+", text.strip())
    return [b.strip() for b in raw_blocks if b.strip()]


def gift_unescape(text):
    return re.sub(r'\\([~=#{}:])', r'\1', text)


def _parse_block(block: str) -> Question | None:
    title = ""
    body = block

    m = _TITLE_RE.match(block)
    if m:
        title = m.group(1).strip()
        body = m.group(2).strip()

    brace_match = re.search(r"\{(.*)\}", body, re.DOTALL)
    if not brace_match:
        return None

    question_text = body[: brace_match.start()].strip()
    answer_block = brace_match.group(1).strip()

    qid = str(uuid.uuid4())
    if not title:
        title = question_text[:60]

    if answer_block.upper() in ("T", "TRUE"):
        return Question(id=qid, title=title, text=question_text, qtype="true_false",
                         answers=[Answer("TRUE", True), Answer("FALSE", False)])
    if answer_block.upper() in ("F", "FALSE"):
        return Question(id=qid, title=title, text=question_text, qtype="true_false",
                         answers=[Answer("TRUE", False), Answer("FALSE", True)])

    if answer_block.startswith('#'):
        numeric = []
        for part in answer_block[1:].split('='):
            part = part.strip()
            if not part:
                continue
            part = re.split(r'(?<!\\)#', part, maxsplit=1)[0].strip()
            weight = re.match(r'^%([+-]?\d+(?:\.\d+)?)%', part)
            if weight:
                if Decimal(weight[1]) <= 0:
                    continue
                part = part[weight.end():]
            number, _, tolerance = part.partition(':')
            try:
                n, t = Decimal(number.strip()), Decimal(tolerance.strip() or '0')
                if not n.is_finite() or not t.is_finite() or t < 0:
                    raise ValueError()
                numeric.append((str(n), str(t)))
            except (InvalidOperation, ValueError):
                raise ValueError(f'{title}: неподдерживаемый числовой ответ')
        if not numeric:
            raise ValueError(f'{title}: нет числового ответа')
        return Question(id=qid, title=title, text=gift_unescape(question_text),
                        qtype='numerical', numeric_answers=numeric)

    # Escaped delimiters belong to answer text, e.g. \~/.ssh/known_hosts.
    parts = re.split(r'(?<!\\)(?=[=~])', answer_block)
    answers = []
    markers = []
    for part in parts:
        part = part.strip()
        if not part or part[0] not in '=~':
            continue
        marker, clean = part[0], part[1:]
        weight = re.match(r'^%([+-]?\d+(?:\.\d+)?)%', clean)
        correct = marker == '='
        if weight:
            correct = Decimal(weight[1]) > 0
            clean = clean[weight.end():]
        clean = re.split(r'(?<!\\)#', clean, maxsplit=1)[0].strip()
        answers.append(Answer(gift_unescape(clean), correct))
        markers.append(marker)

    if not answers or not any(a.correct for a in answers):
        raise ValueError(f'{title}: не найдены правильные ответы')

    all_equal = all(marker == '=' for marker in markers)
    if all_equal and all(' -> ' in a.text for a in answers):
        qtype = 'matching'
    elif all_equal:
        # Several =answers without ~alternatives mean accepted short-answer synonyms.
        qtype = 'short_answer'
    else:
        qtype = 'multiple_choice'
    return Question(id=qid, title=title, text=gift_unescape(question_text), qtype=qtype, answers=answers)


def parse_gift(text: str) -> list[Question]:
    questions = []
    for block in _split_blocks(text):
        q = _parse_block(block)
        if q is not None:
            questions.append(q)
    return questions


# ---------------------------------------------------------------------------
# Состояние приложения
# ---------------------------------------------------------------------------

class AppState:
    def __init__(self) -> None:
        self.progress: dict[str, dict] = {}
        self.language = "ru"
        self.language_changed = asyncio.Event()
        self.expected: int = 0
        self.test_started: bool = False
        self.test_finished: bool = False
        self.questions: list[Question] = []
        self.current_index: int = -1
        self.test_filename: str = ""
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.report_task: asyncio.Task[tuple[bytes, str] | None] | None = None
        self.report_status: str | None = None
        self.participant_ids: set[str] = set()
        self.question_seconds: int = 60
        self.deadline: float | None = None
        self.timer_task: asyncio.Task | None = None
        self.timer_generation: int = 0
        # student_id -> {"name": str, "ws": WebSocket}
        self.students: dict[str, dict] = {}
        # student_id -> {question_id: answer}
        self.answers: dict[str, dict] = {}
        self.teacher_sockets: set[WebSocket] = set()
        self.lock = asyncio.Lock()

    def connected_count(self) -> int:
        return sum(s.get("ws") is not None for s in self.students.values())


state = AppState()


def wifi_penalty_start():
    return state.started_at.timestamp() if state.test_started and state.started_at else None


def can_reset_penalties(request):
    # Teacher controls are local to the laptop, including its own hotspot address.
    host = request.client.host if request.client else ''
    try:
        return ipaddress.ip_address(host).is_loopback or host == '10.10.10.1'
    except ValueError:
        return False


def reset_participants():
    # Keep students waiting in the current lobby; remove disconnected old sessions.
    state.students = {sid: info for sid, info in state.students.items() if info.get('ws') is not None}
    state.answers = {}
    state.progress = {}
    state.participant_ids = set()
    state.report_task = None
    state.report_status = None
    wifi_access.reset_session()
    for info in state.students.values():
        wifi_access.remember(info.get('ip', ''), info.get('name', ''))


async def notify_teachers() -> None:
    payload = {
        "type": "status",
        "language": state.language,
        "connected": state.connected_count(),
        "expected": state.expected,
        "test_started": state.test_started,
        "test_finished": state.test_finished,
        "report_status": state.report_status,
        "questions_loaded": len(state.questions),
        "test_filename": state.test_filename,
        "current_index": state.current_index,
        "finished_students": sum(p["index"] >= len(state.questions) for p in state.progress.values()),
        **timer_payload(),
        "students": [s["name"] for s in state.students.values() if s.get("ws") is not None],
    }
    dead = []
    for ws in tuple(state.teacher_sockets):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        state.teacher_sockets.discard(ws)


async def send_student_question(sid):
    progress = state.progress.get(sid)
    ws = state.students.get(sid, {}).get('ws')
    if progress is None or ws is None:
        return
    try:
        index = progress['index']
        if index >= len(state.questions):
            await ws.send_json({'type': 'finished'})
        else:
            await ws.send_json({'type': 'question', 'index': index,
                               'total': len(state.questions),
                               'question': state.questions[index].to_public_dict(),
                               'question_seconds': state.question_seconds,
                               'remaining_seconds': max(0, progress['deadline'] - time.monotonic())})
    except Exception:
        state.students[sid]['ws'] = None


def timer_payload() -> dict:
    return {'question_seconds': state.question_seconds, 'remaining_seconds': None}


def cancel_question_timer() -> None:
    state.timer_generation += 1
    task = state.timer_task
    state.timer_task = None
    state.deadline = None
    if task is not None and task is not asyncio.current_task():
        task.cancel()


def schedule_question_timer() -> None:
    cancel_question_timer()
    deadlines = [p['deadline'] for p in state.progress.values() if p['index'] < len(state.questions)]
    if deadlines:
        state.deadline = min(deadlines)
        state.timer_task = asyncio.create_task(expire_question(state, state.timer_generation, state.deadline))


async def expire_question(owner: AppState, generation: int, deadline: float) -> None:
    await asyncio.sleep(max(0, deadline - time.monotonic()))
    async with owner.lock:
        if owner is not state or generation != owner.timer_generation or not owner.test_started:
            return
        now = time.monotonic()
        for sid, progress in tuple(state.progress.items()):
            changed = False
            while progress['index'] < len(state.questions) and progress['deadline'] <= now:
                progress['index'] += 1
                progress['deadline'] += state.question_seconds
                changed = True
            if changed:
                await send_student_question(sid)
        finish_or_schedule()
        await notify_teachers()


def finish_or_schedule():
    if state.progress and all(p['index'] >= len(state.questions) for p in state.progress.values()):
        cancel_question_timer()
        state.test_started = False
        state.test_finished = True
        state.finished_at = datetime.now(timezone.utc)
        state.report_status = "preparing"
        state.report_task = asyncio.create_task(prepare_report(state, report_snapshot()))
    else:
        schedule_question_timer()


async def advance_student_locked(sid):
    progress = state.progress[sid]
    progress['index'] += 1
    progress['deadline'] = time.monotonic() + state.question_seconds
    await send_student_question(sid)
    finish_or_schedule()
    await notify_teachers()


# ---------------------------------------------------------------------------
# HTTP-маршруты
# ---------------------------------------------------------------------------

@app.get('/ai-blocked', response_class=HTMLResponse)
async def ai_blocked_page():
    return ai_warning.response()


STUDENT_STRINGS = json.loads((APP_DIR / "student_languages.json").read_text(encoding="utf-8"))


@app.get("/api/student-language")
async def language_events():
    # Also serve students who have not yet submitted their names.
    async def events():
        last = None
        while True:
            changed = state.language_changed
            if last != state.language:
                last = state.language
                yield f"data: {last}\n\n"
            try:
                await asyncio.wait_for(changed.wait(), 25)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/api/student-language/{language}")
async def change_language(request: Request, language: str):
    if not can_reset_penalties(request) or request.headers.get("X-Control-Test") != "teacher":
        return Response(status_code=403)
    if language not in ("ru", "en", "zh-CN"):
        return Response(status_code=400)
    if language != state.language:
        state.language = language
        state.language_changed.set()
        state.language_changed = asyncio.Event()
        await notify_teachers()
    return {"language": language}


@app.get("/", response_class=HTMLResponse)
async def join_page(request: Request):
    return templates.TemplateResponse(request, "student.html", {"strings": STUDENT_STRINGS, "lang": state.language}, headers={"Cache-Control": "no-store"})


@app.get("/teacher", response_class=HTMLResponse)
async def teacher_page(request: Request):
    return templates.TemplateResponse(request, "teacher.html", {"lang": state.language, "local_teacher": can_reset_penalties(request)})


@app.get('/students', response_class=HTMLResponse)
async def students_page(request: Request):
    return templates.TemplateResponse(request, 'students.html', {})


@app.get('/api/students')
async def students_status(request: Request):
    data = wifi_access.students(wifi_penalty_start())
    data['can_reset_penalties'] = can_reset_penalties(request)
    return JSONResponse(data, headers={'Cache-Control': 'no-store'})


@app.post('/api/students/reset_penalties')
async def reset_student_penalties(request: Request):
    if not can_reset_penalties(request):
        return JSONResponse({'ok': False, 'error': 'Сброс штрафов доступен с ноутбука преподавателя'}, status_code=403)
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        return JSONResponse({'ok': False, 'error': 'Ожидается JSON'}, status_code=415)
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JSONResponse({'ok': False, 'error': 'Некорректный запрос'}, status_code=400)
    mac = data.get('mac')
    if mac is not None:
        if not isinstance(mac, str) or not re.fullmatch(r'[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}', mac):
            return JSONResponse({'ok': False, 'error': 'Некорректный MAC'}, status_code=400)
        mac = mac.lower()
    async with state.lock:
        if mac is not None and mac not in wifi_access.registered():
            return JSONResponse({'ok': False, 'error': 'Устройство не зарегистрировано'}, status_code=404)
        count = wifi_access.reset_penalties(mac)
    return {'ok': True, 'devices': count}


async def enforce_wifi_access():
    while True:
        await asyncio.sleep(1)
        try:
            for info in tuple(state.students.values()):
                ws = info.get('ws')
                if ws is not None:
                    wifi_access.remember(info.get('ip', ''), info.get('name', ''))
                    if wifi_access.blocked(info.get('ip', ''), wifi_penalty_start()):
                        await ws.close(code=4403, reason='Wi-Fi disconnected; site blocked for 10 minutes')
        except (OSError, RuntimeError):
            # A vanished socket or temporarily unavailable snapshot must not stop the monitor task.
            continue


@app.get("/test", response_class=HTMLResponse)
async def test_page(request: Request):
    return templates.TemplateResponse(request, "student.html", {"strings": STUDENT_STRINGS, "lang": state.language}, headers={"Cache-Control": "no-store"})


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "connected": state.connected_count(), "expected": state.expected}


@app.post("/api/upload_test")
async def upload_test(file: UploadFile = File(...)):
    if state.test_started:
        return JSONResponse({"ok": False, "error": "Сначала завершите текущий тест"}, status_code=409)
    content = (await file.read()).decode("utf-8", errors="replace")
    try:
        questions = parse_gift(content)
    except ValueError as exc:
        return JSONResponse({'ok': False, 'error': str(exc)}, status_code=400)
    if not questions:
        return JSONResponse({"ok": False, "error": "Не удалось распознать вопросы в файле"}, status_code=400)

    async with state.lock:
        if state.test_started:
            return JSONResponse({"ok": False, "error": "Сначала завершите текущий тест"}, status_code=409)
        cancel_question_timer()
        reset_participants()
        state.questions = questions
        state.test_filename = upload_name(file.filename)
        state.started_at = state.finished_at = None
        state.participant_ids = set()
        state.test_finished = False
        state.current_index = -1
        state.answers = {}

    await notify_teachers()
    return {"ok": True, "count": len(questions)}


@app.get("/api/results")
async def get_results():
    rows = []
    for sid, info in state.students.items():
        student_answers = state.answers.get(sid, {})
        correct_count = 0
        for q in state.questions:
            given = student_answers.get(q.id)
            if given is not None and q.check(given):
                correct_count += 1
        rows.append({
            "name": info["name"],
            "answered": len(student_answers),
            "correct": correct_count,
            "incorrect": len(state.questions) - correct_count,
            "unanswered": len(state.questions) - len(student_answers),
            "total": len(state.questions),
        })
    return {"results": rows, "total_questions": len(state.questions)}


def report_snapshot() -> dict:
    total = len(state.questions)
    rows = []
    for sid, info in state.students.items():
        if sid not in state.participant_ids:
            continue
        answers = state.answers.get(sid, {})
        answered = sum(q.id in answers for q in state.questions)
        correct = sum(q.id in answers and q.check(answers[q.id]) for q in state.questions)
        rows.append({"name": info["name"], "answered": answered, "correct": correct,
                     "incorrect": total - correct, "unanswered": total - answered,
                     "percent": 100 * correct / total if total else 0})
    return {"test_filename": state.test_filename or "Тест.gift", "started_at": state.started_at,
            "finished_at": state.finished_at, "question_seconds": state.question_seconds,
            "total_questions": total, "students": rows}


async def prepare_report(owner: AppState, snapshot: dict) -> tuple[bytes, str] | None:
    try:
        content = await run_in_threadpool(build_report, snapshot)
        result = content, "Отчёт " + Path(snapshot["test_filename"]).stem + ".docx"
    except Exception:
        logger.exception("Не удалось сформировать отчёт DOCX")
        result = None

    async with owner.lock:
        if owner is state and owner.report_task is asyncio.current_task():
            owner.report_status = "ready" if result is not None else "error"
            await notify_teachers()
    return result


@app.get("/api/results/report.docx")
async def download_report():
    async with state.lock:
        task = state.report_task
        if task is None:
            return JSONResponse({"ok": False, "error": "Отчёт доступен после завершения тестирования"}, status_code=409)
    report = await asyncio.shield(task)
    if report is None:
        return JSONResponse({"ok": False, "error": "Не удалось сформировать отчёт"}, status_code=500)
    content, filename = report
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": "attachment; filename=report.docx; filename*=UTF-8''" + quote(filename, safe=''),
                             "Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# WebSocket: студент
# ---------------------------------------------------------------------------

@app.websocket("/ws/student")
async def ws_student(websocket: WebSocket, name: str = "Студент", student_id: str = ""):
    await websocket.accept()
    name = name.strip()[:100] or "Студент"
    async with state.lock:
        if student_id not in state.students:
            student_id = str(uuid.uuid4())
        previous = state.students.get(student_id, {}).get("ws")
        client_ip = websocket.client.host if websocket.client else ''
        mac = wifi_access.remember(client_ip, name)
        state.students[student_id] = {"name": name, "ws": websocket, "ip": client_ip, "mac": mac}
        state.answers.setdefault(student_id, {})
        if state.test_started:
            state.participant_ids.add(student_id)
            if student_id not in state.progress:
                state.progress[student_id] = {'index': 0, 'deadline': time.monotonic() + state.question_seconds}
                schedule_question_timer()
    if previous is not None:
        await previous.close(code=4001)
    await notify_teachers()
    await websocket.send_json({
        "type": "joined", "student_id": student_id,
        "test_started": state.test_started, "test_finished": state.test_finished,
    })
    async with state.lock:
        if state.test_finished:
            await websocket.send_json({'type': 'finished'})
        elif state.test_started:
            await send_student_question(student_id)
    try:
        while True:
            msg = await websocket.receive_json()
            if wifi_access.blocked(websocket.client.host if websocket.client else ''):
                await websocket.close(code=4403)
                break
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
            elif msg.get("type") == "answer":
                qid, value = msg.get("question_id"), msg.get("value")
                async with state.lock:
                    if state.students[student_id].get("ws") is not websocket:
                        break
                    progress = state.progress.get(student_id, {})
                    index = progress.get('index', -1)
                    question = state.questions[index] if state.test_started and 0 <= index < len(state.questions) else None
                    valid = (question is not None and qid == question.id
                             and time.monotonic() < progress['deadline'])
                    if valid and question.qtype in ("short_answer", "numerical"):
                        valid = isinstance(value, str) and 0 < len(value.strip()) <= 2000
                        if valid:
                            value = value.strip()
                    elif valid and question.qtype == 'matching':
                        valid = (isinstance(value, list) and len(value) == len(question.answers)
                                 and all(type(v) is int and 0 <= v < len(question.matching_choices()) for v in value))
                    elif valid and question.qtype == "true_false":
                        valid = isinstance(value, str) and value in ("TRUE", "FALSE")
                    elif valid:
                        valid = (isinstance(value, list) and 0 < len(value) <= len(question.answers)
                                 and all(type(v) is int and 0 <= v < len(question.answers) for v in value)
                                 and len(set(value)) == len(value))
                    if valid:
                        state.answers.setdefault(student_id, {}).setdefault(qid, value)
                        await websocket.send_json({'type': 'answer_saved', 'question_id': qid})
                        await advance_student_locked(student_id)
                if not valid:
                    await websocket.send_json({"type": "error", "question_id": qid, "message": "Ответ не принят: время вышло, вопрос сменился или ответ не заполнен."})
                    continue

    except WebSocketDisconnect:
        pass
    finally:
        async with state.lock:
            if state.students.get(student_id, {}).get("ws") is websocket:
                state.students[student_id]["ws"] = None
        await notify_teachers()


# ---------------------------------------------------------------------------
# WebSocket: преподаватель
# ---------------------------------------------------------------------------

@app.websocket("/ws/teacher")
async def ws_teacher(websocket: WebSocket):
    await websocket.accept()
    state.teacher_sockets.add(websocket)
    await notify_teachers()

    try:
        while True:
            data = await websocket.receive_json()
            action = data.get("type")

            if action == "set_expected":
                try:
                    value = int(data.get("value", 0))
                except (TypeError, ValueError):
                    value = 0
                state.expected = max(0, value)
                await notify_teachers()

            elif action == "set_question_seconds":
                value = data.get("value")
                async with state.lock:
                    if state.test_started:
                        error = "Время можно менять только до начала теста"
                    elif type(value) is not int or not 1 <= value <= 3600:
                        error = "Укажите целое число секунд от 1 до 3600"
                    else:
                        state.question_seconds = value
                        error = None
                if error:
                    await websocket.send_json({"type": "error", "message": error})
                await notify_teachers()

            elif action == "start_test":
                async with state.lock:
                    if state.test_started:
                        continue
                    duration = data.get("question_seconds", state.question_seconds)
                    if type(duration) is not int or not 1 <= duration <= 3600:
                        await websocket.send_json({"type": "error", "message": "Укажите целое число секунд от 1 до 3600"})
                        continue
                    state.question_seconds = duration
                    force = bool(data.get("force", False))
                    ready = state.connected_count() >= state.expected and state.expected > 0
                    if (ready or force) and state.questions:
                        reset_participants()
                        state.test_started = True
                        state.test_finished = False
                        state.current_index = 0
                        state.started_at = datetime.now(timezone.utc)
                        state.finished_at = None
                        state.participant_ids = {sid for sid, info in state.students.items() if info.get("ws") is not None}
                        state.answers = {}
                        deadline = time.monotonic() + state.question_seconds
                        state.progress = {sid: {'index': 0, 'deadline': deadline} for sid in state.participant_ids}
                        schedule_question_timer()
                        for sid in state.participant_ids:
                            await send_student_question(sid)
                        await notify_teachers()
                    else:
                        message = "Сначала загрузите тест (GIFT-файл)" if not state.questions else "Не все студенты подключились"
                        await websocket.send_json({"type": "error", "message": message})

            elif action == "reset":
                async with state.lock:
                    cancel_question_timer()
                    reset_participants()
                    state.test_started = False
                    state.test_finished = False
                    state.expected = 0
                    state.questions = []
                    state.test_filename = ""
                    state.started_at = state.finished_at = None
                    state.participant_ids = set()
                    state.current_index = -1
                    state.answers = {}
                    for info in tuple(state.students.values()):
                        if info.get("ws") is not None:
                            try:
                                await info["ws"].send_json({"type": "reset"})
                            except Exception:
                                pass
                    await notify_teachers()

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        state.teacher_sockets.discard(websocket)
