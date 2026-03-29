from __future__ import annotations

import json
import logging
import os
import time
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from typing import Annotated, List, Optional


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "msg": record.getMessage(),
        }
        if isinstance(record.args, dict):
            entry.update(record.args)
            record.args = None
        return json.dumps(entry)


_handler = logging.StreamHandler()
_handler.setFormatter(_JsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_handler])
log = logging.getLogger("academic_ai_bridge")

app = FastAPI(title="Academic AI Bridge")

# Upstream endpoint — override via ACADEMIC_BRIDGE_TARGET_URL
_DEFAULT_TARGET_URL = (
    "https://ca-backend-oeawai-prod.mangoisland-0cb63bf1.swedencentral.azurecontainerapps.io"
    "/api/v1/llm/chat"
)
TARGET_URL = os.getenv("ACADEMIC_BRIDGE_TARGET_URL", _DEFAULT_TARGET_URL)

# Optional bearer token gate — set ACADEMIC_BRIDGE_API_KEY to enable
API_KEY = os.getenv("ACADEMIC_BRIDGE_API_KEY", "")


class Message(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[Message]
    temperature: Optional[float] = 0.7


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def proxy_chat(
    request: ChatCompletionRequest,
    x_client_id: Annotated[str, Header(description="MBI/OEAW Client ID")],
    x_client_secret: Annotated[str, Header(description="MBI/OEAW Client Secret")],
    authorization: Annotated[Optional[str], Header(description="Bearer token")] = None,
):
    """Translate an OpenAI-compatible chat request to the MBI/OEAW university LLM API.

    The caller supplies their own university credentials via the
    ``X-Client-ID`` and ``X-Client-Secret`` request headers.  The bridge
    forwards them unchanged and maps the university response back to the
    OpenAI schema.
    """
    if API_KEY:
        token = authorization.removeprefix("Bearer ") if authorization else ""
        if token != API_KEY:
            raise HTTPException(
                status_code=401, detail="Invalid or missing bearer token"
            )

    headers = {
        "X-Client-ID": x_client_id,
        "X-Client-Secret": x_client_secret,
        "Content-Type": "application/json",
    }

    payload = {
        "model": request.model,
        "messages": [m.model_dump() for m in request.messages],
        "temperature": request.temperature,
    }

    t0 = time.monotonic()
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                TARGET_URL, headers=headers, json=payload, timeout=60.0
            )
            response.raise_for_status()
            uni_data = response.json()
            duration_ms = round((time.monotonic() - t0) * 1000)

            result = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": uni_data["data"]["content"],
                        },
                        "finish_reason": uni_data["data"].get("finishReason", "stop"),
                    }
                ],
                "usage": uni_data["data"].get("usage", {}),
            }
            log.info(
                "chat_request",
                {
                    "event": "chat_request",
                    "client_id": x_client_id,
                    "model": request.model,
                    "message_count": len(request.messages),
                    "finish_reason": uni_data["data"].get("finishReason", "stop"),
                    "usage": uni_data["data"].get("usage", {}),
                    "duration_ms": duration_ms,
                    "status": "ok",
                },
            )
            return result
        except httpx.HTTPStatusError as e:
            duration_ms = round((time.monotonic() - t0) * 1000)
            log.warning(
                "chat_request",
                {
                    "event": "chat_request",
                    "client_id": x_client_id,
                    "model": request.model,
                    "message_count": len(request.messages),
                    "duration_ms": duration_ms,
                    "status": "upstream_error",
                    "upstream_status_code": e.response.status_code,
                },
            )
            raise HTTPException(
                status_code=e.response.status_code,
                detail=f"University API error: {e.response.text}",
            )
        except Exception as e:
            duration_ms = round((time.monotonic() - t0) * 1000)
            log.error(
                "chat_request",
                {
                    "event": "chat_request",
                    "client_id": x_client_id,
                    "model": request.model,
                    "message_count": len(request.messages),
                    "duration_ms": duration_ms,
                    "status": "error",
                    "error": str(e),
                },
            )
            raise HTTPException(status_code=500, detail=str(e))


def run() -> None:
    import uvicorn

    uvicorn.run(
        "academic_ai_bridge.main:app",
        host="0.0.0.0",
        port=5001,
        reload=False,
    )


if __name__ == "__main__":
    run()
