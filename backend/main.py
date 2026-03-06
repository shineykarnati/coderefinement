from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.requests import Request
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
import os
import httpx
import json

app = FastAPI(title="AI Code Reviewer", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
app.mount("/static", StaticFiles(directory="../frontend/static"), name="static")
templates = Jinja2Templates(directory="../frontend/templates")

# ─── Models ───────────────────────────────────────────────────────────────────

class CodeReviewRequest(BaseModel):
    code: str
    language: str = "auto"
    provider: str = "groq"          # groq | gemini | huggingface | openai
    review_type: list[str] = ["bugs", "performance", "security", "best_practices"]
    api_key: Optional[str] = None   # passed from frontend; never stored

class CodeReviewResponse(BaseModel):
    issues: list[dict]
    optimized_code: str
    summary: str
    score: int
    provider_used: str

# ─── Prompt builder ───────────────────────────────────────────────────────────

def build_prompt(code: str, language: str, review_types: list[str]) -> str:
    checks = ", ".join(review_types)
    return f"""You are an expert code reviewer. Analyze the following {language} code for: {checks}.

Return ONLY valid JSON with this exact structure:
{{
  "issues": [
    {{
      "type": "bug|performance|security|best_practice",
      "severity": "critical|high|medium|low",
      "line": <line number or null>,
      "title": "short title",
      "description": "detailed explanation",
      "fix": "how to fix this"
    }}
  ],
  "optimized_code": "the full rewritten/improved code here",
  "summary": "2-3 sentence overall summary",
  "score": <integer 0-100 representing code quality>
}}

CODE TO REVIEW:
```{language}
{code}
```

Respond with ONLY the JSON object. No markdown, no explanation outside the JSON."""

# ─── Provider calls ───────────────────────────────────────────────────────────

async def call_groq(prompt: str, api_key: str) -> str:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": "llama3-70b-8192",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 4096,
    }
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def call_gemini(prompt: str, api_key: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096}
    }
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, json=payload)
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]


async def call_huggingface(prompt: str, api_key: str) -> str:
    url = "https://router.huggingface.co/hf-inference/models/mistralai/Mistral-7B-Instruct-v0.3/v1/chat/completions"
    headers = {"Authorization": f"Bearer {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}", "Content-Type": "application/json"}
    payload = {
        "model": "mistralai/Mistral-7B-Instruct-v0.3",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 2048,
        "temperature": 0.2
    }
    async with httpx.AsyncClient(timeout=90) as client:
        r = await client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def call_openai_compatible(prompt: str, api_key: str, base_url: str, model: str) -> str:
    url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 4096,
    }
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


def parse_llm_response(raw: str) -> dict:
    """Robustly extract JSON from LLM output."""
    raw = raw.strip()
    # Strip markdown fences if present
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()
    return json.loads(raw)


# ─── Routes ───────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/review", response_model=CodeReviewResponse)
async def review_code(req: CodeReviewRequest):
    if not req.code.strip():
        raise HTTPException(status_code=400, detail="Code cannot be empty")

    api_key = req.api_key or os.getenv(f"{req.provider.upper()}_API_KEY", "")
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail=f"No API key provided. Pass it in the request or set {req.provider.upper()}_API_KEY env var."
        )

    prompt = build_prompt(req.code, req.language, req.review_type)

    try:
        if req.provider == "groq":
            raw = await call_groq(prompt, api_key)
        elif req.provider == "gemini":
            raw = await call_gemini(prompt, api_key)
        elif req.provider == "huggingface":
            raw = await call_huggingface(prompt, api_key)
        else:
            raise HTTPException(status_code=400, detail=f"Unknown provider: {req.provider}")

        parsed = parse_llm_response(raw)

        return CodeReviewResponse(
            issues=parsed.get("issues", []),
            optimized_code=parsed.get("optimized_code", req.code),
            summary=parsed.get("summary", "Review complete."),
            score=int(parsed.get("score", 50)),
            provider_used=req.provider,
        )

    except json.JSONDecodeError as e:
        raise HTTPException(status_code=500, detail=f"LLM returned invalid JSON: {e}")
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=e.response.status_code, detail=f"Provider error: {e.response.text}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/health")
async def health():
    return {"status": "ok", "version": "1.0.0"}
