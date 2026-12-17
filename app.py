import os
import re
import json
import io
import time
import logging
import unicodedata
import uuid
import shutil
import asyncio
import subprocess
import sys
import threading
import wave
import zipfile
from collections import deque
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np

import gradio as gr
from groq import BadRequestError, Groq, RateLimitError
import edge_tts

BG_WEB_DIR = Path(__file__).resolve().parent / "Bg_web"
BG_WEB_INDEX_URL = f"/gradio_api/file={quote((BG_WEB_DIR / 'index.html').as_posix(), safe='/:')}"

AUTO_MULTI_VOICE = "🎭 អូតូ បែងចែកតួអង្គស្វ័យប្រវត្តិ (Auto Multi-Voice AI)"
MALE_SINGLE_VOICE = "សម្លេងប្រុសតែមួយ (Piseth Only)"
FEMALE_SINGLE_VOICE = "សម្លេងស្រីតែមួយ (Sreymom Only)"
REFERENCE_STYLE_VOICE = "🎬 ស្ទីលសម្លេងពីវីដេអូយោង (Video Reference Style)"
OPENVOICE_CLONE_VOICE = "🎙️ OpenVoice Clone - សម្លេង clone ពីវីដេអូ"
OPENVOICE_SOURCE_COMMIT = "74a1d147b17a8c3092dd5430504bd83ef6c7eb23"
OPENVOICE_MODEL_REPO = "myshell-ai/OpenVoiceV2"
OPENVOICE_MODEL_REVISION = "fd981100305a0e4291f93a9ad169c6d9f7bed54a"
OPENVOICE_SOURCE_LOCK = threading.Lock()

CHARACTER_VOICE_PROFILES = {
    "[NARRATOR]": {
        "voice": "km-KH-PisethNeural",
        "rate_offset": -8,
        "pitch_offset": -6,
        "volume_offset": 0,
    },
    "[MALE_ADULT]": {
        "voice": "km-KH-PisethNeural",
        "rate_offset": 0,
        "pitch_offset": 0,
        "volume_offset": 0,
    },
    "[FEMALE_ADULT]": {
        "voice": "km-KH-SreymomNeural",
        "rate_offset": 0,
        "pitch_offset": 0,
        "volume_offset": 0,
    },
    "[MALE_ELDERLY]": {
        "voice": "km-KH-PisethNeural",
        "rate_offset": -15,
        "pitch_offset": -10,
        "volume_offset": 0,
    },
    "[FEMALE_ELDERLY]": {
        "voice": "km-KH-SreymomNeural",
        "rate_offset": -14,
        "pitch_offset": -8,
        "volume_offset": 0,
    },
    "[CHILD]": {
        "voice": "km-KH-SreymomNeural",
        "rate_offset": 6,
        "pitch_offset": 14,
        "volume_offset": 0,
    },
    "[GHOST]": {
        "voice": "km-KH-SreymomNeural",
        "rate_offset": -24,
        "pitch_offset": -16,
        "volume_offset": 0,
        "ffmpeg_fx": "aecho=0.8:0.88:60|120:0.4|0.3,afade=t=in:st=0:d=0.6",
    },
    "[THOUGHT]": {
        "voice": "km-KH-PisethNeural",
        "rate_offset": -8,
        "pitch_offset": -4,
        "volume_offset": 0,
        "ffmpeg_fx": "aecho=0.8:0.7:40:0.25,highpass=f=200,lowpass=f=3500",
    },
}

_ROLE_NAMES = "|".join(tag[1:-1] for tag in CHARACTER_VOICE_PROFILES)
ROLE_TAG_PREFIX_RE = re.compile(
    rf"^[ \t]*\[({_ROLE_NAMES})\][ \t]*", re.IGNORECASE
)
ROLE_TAG_LINE_RE = re.compile(
    rf"^[ \t]*\[(?:{_ROLE_NAMES})\][ \t]*(?:\r?\n)?",
    re.IGNORECASE | re.MULTILINE,
)

CHARACTER_TAGGING_INSTRUCTIONS = """Character tagging rules:
- Analyze the whole dialogue/story context and keep each character's role consistent across related subtitle IDs.
- Prefix EVERY translated subtitle text with exactly one uppercase role tag, after its [ID] when an ID is present.
- Use only these tags:
  [NARRATOR]: default storytelling, narration, or scene description.
  [MALE_ADULT]: standard adult male character.
  [FEMALE_ADULT]: standard adult female character.
  [MALE_ELDERLY]: old man, grandfather, or wise elder.
  [FEMALE_ELDERLY]: old woman or grandmother.
  [CHILD]: young boy or girl.
  [GHOST]: mysterious entity, spirit, monster, or eerie whispering/distant voice.
  [THOUGHT]: internal monologue or flashback voice.
- When the speaker is unclear, use [NARRATOR]. Do not invent extra roles or speaker names.
- Keep the role tag in the text even when refining an already tagged subtitle.
Example: [FEMALE_ELDERLY] ចៅអើយ យប់ជ្រៅហើយ កុំចេញទៅក្រៅឱ្យសោះណា។"""


def split_character_role(text):
    """Return a normalized supported role and the dialogue without its prefix."""
    match = ROLE_TAG_PREFIX_RE.match(text)
    if not match:
        return "[NARRATOR]", text
    return f"[{match.group(1).upper()}]", text[match.end():]


def ensure_character_role_tag(text):
    role, dialogue = split_character_role(text)
    dialogue = dialogue.strip()
    return f"{role} {dialogue}" if dialogue else role


def strip_character_role(text):
    return ROLE_TAG_PREFIX_RE.sub("", text, count=1)


def strip_role_tags_from_srt(srt_content):
    # Also remove a newline left behind when wrapping put a tag on its own line.
    return ROLE_TAG_LINE_RE.sub("", srt_content)


def get_groq_client():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("សូមកំណត់ GROQ_API_KEY នៅក្នុង Environment Variables របស់ Render")
    return Groq(api_key=api_key, max_retries=0)


def get_gemini_api_key():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "សូមកំណត់ GEMINI_API_KEY ក្នុង Environment Variables/Secrets "
            "ដើម្បីឱ្យ Google AI Studio កែសម្រួល Script"
        )
    return api_key


def get_gemini_fallback_models(api_key, current_model):
    request = Request(
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        headers={"x-goog-api-key": api_key},
        method="GET",
    )
    try:
        with urlopen(request, timeout=30) as response:
            model_response = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise RuntimeError(
            f"មិនអាចស្វែងរកម៉ូដែល Gemini ជំនួសបានទេ (HTTP {error.code})"
        ) from error
    except URLError as error:
        raise RuntimeError(
            f"មិនអាចភ្ជាប់ទៅ Google Gemini ដើម្បីស្វែងរកម៉ូដែលជំនួសបានទេ៖ "
            f"{error.reason}"
        ) from error

    if not isinstance(model_response, dict):
        raise RuntimeError("Google Gemini បានផ្ញើបញ្ជីម៉ូដែលមិនត្រឹមត្រូវ")
    models = model_response.get("models", [])
    if not isinstance(models, list):
        raise RuntimeError("Google Gemini បានផ្ញើបញ្ជីម៉ូដែលមិនត្រឹមត្រូវ")

    if current_model.startswith("models/"):
        current_model = current_model[len("models/"):]
    fallback_models = []
    for model in models:
        if not isinstance(model, dict):
            continue
        name = model.get("name", "")
        methods = model.get("supportedGenerationMethods", [])
        model_id = name[len("models/"):] if isinstance(name, str) else ""
        if (
            isinstance(name, str)
            and name.startswith("models/")
            and model_id != current_model
            and "flash" in name.lower()
            and isinstance(methods, list)
            and "generateContent" in methods
        ):
            fallback_models.append(model_id)

    fallback_models.sort(
        key=lambda name: (
            "flash-lite" not in name.lower(),
            "preview" in name.lower() or "exp" in name.lower(),
        )
    )
    return fallback_models


class _GeminiResponseError(ValueError):
    def __init__(self, message, partial_texts=None, missing_ids=None):
        super().__init__(message)
        self.partial_texts = partial_texts or {}
        self.missing_ids = set(missing_ids or ())


def _parse_gemini_batch_response(api_response, expected_ids):
    candidates = api_response.get("candidates") if isinstance(api_response, dict) else None
    if not isinstance(candidates, list) or not candidates:
        raise _GeminiResponseError("Gemini did not return a candidate")

    candidate = candidates[0]
    if not isinstance(candidate, dict):
        raise _GeminiResponseError("Gemini returned an invalid candidate")
    content = candidate.get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else []
    response_text = "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, dict)
        and not part.get("thought")
        and isinstance(part.get("text"), str)
    )
    try:
        result = json.loads(response_text)
    except json.JSONDecodeError:
        result = None
        decoder = json.JSONDecoder()
        for index, character in enumerate(response_text):
            if character != "{":
                continue
            try:
                candidate, _ = decoder.raw_decode(response_text, index)
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict) and isinstance(candidate.get("subtitles"), list):
                result = candidate
                break

    subtitles = result.get("subtitles") if isinstance(result, dict) else None
    if not isinstance(subtitles, list):
        raise _GeminiResponseError("Gemini returned invalid JSON or no subtitles list")

    refined_texts = {}
    for item in subtitles:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), int)
            or isinstance(item.get("id"), bool)
            or not isinstance(item.get("text"), str)
            or item["id"] not in expected_ids
            or item["id"] in refined_texts
            or not item["text"].strip()
        ):
            raise _GeminiResponseError("Gemini returned an invalid or duplicate subtitle ID")
        normalized_text = " ".join(item["text"].split())
        refined_texts[item["id"]] = ensure_character_role_tag(normalized_text)

    missing_ids = expected_ids - refined_texts.keys()
    if missing_ids:
        missing_ids_text = ", ".join(str(item) for item in sorted(missing_ids))
        raise _GeminiResponseError(
            f"Gemini omitted subtitle IDs: {missing_ids_text}",
            partial_texts=refined_texts,
            missing_ids=missing_ids,
        )
    return refined_texts


def refine_srt_with_gemini(srt_content, batch_size=30):
    api_key = get_gemini_api_key()
    if batch_size < 1:
        raise ValueError("batch_size ត្រូវតែធំជាងសូន្យ")

    blocks = re.split(r"\r?\n\s*\r?\n", srt_content.strip())
    parsed_blocks = []
    for block in blocks:
        lines = block.splitlines()
        if (
            len(lines) < 3
            or not re.fullmatch(r"\d+", lines[0].strip())
            or not re.fullmatch(
                r"\d{2}:\d{2}:\d{2},\d{3}\s*-->\s*"
                r"\d{2}:\d{2}:\d{2},\d{3}",
                lines[1].strip(),
            )
        ):
            raise ValueError("អត្ថបទ SRT មិនមានទម្រង់ត្រឹមត្រូវសម្រាប់កែសម្រួលទេ")
        text = " ".join(line.strip() for line in lines[2:]).strip()
        if not text:
            raise ValueError(f"អត្ថបទសម្រាប់ subtitle លេខ {lines[0]} ទទេ")
        parsed_blocks.append(
            {
                "id": int(lines[0]),
                "header": "\n".join(lines[:2]),
                "text": text,
            }
        )

    if not parsed_blocks:
        raise ValueError("មិនមាន subtitle សម្រាប់កែសម្រួលទេ")
    ids = [block["id"] for block in parsed_blocks]
    if len(ids) != len(set(ids)):
        raise ValueError("អត្ថបទ SRT មានលេខ subtitle ស្ទួន")

    refined_texts = {}
    primary_model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    if primary_model.startswith("models/"):
        primary_model = primary_model[len("models/"):]
    fallback_models = None
    pending_batches = deque(
        (
            parsed_blocks[offset:offset + batch_size],
            offset // batch_size + 1,
            0,
        )
        for offset in range(0, len(parsed_blocks), batch_size)
    )
    max_response_retries = 2
    while pending_batches:
        batch, batch_number, response_retry = pending_batches.popleft()
        prompt = (
            "កែសម្រួល script dubbing ខ្មែរខាងក្រោមឱ្យមានរសជាតិ "
            "អារម្មណ៍ និងស្តាប់ជក់ចិត្ត ជាភាសាខ្មែរធម្មជាតិ។ "
            "រក្សាអត្ថន័យ ព័ត៌មាន សាច់រឿង និងចេតនាដើមឱ្យត្រឹមត្រូវ "
            "កុំបន្ថែមព្រឹត្តិការណ៍ ឬព័ត៌មានថ្មី។ "
            "ធ្វើឱ្យឃ្លាខ្លី សមនឹងពេលវេលា subtitle និងងាយស្រួលនិយាយ។ "
            "ត្រូវត្រឡប់ subtitle មួយសម្រាប់ ID នីមួយៗក្នុង input "
            "ដោយរក្សា ID ដើមឱ្យត្រឹមត្រូវ មិនបន្ថែម ឬលុប ID ទេ។ "
            "ត្រឡប់តែ JSON តាមទម្រង់ "
            '{"subtitles":[{"id":1,"text":"[NARRATOR] អត្ថបទដែលបានកែ"}]} ។\n'
            + CHARACTER_TAGGING_INSTRUCTIONS
            + "\nScript:\n"
            + json.dumps(
                [{"id": item["id"], "text": item["text"]} for item in batch],
                ensure_ascii=False,
            )
        )
        request_data = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.2,
                    "responseMimeType": "application/json",
                    "responseSchema": {
                        "type": "OBJECT",
                        "properties": {
                            "subtitles": {
                                "type": "ARRAY",
                                "items": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "id": {"type": "INTEGER"},
                                        "text": {"type": "STRING"},
                                    },
                                    "required": ["id", "text"],
                                },
                            }
                        },
                        "required": ["subtitles"],
                    },
                },
            }
        ).encode("utf-8")
        model_names = [primary_model]
        api_response = None
        for model_index, model_name in enumerate(model_names):
            endpoint = (
                "https://generativelanguage.googleapis.com/v1beta/"
                f"models/{model_name}:generateContent"
            )
            request = Request(
                endpoint,
                data=request_data,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            for attempt in range(4):
                try:
                    with urlopen(request, timeout=90) as response:
                        api_response = json.loads(response.read().decode("utf-8"))
                    break
                except HTTPError as error:
                    try:
                        error_response = json.loads(error.read().decode("utf-8"))
                        detail = error_response.get("error", {}).get("message", "")
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        detail = ""

                    if error.code in {429, 500, 502, 503, 504} and attempt < 3:
                        retry_after = (
                            error.headers.get("Retry-After") if error.headers else None
                        )
                        try:
                            delay = min(max(float(retry_after), 1), 30)
                        except (TypeError, ValueError):
                            delay = 2 ** (attempt + 1)
                        logging.warning(
                            "Gemini model %s returned HTTP %s; retrying in %s seconds "
                            "(retry %s of 3)",
                            model_name,
                            error.code,
                            delay,
                            attempt + 1,
                        )
                        time.sleep(delay)
                        continue

                    if error.code == 503:
                        if model_index == 0:
                            if fallback_models is None:
                                fallback_models = get_gemini_fallback_models(
                                    api_key, primary_model
                                )
                            model_names.extend(fallback_models)
                        if model_index + 1 < len(model_names):
                            logging.warning(
                                "Gemini model %s remained unavailable; trying another "
                                "available Flash model",
                                model_name,
                            )
                            break

                    message = detail or error.reason
                    raise RuntimeError(
                        f"Google Gemini API មានបញ្ហា (HTTP {error.code}): {message}"
                    ) from error
                except (URLError, TimeoutError) as error:
                    if attempt < 3:
                        delay = 2 ** (attempt + 1)
                        logging.warning(
                            "Gemini model %s request failed; retrying in %s seconds "
                            "(retry %s of 3): %s",
                            model_name,
                            delay,
                            attempt + 1,
                            error,
                        )
                        time.sleep(delay)
                        continue
                    reason = getattr(error, "reason", error)
                    raise RuntimeError(
                        f"មិនអាចភ្ជាប់ទៅ Google Gemini API បានទេ៖ {reason}"
                    ) from error
                except json.JSONDecodeError as error:
                    if attempt < 3:
                        delay = 2 ** (attempt + 1)
                        logging.warning(
                            "Gemini model %s returned invalid JSON; retrying in %s seconds "
                            "(retry %s of 3)",
                            model_name,
                            delay,
                            attempt + 1,
                        )
                        time.sleep(delay)
                        continue
                    raise RuntimeError(
                        f"Google Gemini បានផ្ញើ JSON មិនត្រឹមត្រូវសម្រាប់ batch "
                        f"{batch_number}"
                    ) from error

            if api_response is not None:
                break

        if api_response is None:
            raise RuntimeError(
                f"Google Gemini មិនបានផ្តល់លទ្ធផលសម្រាប់ batch {batch_number}"
            )
        try:
            batch_texts = _parse_gemini_batch_response(
                api_response, {item["id"] for item in batch}
            )
        except _GeminiResponseError as error:
            if error.missing_ids:
                refined_texts.update(error.partial_texts)
                batch = [item for item in batch if item["id"] in error.missing_ids]
                if response_retry < max_response_retries:
                    pending_batches.appendleft((batch, batch_number, response_retry + 1))
                    logging.warning(
                        "Gemini omitted IDs from batch %s; retrying only missing "
                        "subtitles (%s of %s): %s",
                        batch_number,
                        response_retry + 1,
                        max_response_retries,
                        ", ".join(str(item) for item in sorted(error.missing_ids)),
                    )
                    continue
            if len(batch) > 1:
                midpoint = len(batch) // 2
                pending_batches.appendleft((batch[midpoint:], batch_number, 0))
                pending_batches.appendleft((batch[:midpoint], batch_number, 0))
                logging.warning(
                    "Gemini response for batch %s was invalid; splitting %s subtitles "
                    "and retrying: %s",
                    batch_number,
                    len(batch),
                    error,
                )
                continue
            if response_retry < max_response_retries:
                pending_batches.appendleft((batch, batch_number, response_retry + 1))
                logging.warning(
                    "Gemini returned an invalid response for subtitle ID %s; "
                    "retrying (%s of %s): %s",
                    batch[0]["id"],
                    response_retry + 1,
                    max_response_retries,
                    error,
                )
                continue
            raise RuntimeError(
                f"Gemini មិនអាចកែ subtitle ID {batch[0]['id']} បានត្រឹមត្រូវ "
                f"បន្ទាប់ពីសាកម្ដងទៀត៖ {error}"
            ) from error

        if any(subtitle_id in refined_texts for subtitle_id in batch_texts):
            raise RuntimeError(
                f"លទ្ធផលកែ Script ពី Gemini ក្នុង batch {batch_number} មាន ID ស្ទួន"
            )
        refined_texts.update(batch_texts)

    return "\n\n".join(
        f"{block['header']}\n{refined_texts[block['id']]}"
        for block in parsed_blocks
    )


def format_srt_time(seconds):
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis == 1000:
        secs += 1
        millis = 0
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_srt_time(time_str):
    h, m, s_ms = time_str.strip().split(":")
    s, ms = s_ms.split(",")
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms)


def parse_srt_text(srt_content):
    blocks = re.split(r"\n\s*\n", srt_content.strip())
    segments = []
    for block in blocks:
        lines = block.strip().split("\n")
        if len(lines) >= 3:
            time_match = re.match(
                r"(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})",
                lines[1].strip(),
            )
            if time_match:
                start_ms = parse_srt_time(time_match.group(1))
                end_ms = parse_srt_time(time_match.group(2))
                text = " ".join(lines[2:]).strip()
                segments.append({"start_ms": start_ms, "end_ms": end_ms, "text": text})
    return segments


def get_video_dimensions(video_path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=s=x:p=0",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    match = re.fullmatch(r"(\d+)x(\d+)", result.stdout.strip())
    if not match:
        raise ValueError(f"មិនអាចអានទំហំវីដេអូបាន៖ {video_path}")
    return int(match.group(1)), int(match.group(2))


def get_subtitle_layout(width, height):
    if width <= 0 or height <= 0:
        raise ValueError("ទំហំវីដេអូត្រូវតែធំជាងសូន្យ")

    font_size = max(18, min(round(height * 0.032), round(width * 0.06)))
    horizontal_margin = max(12, round(width * 0.05))
    vertical_margin = max(12, round(height * 0.04))
    max_line_length = max(
        12,
        min(
            48,
            int((width - 2 * horizontal_margin) / (font_size * 0.72)),
        ),
    )
    return {
        "font_size": font_size,
        "outline": max(1, round(font_size * 0.035)),
        "horizontal_margin": horizontal_margin,
        "vertical_margin": vertical_margin,
        "max_line_length": max_line_length,
    }


def wrap_subtitle_text(text, max_line_length=32):
    if max_line_length < 1:
        raise ValueError("max_line_length ត្រូវតែធំជាងសូន្យ")

    normalized_text = " ".join(text.split())
    clusters = []
    for char in normalized_text:
        if clusters and (
            unicodedata.category(char).startswith("M")
            or clusters[-1].endswith("\u17d2")
        ):
            clusters[-1] += char
        else:
            clusters.append(char)

    lines = []
    start = 0
    while start < len(clusters):
        end = min(start + max_line_length, len(clusters))
        if end < len(clusters):
            spaces = [
                index for index in range(start, end) if clusters[index] == " "
            ]
            if spaces:
                end = spaces[-1]

        line = "".join(clusters[start:end]).strip()
        if line:
            lines.append(line)
        start = end
        while start < len(clusters) and clusters[start] == " ":
            start += 1

    return "\n".join(lines)


def format_ass_time(milliseconds):
    total_centiseconds = max(0, milliseconds) // 10
    hours, remainder = divmod(total_centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    seconds, centiseconds = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centiseconds:02d}"


def escape_ass_text(text):
    escaped = text.replace("\\", "\\\\").replace("{", r"\{").replace("}", r"\}")
    escaped = escaped.replace("\r\n", "\n").replace("\r", "\n")
    return escaped.replace("\n", r"\N")


def build_ass_subtitles(segments, width, height):
    layout = get_subtitle_layout(width, height)
    margin = layout["horizontal_margin"]
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "",
        "[V4+ Styles]",
        (
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,"
            "OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,"
            "ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
            "MarginL,MarginR,MarginV,Encoding"
        ),
        (
            "Style: Default,Noto Sans Khmer,{font_size},&H00FFFFFF,&H000000FF,"
            "&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{outline},0,2,"
            "{margin},{margin},{vertical_margin},1"
        ).format(
            font_size=layout["font_size"],
            outline=layout["outline"],
            margin=margin,
            vertical_margin=layout["vertical_margin"],
        ),
        "",
        "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]

    for segment in segments:
        text = wrap_subtitle_text(
            strip_character_role(segment["text"]), layout["max_line_length"]
        )
        lines.append(
            "Dialogue: 0,{start},{end},Default,,0,0,0,,{text}".format(
                start=format_ass_time(segment["start_ms"]),
                end=format_ass_time(segment["end_ms"]),
                text=escape_ass_text(text),
            )
        )

    return "\n".join(lines) + "\n"


def escape_filter_path(path):
    normalized_path = os.path.abspath(path).replace("\\", "/")
    escaped_path = normalized_path.replace(":", r"\:").replace("'", r"\'")
    return f"'{escaped_path}'"


class TranslationChunkError(ValueError):
    pass


def _parse_translated_lines(output_text, chunk):
    expected_ids = {item["id"] for item in chunk}
    translations = {}
    current_id = None

    def save_current():
        if current_id is not None:
            text = " ".join(translations[current_id]).strip()
            if not text:
                raise TranslationChunkError(
                    f"លទ្ធផលបកប្រែសម្រាប់ ID {current_id} ទទេ"
                )
            translations[current_id] = ensure_character_role_tag(text)

    for line in output_text.splitlines():
        line = line.strip()
        if not line:
            continue

        match = re.match(r"^\[(\d+)\]\s*(.*)$", line)
        if match:
            save_current()
            current_id = int(match.group(1))
            if current_id not in expected_ids:
                raise TranslationChunkError(
                    f"លទ្ធផលមាន ID មិនបានស្នើ៖ {current_id}"
                )
            if current_id in translations:
                raise TranslationChunkError(f"លទ្ធផលមាន ID ស្ទួន៖ {current_id}")
            translations[current_id] = [match.group(2).strip()]
        elif current_id is None:
            raise TranslationChunkError("លទ្ធផលមានអត្ថបទក្រៅពីបន្ទាត់ [ID]")
        else:
            translations[current_id].append(line)

    save_current()
    if set(translations) != expected_ids:
        missing_ids = sorted(expected_ids - set(translations))
        raise TranslationChunkError(
            f"លទ្ធផលខ្វះ ID៖ {', '.join(str(item) for item in missing_ids)}"
        )
    return translations


def _split_and_translate(client, chunk):
    midpoint = len(chunk) // 2
    translations = translate_chunk_text_format(client, chunk[:midpoint])
    translations.update(translate_chunk_text_format(client, chunk[midpoint:]))
    return translations


def translate_chunk_text_format(client, chunk):
    joined_text = "\n".join(
        f"[{item['id']}] {item['text'].replace(chr(10), ' ').replace(chr(13), ' ').strip()}"
        for item in chunk
    )
    prompt = f"""ចូរបកប្រែអត្ថបទខាងក្រោមទៅជាភាសាខ្មែរសម្រាប់ការបញ្ចូលសម្លេងវីដេអូ (Dubbing)។
បន្ទាត់នីមួយៗអាចជាផ្នែកនៃប្រយោគតែមួយ មិនមែនជាប្រយោគពេញលេញទេ។ សូមអានបន្ទាត់ទាំងអស់ជាបរិបទសន្ទនាបន្តគ្នា មុននឹងបកប្រែ។
លក្ខខណ្ឌ៖
- រក្សា [ID] នៅដើមបន្ទាត់នីមួយៗឱ្យដូចដើម ហើយដាក់ [ROLE_TAG] បន្តភ្លាមពី [ID]។
- បកប្រែតាមន័យរួម និងបរិបទជុំវិញ កុំបកប្រែឃ្លាខ្លីៗដាច់ពីគ្នាតាមពាក្យ។
- បើប្រយោគបន្តកាត់ឆ្លង ID សូមរក្សាអត្ថន័យឱ្យត្រូវ និងចែកអត្ថបទខ្មែរតាម ID ដើម។
- ប្រើភាសាខ្មែរធម្មជាតិ សមស្របនឹងសន្ទនា មិនសរសេរដូចការបកប្រែជាពាក្យ។
- រក្សាអារម្មណ៍របស់វាគ្មិន៖ សំណើច អសើច សោកា សម្រាក ស្រឡាញ់ បន្ទាន់ ក្រៀមក្រំ ឬគួរអោយរំភើប។
- គ្រប់ការនិយាយត្រូវមានទម្រង់ដកដង្ហើម ឃ្លាដកឈប់ និងកម្រិតកម្លាំងសំឡេងធម្មជាតិ។ កុំចម្លងអារម្មណ៍មួយរាល់អន្ទាក់។
- កំណត់ប្រវែងឃ្លាឱ្យគ្រប់នឹង subtitle និងជៀសវៀងអត្ថបទវែងពេក ដោយមិនបាត់ន័យ។
- ឆ្លើយតែបន្ទាត់ទម្រង់ [ID] [ROLE_TAG] អត្ថបទខ្មែរ ប៉ុណ្ណោះ។ កុំបន្ថែមការពន្យល់។

{CHARACTER_TAGGING_INSTRUCTIONS}

អត្ថបទដើម៖
{joined_text}"""

    for attempt in range(3):
        try:
            completion = client.chat.completions.create(
                model="openai/gpt-oss-120b",
                messages=[
                    {
                        "role": "system",
                        "content": "You are a professional video dubbing translator into Khmer.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.45,
                max_tokens=4096,
            )
            break
        except RateLimitError:
            if attempt == 2:
                raise
            time.sleep(20 * (2 ** attempt))
        except BadRequestError as error:
            message = str(error).lower()
            is_token_limit = any(
                marker in message
                for marker in (
                    "context length",
                    "context window",
                    "maximum context",
                    "too many tokens",
                    "token limit",
                    "tokens exceed",
                    "token count",
                    "prompt is too long",
                    "input is too long",
                    "request too large",
                    "tokens per minute",
                    "tokens per request",
                )
            )
            if len(chunk) > 1 and is_token_limit:
                return _split_and_translate(client, chunk)
            raise

    choice = completion.choices[0]
    if choice.finish_reason == "length":
        if len(chunk) > 1:
            return _split_and_translate(client, chunk)
        raise TranslationChunkError(
            f"លទ្ធផលសម្រាប់ ID {chunk[0]['id']} លើសកម្រិត token"
        )

    output_text = choice.message.content
    if not output_text:
        raise TranslationChunkError("Groq បានត្រឡប់លទ្ធផលបកប្រែទទេ")
    try:
        return _parse_translated_lines(output_text, chunk)
    except TranslationChunkError:
        if len(chunk) > 1:
            return _split_and_translate(client, chunk)
        raise


def translate_in_batches(segments_data, batch_size=30):
    if batch_size < 1:
        raise ValueError("batch_size ត្រូវតែធំជាងសូន្យ")

    client = get_groq_client()
    translated_all = []
    translated_batch_count = 0

    for i in range(0, len(segments_data), batch_size):
        batch = segments_data[i:i + batch_size]
        translatable = [item for item in batch if item["text"].strip()]
        if translatable:
            if translated_batch_count:
                time.sleep(12)
            kh_map = translate_chunk_text_format(client, translatable)
            translated_batch_count += 1
        else:
            kh_map = {}

        for original in batch:
            translated_text = kh_map.get(original["id"])
            if translated_text is None and original["text"].strip():
                raise TranslationChunkError(
                    f"មិនទទួលបានការបកប្រែសម្រាប់ ID {original['id']}"
                )
            translated_all.append(
                {**original, "khmer_text": translated_text or ""}
            )

    return translated_all


def get_audio_duration_ms(file_path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            file_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    duration_ms = float(result.stdout.strip()) * 1000
    if duration_ms <= 0:
        raise ValueError(f"មិនអាចវាស់ប្រវែងសម្លេងបាន៖ {file_path}")
    return duration_ms


def get_audio_peak_db(file_path):
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-i", file_path,
            "-map", "0:a:0",
            "-af", "volumedetect",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?) dB", result.stderr)
    if not match:
        return -100.0
    return float(match.group(1))


def step1_transcribe_and_translate(video_path, save_srt_file=True):
    if not video_path:
        return "⚠️ សូម Upload វីដេអូជាមុនសិន!", None

    job_id = str(uuid.uuid4())[:8]
    work_dir = f"temp_{job_id}"
    os.makedirs(work_dir, exist_ok=True)
    audio_extracted = os.path.join(work_dir, "extracted.mp3")
    os.makedirs("outputs", exist_ok=True)
    srt_file_path = os.path.join("outputs", f"khmer_sub_{job_id}.srt")

    try:
        if save_srt_file:
            get_gemini_api_key()
        video_width, video_height = get_video_dimensions(video_path)
        subtitle_layout = get_subtitle_layout(video_width, video_height)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", video_path,
                "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k", audio_extracted,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        with open(audio_extracted, "rb") as file:
            transcription = get_groq_client().audio.transcriptions.create(
                file=(audio_extracted, file.read()),
                model="whisper-large-v3",
                response_format="verbose_json",
            )

        segments_data = [
            {"id": i, "start": s["start"], "end": s["end"], "text": s["text"].strip()}
            for i, s in enumerate(transcription.segments)
        ]

        translated_segments = translate_in_batches(segments_data, batch_size=30)

        srt_lines = []
        for i, seg in enumerate(translated_segments):
            kh_text = seg.get("khmer_text", seg.get("text", "")).strip()
            srt_lines.append(
                f"{i + 1}\n"
                f"{format_srt_time(seg['start'])} --> {format_srt_time(seg['end'])}\n"
                f"{wrap_subtitle_text(kh_text, subtitle_layout['max_line_length'])}\n"
            )

        srt_text = "\n".join(srt_lines)
        if save_srt_file:
            srt_text = refine_srt_with_gemini(srt_text)
            with open(srt_file_path, "w", encoding="utf-8") as file:
                file.write(srt_text)
        return srt_text, srt_file_path if save_srt_file else None

    except Exception as e:
        return f"❌ មានបញ្ហាក្នុងការបកប្រែ/កែសម្រួល៖ {str(e)}", None
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def clean_text_for_tts(text):
    cleaned = re.sub(r"[^\u1780-\u17FFa-zA-Z0-9\s?!,.]", " ", text)
    cleaned = re.sub(r"\.{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not any(unicodedata.category(char)[0] in "LN" for char in cleaned):
        return ""
    return cleaned


def estimate_reference_pitch(wav_path):
    """Estimate median fundamental frequency from a short reference speech clip."""
    try:
        with wave.open(wav_path, "rb") as wav_file:
            sample_rate = wav_file.getframerate()
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            audio = wav_file.readframes(wav_file.getnframes())

        if sample_width != 2:
            return None

        samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32)
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        samples = samples / 32768.0
        if len(samples) < sample_rate:
            return None

        frame_size = int(sample_rate * 0.04)
        hop_size = int(sample_rate * 0.02)
        pitches = []
        min_lag = int(sample_rate / 400)
        max_lag = int(sample_rate / 80)

        for start in range(0, len(samples) - frame_size, hop_size):
            frame = samples[start:start + frame_size]
            frame = frame - frame.mean()
            rms = float(np.sqrt(np.mean(frame * frame)))
            if rms < 0.018:
                continue

            correlation = np.correlate(frame, frame, mode="full")[frame_size - 1:]
            correlation = correlation / max(float(correlation[0]), 1e-8)
            lag_end = min(max_lag + 1, len(correlation))
            search = correlation[min_lag:lag_end]
            if len(search) == 0:
                continue

            lag = min_lag + int(np.argmax(search))
            confidence = float(search.max())
            if confidence >= 0.48:
                pitch = sample_rate / lag
                if 80 <= pitch <= 400:
                    pitches.append(pitch)

        if len(pitches) < 8:
            return None
        return float(np.median(pitches))
    except Exception:
        return None


def analyze_reference_voice_profile(video_path, work_dir):
    """Infer an approximate Edge TTS voice and pitch/rate offsets from a video."""
    reference_wav = os.path.join(work_dir, "reference_voice.wav")
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-t", "30", "-vn", "-ac", "1", "-ar", "16000",
            "-af", "highpass=f=70,lowpass=f=12000",
            "-c:a", "pcm_s16le", reference_wav,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    pitch = estimate_reference_pitch(reference_wav)
    if pitch is None:
        return {
            "voice": "km-KH-PisethNeural",
            "rate_offset": 0,
            "pitch_offset": 0,
            "volume_offset": 0,
            "description": "មិនអាចវាស់ pitch បាន ប្រើសម្លេងប្រុស Piseth",
        }

    if pitch >= 165:
        voice = "km-KH-SreymomNeural"
        pitch_offset = int(max(-18, min(14, (pitch - 185) * 0.18)))
        gender = "ស្រី"
    else:
        voice = "km-KH-PisethNeural"
        pitch_offset = int(max(-18, min(14, (pitch - 125) * 0.12)))
        gender = "ប្រុស"

    return {
        "voice": voice,
        "rate_offset": -4 if pitch < 155 else 0,
        "pitch_offset": pitch_offset,
        "volume_offset": 0,
        "description": f"វាយតម្លៃ≈{pitch:.1f} Hz ({gender})",
    }


def resolve_openvoice_reference():
    reference_audio = os.environ.get("OPENVOICE_REFERENCE")
    if reference_audio:
        if not os.path.isfile(reference_audio):
            raise RuntimeError(
                f"រកឯកសារសម្លេងយោង OpenVoice មិនឃើញ: {reference_audio}"
            )
        return reference_audio

    if os.name == "nt":
        local_reference = Path(
            r"C:\Users\psok7\3D Videos\old\OpenVoice\final_voiceover.wav"
        )
        if local_reference.is_file():
            return str(local_reference)

    dataset_id = os.environ.get("OPENVOICE_REFERENCE_DATASET")
    if not dataset_id:
        raise RuntimeError(
            "សូមកំណត់ OPENVOICE_REFERENCE_DATASET ទៅ Hugging Face private dataset "
            "ដែលមានឯកសារសម្លេងយោង"
        )

    token = os.environ.get("OPENVOICE_REFERENCE_TOKEN") or os.environ.get("HF_TOKEN")
    if not token:
        raise RuntimeError(
            "សូមបន្ថែម OPENVOICE_REFERENCE_TOKEN ជា Space Secret "
            "ដែលមានសិទ្ធិអាន private dataset"
        )

    from huggingface_hub import hf_hub_download

    filename = os.environ.get(
        "OPENVOICE_REFERENCE_FILENAME", "final_voiceover.wav"
    )
    return hf_hub_download(
        repo_id=dataset_id,
        filename=filename,
        repo_type="dataset",
        token=token,
    )


def ensure_openvoice_source():
    configured_dir = os.environ.get("OPENVOICE_DIR")
    if configured_dir:
        openvoice_dir = Path(configured_dir).expanduser()
        if not (openvoice_dir / "openvoice" / "api.py").is_file():
            raise RuntimeError(
                f"OPENVOICE_DIR មិនមាន OpenVoice source ត្រឹមត្រូវ: {openvoice_dir}"
            )
        return str(openvoice_dir.resolve())

    if os.name == "nt":
        local_openvoice_dir = Path(r"C:\Users\psok7\3D Videos\old\OpenVoice")
        if (local_openvoice_dir / "openvoice" / "api.py").is_file():
            return str(local_openvoice_dir)

    hf_home = Path(
        os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")
    )
    openvoice_dir = (
        hf_home / "translate-pro" / "openvoice" / OPENVOICE_SOURCE_COMMIT
    )
    if (openvoice_dir / "openvoice" / "api.py").is_file():
        return str(openvoice_dir)

    with OPENVOICE_SOURCE_LOCK:
        if (openvoice_dir / "openvoice" / "api.py").is_file():
            return str(openvoice_dir)

        temp_dir = openvoice_dir.with_name(
            f"{openvoice_dir.name}.{uuid.uuid4().hex}.tmp"
        )
        temp_dir.mkdir(parents=True, exist_ok=False)
        try:
            archive_url = (
                "https://github.com/myshell-ai/OpenVoice/archive/"
                f"{OPENVOICE_SOURCE_COMMIT}.zip"
            )
            request = Request(
                archive_url, headers={"User-Agent": "Translate-Pro-OpenVoice"}
            )
            with urlopen(request, timeout=120) as response:
                archive_data = response.read()

            with zipfile.ZipFile(io.BytesIO(archive_data)) as archive:
                archive_root = None
                for member in archive.namelist():
                    parts = PurePosixPath(member).parts
                    if len(parts) >= 3 and parts[-2:] == ("openvoice", "api.py"):
                        archive_root = parts[0]
                        break
                if not archive_root:
                    raise RuntimeError("OpenVoice source archive has an unexpected layout")

                temp_root = temp_dir.resolve()
                for member in archive.infolist():
                    parts = PurePosixPath(member.filename).parts
                    if not parts or parts[0] != archive_root or len(parts) < 2:
                        continue
                    relative_parts = parts[1:]
                    if relative_parts[0] not in ("openvoice", "LICENSE"):
                        continue
                    target_path = temp_dir.joinpath(*relative_parts)
                    if not target_path.resolve().is_relative_to(temp_root):
                        raise RuntimeError("OpenVoice archive contains an invalid path")
                    if member.is_dir():
                        target_path.mkdir(parents=True, exist_ok=True)
                        continue
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, target_path.open("wb") as target:
                        shutil.copyfileobj(source, target)

            if not (temp_dir / "openvoice" / "api.py").is_file():
                raise RuntimeError("OpenVoice source download is incomplete")
            openvoice_dir.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temp_dir, openvoice_dir)
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir)

    return str(openvoice_dir)


def get_openvoice_checkpoint_paths(openvoice_dir):
    configured_dir = os.environ.get("OPENVOICE_CHECKPOINT_DIR")
    if configured_dir:
        checkpoint_dir = Path(configured_dir).expanduser()
    else:
        checkpoint_dir = Path(openvoice_dir) / "checkpoints_v2" / "converter"
    config_path = checkpoint_dir / "config.json"
    checkpoint_path = checkpoint_dir / "checkpoint.pth"
    if config_path.is_file() and checkpoint_path.is_file():
        return str(config_path), str(checkpoint_path)

    from huggingface_hub import snapshot_download

    model_dir = Path(
        snapshot_download(
            repo_id=OPENVOICE_MODEL_REPO,
            revision=OPENVOICE_MODEL_REVISION,
            allow_patterns=["converter/config.json", "converter/checkpoint.pth"],
        )
    )
    config_path = model_dir / "converter" / "config.json"
    checkpoint_path = model_dir / "converter" / "checkpoint.pth"
    if not config_path.is_file() or not checkpoint_path.is_file():
        raise RuntimeError("OpenVoice V2 converter checkpoint download is incomplete")
    return str(config_path), str(checkpoint_path)


def get_openvoice_python():
    configured_python = os.environ.get("OPENVOICE_PYTHON")
    if configured_python:
        if not os.path.isfile(configured_python):
            raise RuntimeError(
                f"OPENVOICE_PYTHON មិនមាន Python executable: {configured_python}"
            )
        return configured_python

    if os.name == "nt":
        local_python = Path(
            r"C:\Users\psok7\3D Videos\old\venv310\Scripts\python.exe"
        )
        if local_python.is_file():
            return str(local_python)
    return None


def clone_clips_with_openvoice(clips, work_dir):
    reference_audio = resolve_openvoice_reference()
    openvoice_dir = ensure_openvoice_source()
    converter_config, converter_checkpoint = get_openvoice_checkpoint_paths(
        openvoice_dir
    )
    python_executable = get_openvoice_python()
    reference_copy = os.path.join(work_dir, "openvoice_reference.wav")
    shutil.copyfile(reference_audio, reference_copy)

    batch_json = os.path.join(work_dir, "openvoice_clips.json")
    batch_data = [
        {
            "input": clip["file"],
            "output": os.path.join(work_dir, f"openvoice_{clip['idx']}.wav"),
        }
        for clip in clips
    ]
    with open(batch_json, "w", encoding="utf-8") as batch_file:
        json.dump(
            {
                "openvoice_dir": openvoice_dir,
                "reference": reference_copy,
                "config": converter_config,
                "checkpoint": converter_checkpoint,
                "items": batch_data,
            },
            batch_file,
            ensure_ascii=False,
        )

    worker_code = r"""
import json, sys
batch_path = sys.argv[1]
with open(batch_path, 'r', encoding='utf-8') as f:
    batch = json.load(f)
sys.path.insert(0, batch['openvoice_dir'])
import torch
from openvoice.api import ToneColorConverter
device = 'cuda:0' if torch.cuda.is_available() else 'cpu'
converter = ToneColorConverter(batch['config'], device=device)
converter.load_ckpt(batch['checkpoint'])
target_se = converter.extract_se([batch['reference']])
for item in batch['items']:
    source_se = converter.extract_se([item['input']])
    converter.convert(
        audio_src_path=item['input'],
        src_se=source_se,
        tgt_se=target_se,
        output_path=item['output'],
        message='TranslatePro',
    )
"""
    if python_executable:
        try:
            subprocess.run(
                [python_executable, "-c", worker_code, batch_json],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=1800,
            )
        except subprocess.CalledProcessError as error:
            detail = error.stderr.decode("utf-8", errors="replace")
            raise RuntimeError(
                f"OpenVoice conversion failed: {detail[-2000:] or error}"
            ) from error
    else:
        if openvoice_dir not in sys.path:
            sys.path.insert(0, openvoice_dir)
        import torch
        from openvoice.api import ToneColorConverter

        device = "cuda:0" if torch.cuda.is_available() else "cpu"
        converter = ToneColorConverter(converter_config, device=device)
        converter.load_ckpt(converter_checkpoint)
        target_se = converter.extract_se([reference_copy])
        for item in batch_data:
            source_se = converter.extract_se([item["input"]])
            converter.convert(
                audio_src_path=item["input"],
                src_se=source_se,
                tgt_se=target_se,
                output_path=item["output"],
                message="TranslatePro",
            )

    for clip, item in zip(clips, batch_data):
        if not os.path.isfile(item["output"]) or os.path.getsize(item["output"]) <= 100:
            raise RuntimeError("OpenVoice did not create a valid converted audio clip")
        clip["file"] = item["output"]
    return clips


def infer_speech_profile(text):
    value = text.lower()
    if re.search(r"[!！]{1,}|អសើច|សប្បាយ|សប្តស|រីករាយ|តាំងតែ|ល្អណាស់|អស្ចារ្យ", value):
        return "Excited"
    if re.search(r"[?？]|នៅប៉ុណ្ណោះ|តើ|ហេតុអ្វី|មើល|ចុះ", value):
        return "Curious"
    if re.search(r"សោក|ទុក្ខ|សោកស្តាយ|ក្រៀម|ប្រាថ្នា|ខ្សោយ|ស្លាប់|បាត់បង់", value):
        return "Sad"
    if re.search(r"ប្រញាប់|ខ្លាំង|ពេលនេះ|មិនអាច|បញ្ចប់|សំខាន់|ប្រុងប្រយ័ត្ន", value):
        return "Urgent"
    if re.search(r"ស្រឡាញ់|ស្និទ្ធ|ជម្រាប|សុខ|ធម៌|ស្ងប់|ត្រជាក់", value):
        return "Warm"
    return "Neutral"


def get_speech_profile(emotion, text):
    if emotion == "អូតូ (ចាប់អារម្មណ៍ពីអត្ថបទ)":
        emotion = infer_speech_profile(text)

    profiles = {
        "Neutral": {"rate": 0, "pitch": 0, "volume": 0},
        "Curious": {"rate": -3, "pitch": 4, "volume": 2},
        "Warm": {"rate": -6, "pitch": 2, "volume": 3},
        "Excited": {"rate": 8, "pitch": 4, "volume": 2},
        "Urgent": {"rate": 10, "pitch": 2, "volume": 2},
        "Sad": {"rate": -12, "pitch": -3, "volume": -2},
        "ស្ងប់សាន្ត": {"rate": -10, "pitch": -2, "volume": -1},
        "ស្រាលស្រាក": {"rate": -5, "pitch": 1, "volume": 1},
        "រីករាយ": {"rate": 5, "pitch": 4, "volume": 2},
        "សោកសៅ": {"rate": -12, "pitch": -3, "volume": -2},
        "សំខាន់និងធ្ងន់ធ្ងរ": {"rate": -7, "pitch": -1, "volume": 4},
    }
    return profiles.get(emotion, profiles["Neutral"])


async def generate_one_clip(
    idx, seg, voice_name, rate_str, emotion, work_dir, semaphore,
    auto_multi_voice=False,
    reference_profile=None,
):
    # Parse the role before cleaning: clean_text_for_tts removes bracket symbols.
    role, untagged_text = split_character_role(seg["text"])
    khmer_text = clean_text_for_tts(untagged_text)
    if not khmer_text:
        return None

    emotion_profile = get_speech_profile(emotion, khmer_text)
    character_profile = (
        CHARACTER_VOICE_PROFILES[role] if auto_multi_voice else reference_profile
    )
    selected_voice = character_profile["voice"] if character_profile else voice_name
    role_rate = character_profile["rate_offset"] if character_profile else 0
    role_pitch = character_profile["pitch_offset"] if character_profile else 0
    role_volume = character_profile["volume_offset"] if character_profile else 0

    base_rate = int(rate_str.rstrip("%").lstrip("+"))
    segment_rate = max(
        -100, min(100, base_rate + role_rate + emotion_profile["rate"])
    )
    segment_pitch = max(-100, min(100, role_pitch + emotion_profile["pitch"]))
    segment_volume = max(-100, min(100, role_volume + emotion_profile["volume"]))
    segment_rate_str = f"{segment_rate:+d}%"
    pitch_str = f"{segment_pitch:+d}Hz"
    volume_str = f"{segment_volume:+d}%"

    async with semaphore:
        raw_file = os.path.join(work_dir, f"raw_{idx}.mp3")
        final_clip = os.path.join(work_dir, f"clip_{idx}.mp3")

        last_error = None
        for attempt in range(3):
            if os.path.exists(raw_file):
                os.remove(raw_file)
            try:
                communicate = edge_tts.Communicate(
                    khmer_text,
                    selected_voice,
                    rate=segment_rate_str,
                    pitch=pitch_str,
                    volume=volume_str,
                )
                await communicate.save(raw_file)
                if not os.path.exists(raw_file) or os.path.getsize(raw_file) <= 100:
                    raise RuntimeError("Edge TTS មិនបានបង្កើតឯកសារសំឡេងត្រឹមត្រូវ")
                break
            except Exception as error:
                last_error = error
                if attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
        else:
            if os.path.exists(raw_file):
                os.remove(raw_file)
            logging.warning(
                "រំលងឃ្លាទី %s បន្ទាប់ពីសាកល្បង Edge TTS 3 ដង៖ %s",
                idx + 1,
                last_error,
            )
            return None

        target_duration_ms = max(seg["end_ms"] - seg["start_ms"], 500)
        clip_duration_ms = get_audio_duration_ms(raw_file)

        ffmpeg_filters = []
        if character_profile and character_profile.get("ffmpeg_fx"):
            # Character acoustics come first, followed by subtitle timing alignment.
            ffmpeg_filters.append(character_profile["ffmpeg_fx"])
        if clip_duration_ms > target_duration_ms:
            speed_ratio = min(clip_duration_ms / target_duration_ms, 1.45)
            ffmpeg_filters.append(f"atempo={speed_ratio:.2f}")

        if ffmpeg_filters:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", raw_file,
                    "-filter:a", ",".join(ffmpeg_filters),
                    "-ar", "24000", "-ac", "1", final_clip,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        else:
            os.replace(raw_file, final_clip)

        if not os.path.exists(final_clip):
            raise RuntimeError(f"មិនអាចបង្កើត clip សម្រាប់ឃ្លាទី {idx + 1}")
        return {
            "idx": idx,
            "start_ms": seg["start_ms"],
            "file": final_clip,
        }


async def generate_all_clips_parallel(
    segments, voice_name, base_speed_percent, emotion, work_dir,
    auto_multi_voice=False,
    reference_profile=None,
):
    semaphore = asyncio.Semaphore(5)
    rate_str = f"{base_speed_percent:+d}%"
    tasks = [
        generate_one_clip(
            i, seg, voice_name, rate_str, emotion, work_dir, semaphore,
            auto_multi_voice=auto_multi_voice,
            reference_profile=reference_profile,
        )
        for i, seg in enumerate(segments)
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    failures = [result for result in results if isinstance(result, Exception)]
    if failures:
        raise RuntimeError(f"បង្កើតសំឡេងមិនបាន៖ {failures[0]}") from failures[0]

    return [result for result in results if result is not None]


def merge_clips_with_ffmpeg_low_ram(clips, output_audio_path, work_dir):
    if not clips:
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", "anullsrc=r=24000:cl=mono",
                "-t", "1", "-ar", "24000", "-ac", "1",
                output_audio_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        return

    chunk_size = 40
    chunk_files = []

    for chunk_start in range(0, len(clips), chunk_size):
        chunk = clips[chunk_start:chunk_start + chunk_size]
        chunk_out = os.path.join(work_dir, f"chunk_{chunk_start}.wav")
        cmd = ["ffmpeg", "-y"]
        filter_parts = []
        mix_inputs = []

        for i, item in enumerate(chunk):
            cmd.extend(["-i", item["file"]])
            delay = int(item["start_ms"])
            filter_parts.append(f"[{i}:a]adelay={delay}|{delay}[a{i}]")
            mix_inputs.append(f"[a{i}]")

        filter_complex = (
            ";".join(filter_parts)
            + f";{''.join(mix_inputs)}"
            + f"amix=inputs={len(chunk)}:duration=longest:normalize=0,"
            + "alimiter=limit=0.79:level=0[out]"
        )
        cmd.extend(
            [
                "-filter_complex", filter_complex,
                "-map", "[out]",
                "-ar", "24000", "-ac", "1",
                chunk_out,
            ]
        )
        subprocess.run(
            cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        chunk_files.append(chunk_out)

    if len(chunk_files) == 1:
        merge_cmd = ["ffmpeg", "-y", "-i", chunk_files[0]]
        merge_filter = None
    else:
        merge_cmd = ["ffmpeg", "-y"]
        for chunk_file in chunk_files:
            merge_cmd.extend(["-i", chunk_file])
        mix_inputs = "".join(f"[{i}:a]" for i in range(len(chunk_files)))
        merge_filter = (
            f"{mix_inputs}amix=inputs={len(chunk_files)}:"
            "duration=longest:normalize=0,"
            "alimiter=limit=0.79:level=0[final]"
        )

    if merge_filter:
        merge_cmd.extend(["-filter_complex", merge_filter, "-map", "[final]"])
    merge_cmd.extend(
        [
            "-ar", "24000", "-ac", "1",
            output_audio_path,
        ]
    )
    subprocess.run(
        merge_cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def separate_background_music(video_path, work_dir):
    source_audio_path = os.path.join(work_dir, "original_audio.wav")
    extraction = subprocess.run(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "44100",
            "-c:a", "pcm_s16le", source_audio_path,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    if extraction.returncode != 0:
        details = extraction.stderr.decode("utf-8", errors="replace")[-1500:]
        raise RuntimeError(f"មិនអាចដកសម្លេងពីវីដេអូបានទេ៖ {details}")

    if not os.path.exists(source_audio_path) or os.path.getsize(source_audio_path) <= 44:
        raise RuntimeError("វីដេអូដើមមិនមានបទសម្លេងសម្រាប់បំបែកទេ")

    try:
        import torch
    except ImportError as error:
        raise RuntimeError(
            "មិនមាន PyTorch/Demucs សម្រាប់បំបែកសម្លេងដើមទេ "
            "សូមដំឡើង dependency ពី requirements.txt"
        ) from error

    device = "cuda" if torch.cuda.is_available() else "cpu"
    output_dir = os.path.join(work_dir, "separated")
    separation_command = [
        sys.executable, "-m", "demucs.separate",
        "--two-stems", "vocals",
        "-n", "htdemucs",
        "--device", device,
        "-o", output_dir,
        source_audio_path,
    ]
    separation = subprocess.run(
        separation_command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        check=False,
    )
    if (
        separation.returncode != 0
        and device == "cuda"
        and "no cuda gpus are available" in separation.stderr.lower()
    ):
        separation_command[separation_command.index("--device") + 1] = "cpu"
        separation = subprocess.run(
            separation_command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            check=False,
        )
    if separation.returncode != 0:
        details = separation.stderr.strip()[-1500:]
        raise RuntimeError(f"AI មិនអាចបំបែកភ្លេងចេញពីសម្លេងនិយាយបានទេ៖ {details}")

    music_path = os.path.join(
        output_dir, "htdemucs", Path(source_audio_path).stem, "no_vocals.wav"
    )
    if not os.path.exists(music_path) or os.path.getsize(music_path) <= 44:
        raise RuntimeError("Demucs មិនបានបង្កើតឯកសារភ្លេងដែលបានដកសម្លេងនិយាយទេ")
    return music_path


def step2_render_video(
    video_path,
    srt_text,
    voice_choice,
    base_speed,
    emotion,
    orig_vol,
    burn_subtitles,
):
    if not video_path:
        return None, None, "⚠️ សូម Upload វីដេអូជាមុនសិន!"
    if not srt_text or "-->" not in srt_text:
        return None, None, "⚠️ មិនទាន់មានអត្ថបទ SRT ត្រឹមត្រូវទេ សូមចុចប៊ូតុង 'ជំហានទី ១' ជាមុនសិន!"
    if voice_choice == OPENVOICE_CLONE_VOICE:
        try:
            resolve_openvoice_reference()
        except RuntimeError as error:
            return None, None, f"⚠️ {error}"

    voice_map = {
        AUTO_MULTI_VOICE: "km-KH-PisethNeural",
        MALE_SINGLE_VOICE: "km-KH-PisethNeural",
        FEMALE_SINGLE_VOICE: "km-KH-SreymomNeural",
        REFERENCE_STYLE_VOICE: "km-KH-PisethNeural",
        OPENVOICE_CLONE_VOICE: "km-KH-PisethNeural",
        # Keep previously saved/API-supplied choice values working.
        "សម្លេងប្រុស (Piseth)": "km-KH-PisethNeural",
        "សម្លេងស្រី (Sreymom)": "km-KH-SreymomNeural",
    }
    auto_multi_voice = voice_choice == AUTO_MULTI_VOICE
    reference_profile = None
    selected_voice = voice_map.get(voice_choice, "km-KH-PisethNeural")

    job_id = str(uuid.uuid4())[:8]
    work_dir = f"render_{job_id}"
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs("outputs", exist_ok=True)

    khmer_audio_path = os.path.join(work_dir, "khmer_dubbed.wav")
    temp_srt_path = os.path.join(work_dir, "subtitles.srt")
    temp_ass_path = os.path.join(work_dir, "subtitles.ass")
    final_srt_out = os.path.join("outputs", f"khmer_sub_{job_id}.srt")
    final_video_out = os.path.join("outputs", f"khmer_video_{job_id}.mp4")

    try:
        if voice_choice == REFERENCE_STYLE_VOICE:
            reference_profile = analyze_reference_voice_profile(video_path, work_dir)
            selected_voice = reference_profile["voice"]

        clean_srt_text = strip_role_tags_from_srt(srt_text)
        with open(temp_srt_path, "w", encoding="utf-8") as f:
            f.write(clean_srt_text)
        shutil.copy(temp_srt_path, final_srt_out)

        segments = parse_srt_text(srt_text)
        if not segments:
            raise ValueError("អត្ថបទ SRT មិនមាន block ឃ្លាត្រឹមត្រូវទេ")

        clips = asyncio.run(
            generate_all_clips_parallel(
                segments, selected_voice, int(base_speed), emotion, work_dir,
                auto_multi_voice=auto_multi_voice,
                reference_profile=reference_profile,
            )
        )
        if not clips:
            raise RuntimeError(
                "មិនអាចបង្កើតសម្លេង TTS សម្រាប់អត្ថបទខ្មែរបានទេ "
                "(សូមពិនិត្យ Edge TTS និងការតភ្ជាប់អ៊ីនធឺណិត)"
            )
        if voice_choice == OPENVOICE_CLONE_VOICE:
            clips = clone_clips_with_openvoice(clips, work_dir)
        merge_clips_with_ffmpeg_low_ram(clips, khmer_audio_path, work_dir)

        dub_peak_db = get_audio_peak_db(khmer_audio_path)
        if dub_peak_db <= -70:
            raise RuntimeError(
                "សម្លេង TTS ត្រូវបានបង្កើតស្ទើរតែស្ងាត់ "
                "(មិនមានសំឡេងនិយាយដែលអាចលឺបាន)"
            )

        orig_volume_float = orig_vol / 100.0
        music_audio_path = None
        if orig_volume_float > 0:
            music_audio_path = separate_background_music(video_path, work_dir)
            audio_filter = (
                f"[2:a]volume={orig_volume_float:.2f}[orig];"
                "[1:a]highpass=f=80,lowpass=f=12000,"
                "loudnorm=I=-16:TP=-2.0:LRA=11,"
                "alimiter=limit=0.79:level=0[dub];"
                "[dub]asplit=2[dubdetect][dubmix];"
                "[orig][dubdetect]sidechaincompress="
                "threshold=0.05:ratio=4:attack=30:release=400[ducked];"
                "[ducked][dubmix]amix=inputs=2:duration=longest:"
                "normalize=0,alimiter=limit=0.79:level=0[aout]"
            )
        else:
            audio_filter = (
                "[1:a]highpass=f=80,lowpass=f=12000,"
                "loudnorm=I=-16:TP=-2.0:LRA=11,"
                "alimiter=limit=0.79:level=0[aout]"
            )

        if burn_subtitles:
            video_width, video_height = get_video_dimensions(video_path)
            ass_text = build_ass_subtitles(segments, video_width, video_height)
            with open(temp_ass_path, "w", encoding="utf-8-sig") as file:
                file.write(ass_text)

            ass_path = escape_filter_path(temp_ass_path)
            fonts_dir = escape_filter_path(
                os.path.join(os.path.dirname(__file__), "fonts")
            )
            video_args = [
                "-vf",
                f"ass={ass_path}:fontsdir={fonts_dir}",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
                "-threads", "1",
            ]
        else:
            video_args = ["-c:v", "copy"]

        ffmpeg_inputs = ["-i", video_path, "-i", khmer_audio_path]
        if music_audio_path:
            ffmpeg_inputs.extend(["-i", music_audio_path])

        cmd = [
            "ffmpeg", "-y",
            *ffmpeg_inputs,
            "-filter_complex", audio_filter,
            "-map", "0:v:0",
            "-map", "[aout]",
            *video_args,
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-shortest", final_video_out,
        ]

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        success_message = "✅ ផលិតវីដេអូនិយាយខ្មែររួចរាល់ដោយជោគជ័យ!"
        if reference_profile:
            success_message += f" ស្ទីលយោង៖ {reference_profile['description']}។"
        if voice_choice == OPENVOICE_CLONE_VOICE:
            success_message += " បានប្រើសម្លេងយោងដែលបាន Upload សម្រាប់ការរត់នេះ។"
        return final_video_out, final_srt_out, success_message

    except Exception as e:
        return None, None, f"❌ មានបញ្ហាក្នុងការផលិតវីដេអូ៖ {str(e)}"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def one_click_full_process(
    video_path,
    voice_choice,
    base_speed,
    emotion,
    orig_vol,
    burn_subtitles,
):
    if voice_choice == OPENVOICE_CLONE_VOICE:
        try:
            resolve_openvoice_reference()
        except RuntimeError as error:
            return f"⚠️ {error}", None, None, f"⚠️ {error}"

    srt_text, _ = step1_transcribe_and_translate(video_path, save_srt_file=False)
    if srt_text.startswith("❌") or srt_text.startswith("⚠️"):
        return srt_text, None, None, srt_text

    vid_out, srt_file, status = step2_render_video(
        video_path,
        srt_text,
        voice_choice,
        base_speed,
        emotion,
        orig_vol,
        burn_subtitles,
    )
    return srt_text, vid_out, srt_file, status

step2_render_video_callback = step2_render_video

APP_CSS = r"""
    .gradio-container {
        position: relative;
        isolation: isolate;
        min-height: 100vh;
        --background-fill-primary: rgba(255, 255, 255, 0.25) !important;
        --background-fill-secondary: rgba(250, 250, 250, 0.25) !important;
        --block-background-fill: rgba(255, 255, 255, 0.25) !important;
        --panel-background-fill: rgba(250, 250, 250, 0.25) !important;
        --block-label-background-fill: rgba(255, 255, 255, 0.25) !important;
        --button-secondary-background-fill: rgba(255, 255, 255, 0.25) !important;
        --input-background-fill: rgba(255, 255, 255, 0.25) !important;
        --input-background-fill-hover: rgba(255, 255, 255, 0.25) !important;
        --input-background-fill-focus: rgba(255, 255, 255, 0.25) !important;
        --checkbox-background-color: rgba(255, 255, 255, 0.25) !important;
        --checkbox-background-color-hover: rgba(255, 255, 255, 0.25) !important;
        --checkbox-background-color-focus: rgba(255, 255, 255, 0.25) !important;
        --checkbox-label-background-fill: rgba(255, 255, 255, 0.25) !important;
        --checkbox-label-background-fill-hover: rgba(255, 255, 255, 0.25) !important;
        --checkbox-label-background-fill-selected: rgba(255, 255, 255, 0.25) !important;
        background: transparent !important;
    }

    .gradio-container .main,
    .gradio-container .wrap,
    .gradio-container main {
        background: transparent !important;
    }

    .gradio-container .gr-group,
    .gradio-container .gr-group .styler,
    .gradio-container .form {
        background-color: rgba(255, 255, 255, 0.25) !important;
    }

    #bg-web-background {
        position: fixed !important;
        inset: 0 !important;
        z-index: -1 !important;
        width: 100vw !important;
        height: 100vh !important;
        min-height: 100vh !important;
        margin: 0 !important;
        padding: 0 !important;
        overflow: hidden !important;
        border: 0 !important;
        border-radius: 0 !important;
        background: transparent !important;
        pointer-events: none !important;
    }

    #bg-web-background > div,
    #bg-web-background > div > div,
    #bg-web-background iframe {
        display: block;
        width: 100% !important;
        height: 100% !important;
        min-height: 100% !important;
        margin: 0 !important;
        padding: 0 !important;
    }

    #bg-web-background iframe {
        border: 0;
        pointer-events: none;
    }

    .gold-shimmer-title h2 {
        display: inline-block;
        background: linear-gradient(
            110deg, #8c6000 0%, #ffd84d 22%, #fff2a8 36%,
            #b67a00 50%, #fff0a0 64%, #986500 78%, #ffe16a 100%
        );
        background-size: 200% auto;
        background-clip: text;
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        animation: gold-shimmer 3s linear infinite;
        filter: drop-shadow(0 0 5px rgba(255, 202, 40, 0.45));
    }

    .gold-shimmer-button button {
        color: #b07800;
        text-shadow: 0 0 4px rgba(255, 215, 0, 0.45);
        border: 1px solid #c99712;
        animation:
            gold-glow 1.8s ease-in-out infinite alternate,
            gold-button-glow 2s ease-in-out infinite alternate;
    }

    .gradio-container :is(
        p, label, span, button, input, textarea, select,
        h1, h3, h4, h5, h6, a, li,
        [role="button"], [role="tab"], [role="radio"], [role="checkbox"]
    ) {
        animation: seven-color-text 7s linear infinite;
    }

    .gradio-container input::placeholder,
    .gradio-container textarea::placeholder {
        animation: seven-color-text 7s linear infinite;
    }

    .gradio-container .gold-shimmer-button button {
        animation:
            seven-color-text 7s linear infinite,
            gold-button-glow 2s ease-in-out infinite alternate;
        text-shadow: none;
    }

    @keyframes seven-color-text {
        0%, 100% { color: #ff3b30; }
        14% { color: #ff9500; }
        28% { color: #ffd60a; }
        42% { color: #34c759; }
        57% { color: #0a84ff; }
        71% { color: #5e5ce6; }
        85% { color: #bf5af2; }
    }

    @keyframes gold-shimmer {
        to { background-position: 200% center; }
    }

    @keyframes gold-glow {
        from {
            color: #9a6800;
            text-shadow: 0 0 2px rgba(255, 215, 0, 0.3);
        }
        to {
            color: #e2a900;
            text-shadow: 0 0 8px rgba(255, 215, 0, 0.85);
        }
    }

    @keyframes gold-button-glow {
        from {
            border-color: #a97900;
            box-shadow: 0 0 3px rgba(255, 215, 0, 0.25);
        }
        to {
            border-color: #ffe16a;
            box-shadow:
                0 0 12px rgba(255, 215, 0, 0.75),
                inset 0 0 7px rgba(255, 215, 0, 0.15);
        }
    }

    @media (prefers-reduced-motion: reduce) {
        .gold-shimmer-title h2,
        .gold-shimmer-button button,
        .gradio-container :is(
            p, label, span, button, input, textarea, select,
            h1, h3, h4, h5, h6, a, li,
            [role="button"], [role="tab"], [role="radio"], [role="checkbox"]
        ),
        .gradio-container input::placeholder,
        .gradio-container textarea::placeholder {
            animation: none;
        }
    }
"""


with gr.Blocks(
    title="កម្មវិធីបកប្រែវីដេអូជាភាសាខ្មែរ Pro",
    delete_cache=(3600, 3600),
) as demo:
    gr.HTML(
        f'<iframe src="{BG_WEB_INDEX_URL}?mode=background" title="Animated background" aria-hidden="true"></iframe>',
        container=False,
        elem_id="bg-web-background",
    )

    gr.Markdown(
        "## 🎬 កម្មវិធីបកប្រែ និងបញ្ចូលសម្លេងវីដេអូជាភាសាខ្មែរស្វ័យប្រវត្តិ (Full Upgrade)",
        elem_classes=["gold-shimmer-title"],
    )

    with gr.Row():
        with gr.Column(scale=1):
            input_video = gr.Video(label="១. Upload វីដេអូនៅទីនេះ")

            with gr.Group():
                voice_selector = gr.Radio(
                    choices=[
                        AUTO_MULTI_VOICE,
                        MALE_SINGLE_VOICE,
                        FEMALE_SINGLE_VOICE,
                        REFERENCE_STYLE_VOICE,
                        OPENVOICE_CLONE_VOICE,
                    ],
                    value=AUTO_MULTI_VOICE,
                    label="ជ្រើសរើសសម្លេងបញ្ចូល",
                )
                base_speed = gr.Slider(
                    minimum=-20, maximum=30, value=0, step=5,
                    label="ល្បឿននិយាយមូលដ្ឋាន (%)",
                )
                emotion_selector = gr.Dropdown(
                    choices=[
                        "អូតូ (ចាប់អារម្មណ៍ពីអត្ថបទ)",
                        "Neutral",
                        "ស្ងប់សាន្ត",
                        "ស្រាលស្រាក",
                        "រីករាយ",
                        "សោកសៅ",
                        "សំខាន់និងធ្ងន់ធ្ងរ",
                    ],
                    value="អូតូ (ចាប់អារម្មណ៍ពីអត្ថបទ)",
                    label="អារម្មណ៍នៃការនិយាយ",
                )
                orig_vol = gr.Slider(
                    minimum=0, maximum=80, value=50, step=5,
                    label="កម្រិតសម្លេងភ្លេងដើមក្រោយ AI ដកសម្លេងនិយាយ (%)",
                    info="បើគ្មាន GPU វានឹងបំបែកដោយ CPU ដែលអាចយឺតជាង។ ដាក់ 0 ដើម្បីបិទភ្លេងដើម។",
                )
                burn_subtitles = gr.Checkbox(
                    label="បង្កប់អក្សររត់ខ្មែរចូលក្នុងវីដេអូ (Burn-in Subtitles)",
                    value=False,
                )

            btn_one_click = gr.Button(
                "⚡ ចុចតែម្តង បកប្រែ និងផលិតវីដេអូភ្លាម (One-Click)",
                variant="primary",
                elem_classes=["gold-shimmer-button"],
            )
            gr.Markdown("---")
            gr.Markdown("ឬ ប្រើរបៀប ២ ដំណាក់កាល (ដើម្បីកែអក្សរមុនចេញវីដេអូ)")
            gr.Markdown(
                "ជំហានទី ១ នឹងកែសម្រួល Script ដោយ Google Gemini ដោយស្វ័យប្រវត្តិ។ "
            )

            with gr.Row():
                btn_step1 = gr.Button(
                    "ជំហានទី ១៖ បកប្រែជា Script (.srt)",
                    elem_classes=["gold-shimmer-button"],
                )
                btn_step2 = gr.Button(
                    "ជំហានទី ២៖ ផលិតវីដេអូពី Script",
                    elem_classes=["gold-shimmer-button"],
                )

        with gr.Column(scale=1):
            status_box = gr.Textbox(label="ស្ថានភាពដំណើរការ", interactive=False)
            output_video = gr.Video(label="វីដេអូលទ្ធផល (និយាយខ្មែរ)")
            output_srt_file = gr.File(label="ទាញយក File Subtitle (.srt)")
            srt_editor = gr.Textbox(
                label="ប្រអប់ពិនិត្យ និងកែសម្រួលអត្ថបទខ្មែរ (Edit Script មុនចុចជំហានទី ២)",
                lines=12,
                interactive=True,
            )
            gr.Markdown(
                "💡 មុនចុចជំហានទី ២ អ្នកអាចកែ tag នៅដើមឃ្លាបាន៖ "
                "`[NARRATOR]`, `[MALE_ADULT]`, `[FEMALE_ADULT]`, "
                "`[MALE_ELDERLY]`, `[FEMALE_ELDERLY]`, `[CHILD]`, `[GHOST]`, "
                "ឬ `[THOUGHT]`។ Auto Multi-Voice នឹងប្រើ tag ទាំងនេះជ្រើសសម្លេង"
                "។ ឃ្លាគ្មាន tag នឹងប្រើ `[NARRATOR]` ហើយ tag មិនបង្ហាញក្នុង subtitle ទេ។"
            )

    btn_one_click.click(
        fn=one_click_full_process,
        inputs=[
            input_video,
            voice_selector,
            base_speed,
            emotion_selector,
            orig_vol,
            burn_subtitles,
        ],
        outputs=[srt_editor, output_video, output_srt_file, status_box],
    )
    btn_step1.click(
        fn=step1_transcribe_and_translate,
        inputs=[input_video],
        outputs=[srt_editor, output_srt_file],
    )
    btn_step2.click(
        fn=step2_render_video_callback,
        inputs=[
            input_video,
            srt_editor,
            voice_selector,
            base_speed,
            emotion_selector,
            orig_vol,
            burn_subtitles,
        ],
        outputs=[output_video, output_srt_file, status_box],
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    demo.queue().launch(
        server_name="0.0.0.0",
        server_port=port,
        allowed_paths=[str(BG_WEB_DIR)],
        css=APP_CSS,
    )