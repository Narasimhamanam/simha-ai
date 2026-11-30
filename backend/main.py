import os
import asyncio
import httpx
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
from agents.email_agent import generate_email_draft
from agents.automation_agent import summarize_url, generate_calendar_event
from memory.chat_memory import conversation_memory
from rag.pdf_processor import process_pdf, process_document
from rag.vector_store import create_vector_store
from rag.rag_chain import ask_pdf, query_document_rag

from services.entitlement import get_user_entitlement
from services.usage import (
    check_user_quota,
    record_user_usage,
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: ensure database indexes
    await ensure_indexes()
    yield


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
    summary = await get_usage_summary(email)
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
    return await get_user_entitlement(email)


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
    if not await collection.find_one(query, {"_id": 1}):
        raise HTTPException(404, "Document not found.")


@app.post("/stream-chat")
@app.post("/streamchat")
@app.post("/api/streamchat")
async def stream_chat(request: ChatRequest, req: Request, user: dict = Depends(get_current_user)):
    rate_limit_check(req)

    user_id = user["email"]
    chat_id = request.chat_id
    if request.doc_id or request.file_name or request.doc_context:
        await require_document(request.doc_id, user)

    # Resolve message from query or direct message
    message = None
    if request.query:
        agent = (request.agent or "study").lower()
        if agent.startswith("coding") or agent.startswith("code"):
            message = f"coding: {request.query}"
        elif agent.startswith("productivity"):
            message = f"productivity: {request.query}"
        elif agent.startswith("wisdom") or agent.startswith("divine"):
            message = f"wisdom: {request.query}"
        else:
            message = f"study: {request.query}"
    elif request.message:
        message = request.message

    if not message:
        raise HTTPException(status_code=400, detail="Missing query or message.")

    # 1. Quota Check
    await check_user_quota(user_id, request_type="message")

    # 2. Build conversation history
    history = []
    if chat_id:
        collection = get_chat_collection()
        if collection is not None:
            try:
                doc = await collection.find_one(owned(chat_id, user))
                if not doc:
                    raise HTTPException(404, "Chat not found.")
                if doc.get("messages"):
                    raw_msgs = doc["messages"][-40:]
                    for i in range(0, len(raw_msgs) - 1, 2):
                        u = raw_msgs[i]
                        a = raw_msgs[i + 1] if i + 1 < len(raw_msgs) else None
                        if u.get("role") == "user" and a and a.get("role") == "assistant":
                            history.append({"user": u["content"], "assistant": a["content"]})
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(503, "Chat history unavailable.")

    if not history and user_id in conversation_memory:
        history = conversation_memory[user_id][-20:]

    # 3. Stream generator with Groq semaphore and usage recording
    async def generate():
        full_response = ""
        try:
            async with groq_semaphore:
                loop = asyncio.get_event_loop()
                # If document is attached, perform grounded RAG retrieval
                if request.doc_id or request.file_name or request.doc_context:
                    query_text = request.query or request.message or message
                    rag_result = await loop.run_in_executor(
                        None, lambda: query_document_rag(question=query_text, doc_id=request.doc_id)
                    )
                    response_text = rag_result.get("response", "")
                    sources = rag_result.get("sources", [])
                    if sources:
                        citation_lines = "\n\n**Sources:**\n" + "\n".join([f"• `{s['filename']}` — Page {s.get('page', 1)}" for s in sources])
                        response_text += citation_lines
                    if not response_text:
                        raise ValueError("Empty document answer")
                    full_response = response_text
                    yield response_text
                else:
                    from starlette.concurrency import iterate_in_threadpool

                    upstream = await asyncio.to_thread(route_query, message, history, stream=True)
                    async for delta in iterate_in_threadpool(iter(upstream)):
                        if delta:
                            full_response += delta
                            yield delta
        except Exception as exc:
            err_msg = "Simha AI is momentarily processing high volume. Please try again."
            full_response = ""
            yield err_msg
            print(f"[Simha Stream] Error: {exc}")
        finally:
            if full_response:
                # Record usage upon completion
                await record_user_usage(user_id, request_type="message", tokens_estimated=len(full_response) // 4)

                # Update in-memory history
                if user_id not in conversation_memory:
                    conversation_memory[user_id] = []
                conversation_memory[user_id].append({"user": message, "assistant": full_response})
                if len(conversation_memory[user_id]) > 30:
                    conversation_memory[user_id] = conversation_memory[user_id][-30:]

                # Persist to MongoDB
                if chat_id:
                    collection = get_chat_collection()
                    if collection is not None:
                        try:
                            await collection.update_one(
                                owned(chat_id, user),
                                {
                                    "$push": {
                                        "messages": {
                                            "$each": [
                                                {"role": "user", "content": request.query or message, "file": request.file_name},
                                                {"role": "assistant", "content": full_response},
                                            ]
                                        }
                                    },
                                    "$set": {"updated_at": datetime.datetime.now(datetime.timezone.utc)},
                                },
                            )
                        except Exception as db_err:
                            print("[Simha Stream] DB save error:", db_err)

    return StreamingResponse(generate(), media_type="text/plain")


@app.post("/chat")
@app.post("/api/chat")
async def chat_endpoint(request: ChatRequest, req: Request, user: dict = Depends(get_current_user)):
    rate_limit_check(req)
    user_id = user["email"]

    message = request.query or request.message
    if not message:
        raise HTTPException(status_code=400, detail="Missing query or message.")

    await check_user_quota(user_id, request_type="message")

    if user_id not in conversation_memory:
        conversation_memory[user_id] = []

    history = conversation_memory[user_id]
    response = route_query(message, history, stream=False)

    conversation_memory[user_id].append({"user": message, "assistant": response})
    await record_user_usage(user_id, request_type="message")

    return {"response": response}


# -----------------------------------
# SIMHA VISION (IMAGE ANALYSIS)
# -----------------------------------
@app.post("/analyze-image")
async def analyze_image(request: ImageAnalysisRequest, req: Request, user: dict = Depends(get_current_user)):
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

    await check_user_quota(user_email, request_type="image")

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
                                await record_user_usage(user_email, request_type="image")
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
                    await record_user_usage(user_email, request_type="image")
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
async def generate_email(request: EmailDraftRequest, req: Request, user: dict = Depends(get_current_user)):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.prompt or not request.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is required.")

    await check_user_quota(user_email, request_type="message")

    try:
        draft = generate_email_draft(
            prompt=request.prompt.strip(),
            sender_name=request.sender_name or "",
            recipient_name=request.recipient_name or "",
            recipient_email=request.recipient_email or "",
            context=request.context or "",
            tone=request.tone or "professional",
            additional_instructions=request.additional_instructions or "",
        )
        await record_user_usage(user_email, request_type="message")
        return draft
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Email draft failed: {str(exc)}")


# -----------------------------------
# SIMHA RESEARCH: URL SUMMARIZER
# -----------------------------------
@app.post("/summarize-url")
async def summarize_url_endpoint(request: SummarizeUrlRequest, req: Request, user: dict = Depends(get_current_user)):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.url or not request.url.startswith("http"):
        raise HTTPException(status_code=400, detail="A valid HTTP/HTTPS URL is required.")

    await check_user_quota(user_email, request_type="message")

    try:
        result = await summarize_url(request.url)
        await record_user_usage(user_email, request_type="message")
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"URL summarization failed: {str(exc)}")


# -----------------------------------
# SIMHA PRODUCTIVITY: CALENDAR
# -----------------------------------
@app.post("/generate-calendar-event")
async def generate_calendar_endpoint(request: CalendarEventRequest, req: Request, user: dict = Depends(get_current_user)):
    rate_limit_check(req)
    user_email = user["email"]

    if not request.prompt or not request.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is required.")

    await check_user_quota(user_email, request_type="message")

    try:
        event = generate_calendar_event(prompt=request.prompt.strip(), sender_name=request.sender_name or "")
        await record_user_usage(user_email, request_type="message")
        return event
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Calendar event generation failed: {str(exc)}")


# -----------------------------------
# SIMHA DOCS: UPLOAD & RAG
# -----------------------------------
@app.post("/upload-pdf")
async def upload_pdf(
    user: dict = Depends(get_current_user),
    file: UploadFile = File(...),
    user_email: str = Form(""),
    chat_id: str = Form(""),
):
    user_email = user["email"]
    ALLOWED_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".md", ".csv", ".rst"}
    import uuid
    from pathlib import Path as _Path

    # Check quota for document processing
    await check_user_quota(user_email or "guest", request_type="document")

    content = await file.read(MAX_DOC_SIZE_BYTES + 1)
    file_size = len(content)

    if file_size > MAX_DOC_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of {MAX_DOC_SIZE_BYTES // (1024*1024)}MB.",
        )

    ext = _Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # Collision-safe filename: uuid4 prefix keeps concurrent uploads isolated
    safe_name = f"{uuid.uuid4().hex}{ext}"
    os.makedirs("uploads", exist_ok=True)
    file_path = os.path.join("uploads", safe_name)
    with open(file_path, "wb") as buffer:
        buffer.write(content)

    # Assign persistent doc_id (from MongoDB or deterministic UUID)
    doc_id = uuid.uuid4().hex[:16]
    docs_collection = get_documents_collection()
    if docs_collection is not None and user_email:
        doc_record = {
            "user_email": user_email,
            "file_name": file.filename,
            "file_size": file_size,
            "file_type": file.content_type or f"application/{ext.lstrip('.')}",
            "chat_id": chat_id or None,
            "pages": 0,
            "uploaded_at": datetime.datetime.now(datetime.timezone.utc),
        }
        res = await docs_collection.insert_one(doc_record)
        doc_id = str(res.inserted_id)

    # Process and vectorize (supports PDF, DOCX, TXT, CSV, MD)
    try:
        chunks = process_pdf(file_path, filename=file.filename, doc_id=doc_id)
        create_vector_store(chunks)
        if docs_collection is not None and user_email and doc_id:
            try:
                await docs_collection.update_one(
                    {"_id": ObjectId(doc_id)},
                    {"$set": {"pages": len(chunks)}},
                )
            except Exception:
                pass
    except Exception as proc_err:
        # Cleanup orphan file on failure
        try:
            os.remove(file_path)
        except OSError:
            pass
        raise HTTPException(status_code=422, detail=f"Document processing failed: {str(proc_err)}")

    await record_user_usage(user_email or "guest", request_type="document")

    return {
        "message": "Document indexed successfully in Simha Docs",
        "doc_id": doc_id,
        "file_name": file.filename,
        "pages": len(chunks),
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

    cursor = docs_collection.find({"user_email": user_email}, sort=[("uploaded_at", -1)])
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
async def ask_pdf_question(request: ChatRequest, user: dict = Depends(get_current_user)):
    await require_document(request.doc_id, user)
    question = request.message or request.query
    if not question:
        raise HTTPException(status_code=400, detail="Question is required.")
    result = query_document_rag(question=question, doc_id=request.doc_id)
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
