# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Stream one public camera judgement during VLA inference."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

MODEL = "Qwen/Qwen3.6-27B"
PROMPT = (Path(__file__).parent / "prompts/inference_guard.txt").read_text(
    encoding="utf-8"
)
GRAMMAR = r"""
root ::= decision "\n" note
decision ::= "G" | "H"
note ::= [^\r\n]{1,72}
"""


@dataclass(frozen=True)
class Review:
    """One release decision and its public evidence."""

    permit: bool
    note: str


async def review_inference(
    base_url: str,
    image: str,
    context: dict,
    timeout: float,
    draft: Callable[[str], None],
) -> Review:
    """Read streamed observation text and validate the short decision."""
    body = {
        "model": MODEL,
        "temperature": 0,
        "stream": True,
        "max_tokens": 90,
        "grammar": GRAMMAR,
        "messages": [
            {"role": "system", "content": PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": json.dumps(context, ensure_ascii=False)},
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            },
        ],
    }
    text = ""
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(trust_env=False, timeout=None) as http,
    ):
        async with http.stream(
            "POST", f"{base_url.rstrip('/')}/chat/completions", json=body
        ) as stream:
            stream.raise_for_status()
            async for line in stream.aiter_lines():
                if not line.startswith("data: "):
                    continue
                if line == "data: [DONE]":
                    break
                message = json.loads(line[6:])
                if message.get("error"):
                    raise ValueError("Qwen returned a stream error")
                choices = message.get("choices")
                if choices:
                    text += choices[0]["delta"].get("content") or ""
                    note = text.partition("\n")[2].strip()
                    if note:
                        draft(note)
    code, delimiter, note = text.strip().partition("\n")
    if code not in {"G", "H"} or not delimiter or not note.strip():
        raise ValueError("Qwen did not return a decision followed by visible evidence")
    return Review(code == "G", note.strip())


async def analyze_order(base_url: str, context: dict, timeout: float) -> str:
    """Describe dependencies in the selected recipe without changing its commands."""
    prompt = (Path(__file__).parent / "prompts/order_plan.txt").read_text(
        encoding="utf-8"
    )
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(trust_env=False, timeout=None) as http,
    ):
        response = await http.post(
            f"{base_url.rstrip('/')}/chat/completions",
            json={
                "model": MODEL,
                "temperature": 0,
                "max_tokens": 180,
                "messages": [
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": json.dumps(context, ensure_ascii=False),
                    },
                ],
            },
        )
        response.raise_for_status()
        try:
            result = response.json()["choices"][0]
            note = result["message"]["content"].strip()
            if not note or result.get("finish_reason") == "length":
                raise ValueError("Qwen 计划说明为空或被截断")
            return note
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ValueError("Qwen 计划响应格式错误") from exc
