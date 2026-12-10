"""Google Gemini REST API client with model fallback chain and retries."""

import json
import time
from typing import Any, Dict, List, Optional

import requests

from common.config import is_valid_secret
from common.http import sanitize_error

DEFAULT_GEMINI_MODELS: List[str] = [
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
]


def _extract_response_text(data: Dict[str, Any]) -> str:
    candidates = data.get("candidates", [])
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    texts = [p.get("text", "") for p in parts if not p.get("thought") and "text" in p]
    return "\n".join(texts).strip()


def call_gemini(
    prompt: str,
    api_key: str,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    thinking_budget: int = 0,
    response_mime_type: Optional[str] = None,
    timeout: int = 30,
    models: Optional[List[str]] = None,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """Call Gemini generateContent across fallback models and return raw text."""
    if not is_valid_secret(api_key):
        return None

    client = session or requests
    model_chain = models or DEFAULT_GEMINI_MODELS

    for model_name in model_chain:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        gen_cfg: Dict[str, Any] = {
            "maxOutputTokens": max_tokens,
            "temperature": temperature,
        }
        if response_mime_type:
            gen_cfg["responseMimeType"] = response_mime_type
        if "flash-lite" not in model_name:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": thinking_budget}

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }

        for attempt in range(1, 3):
            try:
                resp = client.post(
                    url,
                    headers={"x-goog-api-key": api_key.strip()},
                    json=payload,
                    timeout=timeout,
                )
                if resp.status_code == 429:
                    print(f"⏳ [{model_name}] 무료 쿼터 도달(429) -> 다음 모델로 자동 전환...")
                    break
                if resp.status_code == 503 and attempt < 2:
                    time.sleep(3)
                    continue
                resp.raise_for_status()
                text = _extract_response_text(resp.json())
                if text:
                    return text
                break
            except Exception as e:
                if attempt < 2:
                    time.sleep(2)
                    continue
                print(
                    f"⚠️ [{model_name}] Gemini 호출 실패 ({e.__class__.__name__}: "
                    f"{sanitize_error(e, secrets=[api_key])})"
                )
    return None


def call_gemini_json(
    prompt: str,
    api_key: str,
    max_tokens: int = 2048,
    temperature: float = 0.1,
    thinking_budget: int = 0,
    timeout: int = 60,
    models: Optional[List[str]] = None,
    session: Optional[requests.Session] = None,
) -> Optional[Any]:
    """Call Gemini requesting JSON output and parse with model fallback on invalid JSON."""
    if not is_valid_secret(api_key):
        print("❌ GEMINI_API_KEY가 설정되지 않았습니다.")
        return None

    client = session or requests
    model_chain = models or DEFAULT_GEMINI_MODELS

    for model_name in model_chain:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        gen_cfg: Dict[str, Any] = {
            "maxOutputTokens": max_tokens,
            "temperature": temperature,
            "responseMimeType": "application/json",
        }
        if "flash-lite" not in model_name:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": thinking_budget}

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }

        for attempt in range(1, 3):
            try:
                resp = client.post(
                    url,
                    headers={"x-goog-api-key": api_key.strip()},
                    json=payload,
                    timeout=timeout,
                )
                if resp.status_code == 429:
                    print(f"⏳ [{model_name}] 무료 쿼터 도달(429) -> 다음 모델로 자동 전환...")
                    break
                if resp.status_code == 503 and attempt < 2:
                    time.sleep(3)
                    continue
                resp.raise_for_status()
                raw_text = _extract_response_text(resp.json())
                if not raw_text:
                    break
                return json.loads(raw_text)
            except Exception as e:
                if attempt < 2:
                    time.sleep(2)
                    continue
                print(
                    f"⚠️ [{model_name}] Gemini JSON 호출 실패 ({e.__class__.__name__}: "
                    f"{sanitize_error(e, secrets=[api_key])})"
                )
    return None
