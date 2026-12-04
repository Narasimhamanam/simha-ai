import os
import asyncio
import httpx
import json
import uuid
import anyio
import base64
import datetime
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from bson import ObjectId
from dotenv import load_dotenv

from database import (
    get_chat_collection,
    get_documents_collection,
    ensure_indexes,
)
from models.schemas import (
    CreateChatRequest,
    MessageRequest,
    ChatRequest,
    RenameChatRequest,
    ImageAnalysisRequest,
    EmailDraftRequest,
    SummarizeUrlRequest,
    CalendarEventRequest,
)
from agents.router import route_query
from ai.provider_errors import GenerationError, chat_failure
from agents.email_agent import generate_email_draft
from agents.automation_agent import summarize_url, generate_calendar_event
from memory.chat_memory import conversation_memory
from rag.stored_documents import answer, embeddings, extract_chunks

from services.entitlement import get_user_entitlement
from services.usage import (
    check_user_quota,
    reserve_quota,
    get_usage_summary,
)
from security.rate_limiter import rate_limit_check
from security.auth import get_current_user

from routes.payments import router as payments_router
from routes.admin import router as admin_router
from routes.auth import router as auth_router

load_dotenv()

# Limits & Cost Controls (Accepts up to 30MB documents)
MAX_DOC_SIZE_BYTES = int(os.getenv("MAX_DOCUMENT_SIZE_MB", "30")) * 1024 * 1024
MAX_IMAGE_SIZE_BYTES = int(os.getenv("MAX_IMAGE_SIZE_MB", "20")) * 1024 * 1024

# Concurrency semaphore for LLM calls
groq_semaphore = asyncio.Semaphore(10)


async def _queue_worker_loop(stop_event: asyncio.Event):
    """Background worker processing due scheduled email automation jobs."""
    from services.send_queue import process_due_jobs
    while not stop_event.is_set():
        try:
            await process_due_jobs()
        except Exception as exc:
            print(f"[QueueWorker] Pass error: {exc}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30.0)
        except asyncio.TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: ensure database indexes and start background queue worker
    await ensure_indexes()
    stop_event = asyncio.Event()
    tasks = []
    if scheduled_email_enabled():
        tasks.append(asyncio.create_task(_queue_worker_loop(stop_event)))
    if delivery_enabled() and worker_mode() == "inprocess":
        tasks.append(asyncio.create_task(run_outreach_worker(stop_event)))
    try:
        yield
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    title="Simha AI API",
    description="Simha AI Multi-Agent Platform Backend",
    version="3.0.0",
    lifespan=lifespan,
)

# -----------------------------------
# CORS
# -----------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("ALLOWED_ORIGINS", "").split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

# -----------------------------------
# ROUTERS
# -----------------------------------
from routes.razorpay_billing import router as razorpay_router
from routes.agent_mode import agent_user, router as agent_router, scheduled_email_enabled
from routes.agent_applications import router as agent_applications_router
from routes.agent_batches import delivery_enabled, router as agent_batches_router, worker_mode
from routes.agent_campaign_admin import router as agent_campaign_admin_router
from routes.agent_tracker import router as agent_tracker_router
from routes.agent_resume_tools import router as agent_resume_tools_router
from routes.agent_job_preferences import router as agent_job_preferences_router
from outreach_worker_main import run_outreach_worker
app.include_router(agent_router)
app.include_router(agent_applications_router)
app.include_router(agent_batches_router)
app.include_router(agent_campaign_admin_router)
app.include_router(agent_tracker_router)
app.include_router(agent_resume_tools_router)
app.include_router(agent_job_preferences_router)
app.include_router(razorpay_router)
app.include_router(payments_router)
app.include_router(admin_router)
app.include_router(auth_router)

# -----------------------------------
# HEALTH & KEEP-ALIVE
# -----------------------------------
@app.get("/")
async def root():
    return {
        "service": "Simha AI (Intelligent Multi-Agent Platform)",
        "status": "operational",
        "version": "3.0.0",
        "disclaimer": "Simha AI is an independent multi-agent AI platform.",
    }


@app.get("/ping")
async def ping():
    return {"status": "ok", "message": "Simha AI core is warm ⚡"}


@app.get("/health")
async def health():
    
    return {
        "status": "healthy",
        "version": "3.0.0",
    }


# -----------------------------------
# USER ENTITLEMENT & USAGE
# -----------------------------------
@app.get("/user-credits/{email}")
@app.get("/user-usage/{email}")
async def fetch_user_usage(email: str, user: dict = Depends(get_current_user)):
    if email.strip().lower() != user["email"]:
        raise HTTPException(404, "Account not found.")
    email = user["email"]
    """Returns combined entitlement and daily usage stats for the user."""
    summary = await get_usage_summary(email, uid=user.get("uid"))
    # Return backward-compatible fields along with new SaaS metrics
    summary["credits"] = 999.0 if summary.get("is_premium") else max(0.0, float(summary["messages_limit"] - summary["messages_used"]))
    summary["is_pro"] = summary.get("is_premium", False)
    return summary


@app.get("/user-entitlement/{email}")
async def fetch_user_entitlement(email: str, user: dict = Depends(get_current_user)):
    if email.strip().lower() != user["email"]:
        raise HTTPException(404, "Account not found.")
    email = user["email"]
    """Returns active pass and expiration details for the user."""
    return await get_user_entitlement(email, uid=user.get("uid"))


# -----------------------------------
# SIMHA AI CHAT (STREAMING)
# -----------------------------------
def owned(identifier, user):
    if not identifier or not ObjectId.is_valid(identifier):
        raise HTTPException(400, "Invalid resource identifier.")
    return {"_id": ObjectId(identifier), "user_email": user["email"]}


async def require_document(identifier, user):
    query = owned(identifier, user)
    collection = get_documents_collection()
    if collection is None:
        raise HTTPException(503, "Document storage is unavailable.")
    document = await collection.find_one(query)
    if not document:
        raise HTTPException(404, "Document not found.")
    return document


@app.post("/v1/chat/stream")
@app.post("/stream-chat")
@app.post("/streamchat")
@app.post("/api/streamchat")
async def stream_chat(request: ChatRequest, req: Request, user: dict = Depends(get_current_user), receipt: dict = Depends(reserve_quota("message"))):
    rate_limit_check(req)

    user_id = user["email"]
    chat_id = request.chat_id
    if request.doc_id or request.file_name or request.doc_context:
        document = await require_document(request.doc_id, user)

    # Resolve message from query or direct message
    message = None
    if request.query:
        agent = (request.agent or "chat").lower()
        if agent.startswith("coding") or agent.startswith("code"):
            message = f"coding: {request.query}"
        elif agent.startswith("productivity"):
            message = f"productivity: {request.query}"
        elif agent.startswith("wisdom") or agent.startswith("divine"):
            message = f"wisdom: {request.query}"
        elif agent == "study":
            message = f"study: {request.query}"
        else:
            message = f"chat: {request.query}"
    elif request.message:
        message = request.message

    if not message:
        raise HTTPException(status_code=400, detail="Missing query or message.")

    canonical = req.url.path == "/v1/chat/stream"
    collection = get_chat_collection()
    if collection is None:
        raise HTTPException(503, "Chat storage unavailable.")
    now = datetime.datetime.now(datetime.timezone.utc)
    raw_message = request.query or request.message
    if not chat_id:
        created = await collection.insert_one({"user_email": user_id, "title": raw_message[:70],
                                               "messages": [], "updated_at": now})
        chat_id = str(created.inserted_id)
    key = owned(chat_id, user)
    chat = await collection.find_one(key, {"messages": {"$slice": -24}})
    def missing_chat():
        detail = {"code": "CHAT_NOT_FOUND", "message": "This chat is no longer available. Start a new workspace to send your message."}
        return HTTPException(404, detail if canonical else "Chat not found.")

    if chat is None:
        raise missing_chat()
    history = []
    for turn in chat.get("messages", []):
        if turn.get("role") == "user":
            history.append({"user": turn.get("content", "")[:1500], "assistant": ""})
        elif history and turn.get("role") == "assistant":
            history[-1]["assistant"] = turn.get("content", "")[:2000]
    user_turn = {"id": uuid.uuid4().hex, "role": "user", "content": raw_message, "file": request.file_name}
    written = await collection.update_one(key, {"$push": {"messages": user_turn}, "$set": {"updated_at": now}})
    if not written.matched_count:
        # A concurrent delete between lookup and write must not invoke the provider.
        raise missing_chat()
    reply_id = uuid.uuid4().hex

    async def events():
        fragments = []
        finished = False
        try:
            yield "meta", {"chat_id": chat_id, "message_id": reply_id, "agent": request.agent or "chat"}
            async with groq_semaphore:
                if request.doc_id or request.file_name or request.doc_context:
                    result = await answer(raw_message, document)
                    fragments.append(result["response"])
                    receipt["used"] = True
                    yield "delta", {"text": result["response"]}
                    yield "sources", result["sources"]
                else:
                    from starlette.concurrency import iterate_in_threadpool
                    stream = await asyncio.to_thread(route_query, message, history, stream=True)
                    try:
                        async for delta in iterate_in_threadpool(iter(stream)):
                            if delta:
                                fragments.append(delta)
                                receipt["used"] = True
                                yield "delta", {"text": delta}
                    finally:
                        close_stream = getattr(stream, "close", None)
                        if close_stream:
                            with anyio.CancelScope(shield=True):
                                await anyio.to_thread.run_sync(close_stream)
            if not fragments:
                raise GenerationError("empty")
            finished = True
        except Exception as exc:
            code, error_message, _, retryable = chat_failure(exc, partial=bool(fragments))
            yield "error", {"code": code, "message": error_message, "retryable": retryable}
        finally:
            if fragments:
                turn = {"id": reply_id, "role": "assistant", "content": "".join(fragments),
                        "partial": not finished, "parent_id": user_turn["id"]}
                with anyio.CancelScope(shield=True):
                    await collection.update_one(key, {"$push": {"messages": turn}})
        if finished:
            summary = await get_usage_summary(user_id, uid=user.get("uid"))
            yield "done", {"finish_reason": "stop", "usage": {"used": summary["messages_used"],
                                                               "limit": summary["messages_limit"]}}

    async def body():
        from contextlib import aclosing
        async with aclosing(events()) as messages:
            async for event, payload in messages:
                if canonical:
                    yield f"event: {event}\ndata: {json.dumps(payload)}\n\n"
                elif event == "delta":
                    yield payload["text"]
                elif event == "error":
                    yield payload["message"]
                elif event == "sources":
                    yield "".join(f"\n[{row['filename']} · p. {row['page']}]" for row in payload)
    return StreamingResponse(body(), media_type="text/event-stream" if canonical else "text/plain",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/chat")
@app.post("/api/chat")
async def chat_endpoint(request: ChatRequest, req: Request, user: dict = Depends(get_current_user), receipt: dict = Depends(reserve_quota("message"))):
    rate_limit_check(req)
    user_id = user["email"]

    message = request.query or request.message
    if not message:
        raise HTTPException(status_code=400, detail="Missing query or message.")


    if user_id not in conversation_memory:
        conversation_memory[user_id] = []

    history = conversation_memory[user_id]
    try:
        async with groq_semaphore:
            response = await asyncio.to_thread(route_query, message, history, stream=False)
    except Exception as exc:
        code, detail, status, retryable = chat_failure(exc)
        raise HTTPException(status, {"code": code, "message": detail, "retryable": retryable}) from None

    conversation_memory[user_id].append({"user": message, "assistant": response})
    receipt["used"] = True

    return {"response": response}


# -----------------------------------
# SIMHA VISION (IMAGE ANALYSIS)
# -----------------------------------
@app.post("/analyze-image")
async def analyze_image(request: ImageAnalysisRequest, req: Request, user: dict = Depends(get_current_user), receipt: dict = Depends(reserve_quota("image"))):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.image_base64:
        raise HTTPException(status_code=400, detail="image_base64 is required.")

    # Size check (base64 is ~1.37x the raw binary size)
    if len(request.image_base64) > MAX_IMAGE_SIZE_BYTES * 1.37:
        raise HTTPException(
            status_code=413,
            detail=f"Image exceeds maximum allowed size of {MAX_IMAGE_SIZE_BYTES // (1024 * 1024)}MB.",
        )


    if os.getenv("AI_PROVIDER", "").strip().lower() == "nvidia":
        from ai.nvidia_provider import NvidiaProvider
        import re

        image = request.image_base64
        if not image.startswith("data:"):
            image = "data:image/jpeg;base64," + image
        if not re.fullmatch(r"data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/=]+", image):
            raise HTTPException(422, "Upload a JPEG, PNG, or WebP image.")
        provider = NvidiaProvider(model=os.getenv("NVIDIA_VISION_MODEL") or os.getenv("NVIDIA_MODEL"))
        content = [
            {"type": "text", "text": request.prompt or "Read and describe this image."},
            {"type": "image_url", "image_url": {"url": image}},
        ]
        try:
            reply = await asyncio.to_thread(provider.generate, content,
                system_prompt="Answer using the image. Transcribe visible text faithfully and identify unreadable text.")
        except GenerationError as exc:
            _, message, status, _ = chat_failure(exc)
            raise HTTPException(status, message) from None
        receipt["used"] = True
        return {"response": reply, "model": provider.model}

    # ── Option 1: Google Gemini (REST API via httpx or SDK) ─────────────────
    gemini_api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if gemini_api_key:
        try:
            import re
            image_data = request.image_base64
            mime_type = "image/jpeg"
            if image_data.startswith("data:"):
                match = re.match(r"data:([^;]+);base64,(.+)", image_data)
                if match:
                    mime_type = match.group(1)
                    image_data = match.group(2)

            # Direct Google Generative Language REST API (resilient & fast)
            gemini_payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": request.prompt or "Describe this image in detail."},
                            {
                                "inline_data": {
                                    "mime_type": mime_type,
                                    "data": image_data,
                                }
                            },
                        ]
                    }
                ],
                "generationConfig": {
                    "temperature": 0.3,
                    "maxOutputTokens": 2048,
                },
            }

            models = ["gemini-1.5-flash", "gemini-2.0-flash", "gemini-1.5-pro"]
            for model in models:
                try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_api_key}"
                    async with httpx.AsyncClient(timeout=30.0) as client:
                        resp = await client.post(url, json=gemini_payload)
                        if resp.status_code == 200:
                            data = resp.json()
                            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                            text = parts[0].get("text", "") if parts else ""
                            if text:
                                receipt["used"] = True
                                return {"response": text, "model": model}
                except Exception as model_err:
                    print(f"[Simha Vision] Gemini model {model} attempt notice: {model_err}")
                    continue

        except Exception as gemini_exc:
            print(f"[Simha Vision] Gemini REST error, falling back to Groq: {gemini_exc}")

    # ── Option 2: Groq Vision (llama-3.2-11b / 90b) ─────────────────────────
    groq_api_key = os.getenv("GROQ_API_KEY")
    if groq_api_key:
        groq_models = ["llama-3.2-11b-vision-preview", "llama-3.2-90b-vision-preview"]
        for g_model in groq_models:
            try:
                from groq import Groq
                groq_client = Groq(api_key=groq_api_key)
                completion = groq_client.chat.completions.create(
                    model=g_model,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": request.image_base64},
                                },
                                {"type": "text", "text": request.prompt or "Describe this image in detail."},
                            ],
                        }
                    ],
                    temperature=0.3,
                    max_tokens=2048,
                )
                response_text = completion.choices[0].message.content or ""
                if response_text:
                    receipt["used"] = True
                    return {"response": response_text, "model": g_model}
            except Exception as groq_exc:
                print(f"[Simha Vision] Groq {g_model} error: {groq_exc}")
                continue

    raise HTTPException(
        status_code=503,
        detail="No vision-capable API key configured or available. Please set GEMINI_API_KEY or GROQ_API_KEY in your environment variables.",
    )




# -----------------------------------
# SIMHA PRODUCTIVITY: EMAIL
# -----------------------------------
@app.post("/generate-email")
@app.post("/generate-email-draft")
async def generate_email(request: EmailDraftRequest, req: Request, user: dict = Depends(agent_user), receipt: dict = Depends(reserve_quota("message"))):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.prompt or not request.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is required.")


    try:
        draft = await asyncio.to_thread(
            generate_email_draft,
            prompt=request.prompt.strip(),
            sender_name=request.sender_name or "",
            recipient_name=request.recipient_name or "",
            recipient_email=request.recipient_email or "",
            context=request.context or "",
            tone=request.tone or "professional",
            additional_instructions=request.additional_instructions or "",
        )
        receipt["used"] = draft.get("draft_source") != "template"
        return draft
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Email draft failed: {str(exc)}")


# -----------------------------------
# SIMHA RESEARCH: URL SUMMARIZER
# -----------------------------------
@app.post("/summarize-url")
async def summarize_url_endpoint(request: SummarizeUrlRequest, req: Request, user: dict = Depends(agent_user), receipt: dict = Depends(reserve_quota("message"))):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.url or not request.url.startswith("http"):
        raise HTTPException(status_code=400, detail="A valid HTTP/HTTPS URL is required.")


    try:
        result = await summarize_url(request.url)
        receipt["used"] = True
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"URL summarization failed: {str(exc)}")


# -----------------------------------
# SIMHA PRODUCTIVITY: CALENDAR
# -----------------------------------
@app.post("/generate-calendar-event")
async def generate_calendar_endpoint(request: CalendarEventRequest, req: Request, user: dict = Depends(agent_user), receipt: dict = Depends(reserve_quota("message"))):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.prompt or not request.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is required.")


    try:
        event = generate_calendar_event(prompt=request.prompt.strip(), sender_name=request.sender_name or "")
        receipt["used"] = True
        return event
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Calendar event generation failed: {str(exc)}")


# -----------------------------------
# SIMHA DOCS: UPLOAD & RAG
# -----------------------------------
@app.post("/upload-pdf")
async def upload_pdf(
    receipt: dict = Depends(reserve_quota("document")),
    user: dict = Depends(get_current_user),
    file: UploadFile = File(...),
    user_email: str = Form(""),
    chat_id: str = Form(""),
):
    user_email = user["email"]
    collection = get_documents_collection()
    if collection is None:
        raise HTTPException(503, "Document storage unavailable.")
    content = await file.read(MAX_DOC_SIZE_BYTES + 1)
    if len(content) > MAX_DOC_SIZE_BYTES:
        raise HTTPException(413, "Document exceeds the configured size limit.")
    try:
        chunks = await asyncio.to_thread(extract_chunks, content, file.filename or "")
    except Exception as exc:
        raise HTTPException(422, "No readable passages or file exceeds indexing limits.") from exc
    model = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2")
    vectors = await embeddings([c["text"] for c in chunks], model)
    if vectors:
        for chunk, vector in zip(chunks, vectors):
            chunk["embedding"] = vector
    pages = max(c["page"] for c in chunks)
    record = {"user_email": user_email, "file_name": file.filename, "file_size": len(content),
              "chat_id": chat_id or None, "file_type": file.content_type, "pages": pages,
              "uploaded_at": datetime.datetime.now(datetime.timezone.utc), "chunks": chunks,
              "embedding_model": model if vectors else None}
    doc_id = str((await collection.insert_one(record)).inserted_id)
    receipt["used"] = True

    return {
        "message": "Document indexed successfully in Simha Docs",
        "doc_id": doc_id,
        "file_name": file.filename,
        "pages": pages,
        "status": "ready",
    }



@app.get("/get-documents/{user_email}")
async def get_documents(user_email: str, user: dict = Depends(get_current_user)):
    if user_email.strip().lower() != user["email"]:
        raise HTTPException(404, "Account not found.")
    user_email = user["email"]
    docs_collection = get_documents_collection()
    if docs_collection is None:
        return []

    cursor = docs_collection.find({"user_email": user_email}, {"chunks": 0}, sort=[("uploaded_at", -1)])
    docs = []
    async for doc in cursor:
        uploaded = doc.get("uploaded_at")
        docs.append({
            "id": str(doc["_id"]),
            "file_name": doc.get("file_name", ""),
            "file_size": doc.get("file_size", 0),
            "file_type": doc.get("file_type", ""),
            "chat_id": doc.get("chat_id"),
            "pages": doc.get("pages", 0),
            "uploaded_at": uploaded.isoformat() if isinstance(uploaded, datetime.datetime) else "",
        })
    return docs


@app.delete("/delete-document/{doc_id}")
async def delete_document(doc_id: str, user: dict = Depends(get_current_user)):
    docs_collection = get_documents_collection()
    if docs_collection is None:
        raise HTTPException(status_code=500, detail="Database not configured")
    result = await docs_collection.delete_one(owned(doc_id, user))
    if not result.deleted_count:
        raise HTTPException(404, "Document not found.")
    return {"message": "Document removed from Simha Docs"}


@app.post("/ask-pdf")
async def ask_pdf_question(request: ChatRequest, user: dict = Depends(get_current_user), receipt: dict = Depends(reserve_quota("message"))):
    document = await require_document(request.doc_id, user)
    question = request.message or request.query
    if not question:
        raise HTTPException(status_code=400, detail="Question is required.")
    result = await answer(question, document)
    receipt["used"] = True
    return result


# -----------------------------------
# CHAT SESSION MANAGEMENT
# -----------------------------------
@app.post("/create-chat")
async def create_chat(request: CreateChatRequest, user: dict = Depends(get_current_user)):
    collection = get_chat_collection()
    if collection is None:
        raise HTTPException(status_code=500, detail="MongoDB not configured")

    new_chat = {
        "user_email": user["email"],
        "title": request.title,
        "messages": [],
        "created_at": datetime.datetime.now(datetime.timezone.utc),
        "updated_at": datetime.datetime.now(datetime.timezone.utc),
    }
    result = await collection.insert_one(new_chat)
    return {"chat_id": str(result.inserted_id)}


@app.get("/get-chats/{user_email}")
async def get_chats(user_email: str, user: dict = Depends(get_current_user)):
    if user_email.strip().lower() != user["email"]:
        raise HTTPException(404, "Account not found.")
    user_email = user["email"]
    collection = get_chat_collection()
    if collection is None:
        return []

    try:
        cursor = collection.find({"user_email": user_email}, sort=[("_id", -1)])
        docs = await cursor.to_list(length=50)
    except Exception as exc:
        print(f"[Simha DB] get_chats error: {exc}")
        return []

    result = []
    for doc in docs:
        messages = doc.get("messages", [])
        if len(messages) > 100:
            messages = messages[-100:]
        result.append({
            "id": str(doc["_id"]),
            "title": doc.get("title", "New Chat"),
            "messages": messages,
        })
    return result


@app.post("/save-message")
async def save_message(request: MessageRequest, user: dict = Depends(get_current_user)):
    collection = get_chat_collection()
    if collection is None:
        raise HTTPException(status_code=500, detail="MongoDB not configured")

    result = await collection.update_one(
        owned(request.chat_id, user),
        {
            "$push": {"messages": {"role": request.role, "content": request.content}},
            "$set": {"updated_at": datetime.datetime.now(datetime.timezone.utc)},
        },
    )
    if not result.matched_count:
        raise HTTPException(404, "Chat not found.")
    return {"message": "Message saved"}


@app.patch("/rename-chat/{chat_id}")
async def rename_chat(chat_id: str, request: RenameChatRequest, user: dict = Depends(get_current_user)):
    collection = get_chat_collection()
    if collection is None:
        raise HTTPException(status_code=500, detail="MongoDB not configured")
    result = await collection.update_one(
        owned(chat_id, user),
        {
            "$set": {
                "title": request.title,
                "updated_at": datetime.datetime.now(datetime.timezone.utc),
            }
        },
    )
    if not result.matched_count:
        raise HTTPException(404, "Chat not found.")
    return {"message": "Chat renamed"}


@app.delete("/delete-chat/{chat_id}")
async def delete_chat(chat_id: str, user: dict = Depends(get_current_user)):
    collection = get_chat_collection()
    if collection is None:
        raise HTTPException(status_code=500, detail="MongoDB not configured")
    result = await collection.delete_one(owned(chat_id, user))
    if not result.deleted_count:
        raise HTTPException(404, "Chat not found.")
    return {"message": "Chat deleted"}
