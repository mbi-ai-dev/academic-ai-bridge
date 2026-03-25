from __future__ import annotations

import os
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from typing import Annotated, List, Optional

app = FastAPI(title="Academic AI Bridge")

# Upstream endpoint — override via ACADEMIC_BRIDGE_TARGET_URL
_DEFAULT_TARGET_URL = (
    "https://ca-backend-oeawai-prod.mangoisland-0cb63bf1.swedencentral.azurecontainerapps.io"
    "/api/v1/llm/chat"
)
TARGET_URL = os.getenv("ACADEMIC_BRIDGE_TARGET_URL", _DEFAULT_TARGET_URL)


class Message(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[Message]
    temperature: Optional[float] = 0.7


@app.post("/v1/chat/completions")
async def proxy_chat(
    request: ChatCompletionRequest,
    x_client_id: Annotated[str, Header(description="MBI/OEAW Client ID")],
    x_client_secret: Annotated[str, Header(description="MBI/OEAW Client Secret")],
):
    """Translate an OpenAI-compatible chat request to the MBI/OEAW university LLM API.

    The caller supplies their own university credentials via the
    ``X-Client-ID`` and ``X-Client-Secret`` request headers.  The bridge
    forwards them unchanged and maps the university response back to the
    OpenAI schema.
    """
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

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                TARGET_URL, headers=headers, json=payload, timeout=60.0
            )
            response.raise_for_status()
            uni_data = response.json()

            # Map university schema → OpenAI-compatible schema
            return {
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
        except httpx.HTTPStatusError as e:
            raise HTTPException(
                status_code=e.response.status_code,
                detail=f"University API error: {e.response.text}",
            )
        except Exception as e:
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
