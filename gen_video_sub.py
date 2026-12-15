#!/usr/bin/env python3
"""Generate an SRT subtitle file from a video using ffmpeg, ossutil, and DashScope Fun-ASR."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

DASHSCOPE_SUBMIT_URL = "https://dashscope.aliyuncs.com/api/v1/services/audio/asr/transcription"
DASHSCOPE_TASK_URL = "https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}"
DEFAULT_BUCKET = "wzw-audio"
DEFAULT_OSS_ENDPOINT = "oss-cn-beijing.aliyuncs.com"
DEFAULT_MODEL = "fun-asr"
SUPPORTED_LANGUAGES = {"zh", "en", "ja", "auto"}
LANGUAGE_NAMES = {"zh": "Simplified Chinese", "en": "English", "ja": "Japanese", "auto": "the original detected language"}
DEFAULT_LLM_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_LLM_MODEL = "deepseek-v4-pro"
UPLOADED_OSS_OBJECTS: List[tuple[str, str]] = []
UPLOADED_OSS_LOCK = threading.Lock()


class SubtitleError(RuntimeError):
    """Raised when subtitle generation fails."""


class ASRNoWordsError(SubtitleError):
    """Raised when the ASR service reports that an audio chunk contains no recognizable words.

    This usually means the chunk is silence, music, or noise only. It is not a
    service failure, so callers should skip the chunk instead of aborting the run.
    """


def run_command(cmd: List[str]) -> None:
    print("+ " + " ".join(cmd), file=sys.stderr)
    try:
        subprocess.run(cmd, check=True)
    except FileNotFoundError as exc:
        raise SubtitleError(f"Command not found: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        raise SubtitleError(f"Command failed with exit code {exc.returncode}: {' '.join(cmd)}") from exc


def extract_audio(video_path: Path, audio_path: Path) -> None:
    """Extract 16 kHz mono WAV audio for Fun-ASR."""
    run_command([
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(audio_path),
    ])


def ossutil_path() -> Path:
    ossutil_name = "ossutil.exe" if sys.platform == "win32" else "ossutil"
    ossutil = Path(__file__).resolve().parent / ossutil_name
    if not ossutil.exists():
        raise SubtitleError(f"ossutil not found: {ossutil}")
    return ossutil


def upload_audio(audio_path: Path, bucket: str, oss_key: str) -> str:
    """Upload audio with the local ossutil binary and return the public HTTPS URL."""
    oss_uri = f"oss://{bucket}/{oss_key}"
    run_command([str(ossutil_path()), "cp", "-f", str(audio_path), oss_uri])
    with UPLOADED_OSS_LOCK:
        UPLOADED_OSS_OBJECTS.append((bucket, oss_key))
    return f"https://{bucket}.{DEFAULT_OSS_ENDPOINT}/{quote(oss_key)}"


def delete_uploaded_oss_audio() -> None:
    """Delete audio objects uploaded during this run after the final SRT is written."""
    with UPLOADED_OSS_LOCK:
        objects = list(dict.fromkeys(UPLOADED_OSS_OBJECTS))

    for bucket, oss_key in objects:
        oss_uri = f"oss://{bucket}/{oss_key}"
        try:
            run_command([str(ossutil_path()), "rm", "-f", oss_uri])
        except SubtitleError as exc:
            # The subtitle file has already been generated; report cleanup failures without failing the run.
            print(f"warning: failed to delete uploaded OSS audio {oss_uri}: {exc}", file=sys.stderr)


def setup_local_oss(args: argparse.Namespace) -> None:
    """Prepare per-process local OSS state on args when --local-oss is enabled.

    Audio chunks are copied into <local_oss_dir>/<pid>/ so that concurrent runs of
    this script do not overwrite each other's files. The ASR URL is then built from
    the --local-oss base URL plus <pid>/<filename>.
    """
    if not args.local_oss:
        args.local_oss_base = None
        args.local_pid = None
        args.local_pid_dir = None
        return

    args.local_oss_base = args.local_oss.rstrip("/")
    args.local_pid = os.getpid()
    args.local_pid_dir = Path(args.local_oss_dir).expanduser().resolve() / str(args.local_pid)
    args.local_pid_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"Local OSS enabled: copying audio to {args.local_pid_dir}; "
        f"serving via {args.local_oss_base}/{args.local_pid}/",
        file=sys.stderr,
    )


def upload_audio_local(audio_path: Path, oss_key: str, args: argparse.Namespace) -> str:
    """Copy an audio chunk into the per-process local OSS dir and return its public URL."""
    filename = Path(oss_key).name
    dest = args.local_pid_dir / filename
    shutil.copyfile(str(audio_path), str(dest))
    return f"{args.local_oss_base}/{args.local_pid}/{quote(filename)}"


def delete_local_oss_audio(args: argparse.Namespace) -> None:
    """Remove the per-process local OSS directory once the ASR tasks no longer need it.

    Safe to call multiple times; does nothing if the directory is already gone.
    """
    pid_dir = getattr(args, "local_pid_dir", None)
    if not pid_dir or not pid_dir.exists():
        return
    try:
        shutil.rmtree(str(pid_dir))
        print(f"Deleted local OSS directory: {pid_dir}", file=sys.stderr)
    except OSError as exc:
        print(f"warning: failed to delete local OSS directory {pid_dir}: {exc}", file=sys.stderr)


def http_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    data: Dict[str, Any] | None = None,
    timeout: int = 60,
) -> Dict[str, Any]:
    body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SubtitleError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except URLError as exc:
        raise SubtitleError(f"Failed to request {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise SubtitleError(f"Timed out requesting {url} after {timeout}s") from exc
    except OSError as exc:
        raise SubtitleError(f"Failed to request {url}: {exc}") from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SubtitleError(f"Invalid JSON response from {url}: {raw[:500]}") from exc


def submit_asr(audio_url: str, api_key: str, audio_language: str, model: str) -> str:
    parameters: Dict[str, Any] = {"channel_id": [0]}
    if audio_language != "auto":
        parameters["language_hints"] = [audio_language]

    payload = {
        "model": model,
        "input": {"file_urls": [audio_url]},
        "parameters": parameters,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    response = http_json("POST", DASHSCOPE_SUBMIT_URL, headers, payload)
    task_id = response.get("output", {}).get("task_id")
    if not task_id:
        raise SubtitleError(f"ASR submit response did not contain task_id: {response}")
    print(f"ASR task_id: {task_id}", file=sys.stderr)
    return task_id


ASR_NO_WORDS_CODE = "ASR_RESPONSE_HAVE_NO_WORDS"


def asr_output_is_no_words(output: Dict[str, Any]) -> bool:
    """Return True when a failed ASR task result only indicates silence / no speech."""
    if str(output.get("code", "")).upper() == ASR_NO_WORDS_CODE:
        return True
    results = output.get("results") or []
    return bool(results) and all(
        str(item.get("code", "")).upper() == ASR_NO_WORDS_CODE for item in results
    )


def poll_asr(task_id: str, api_key: str, interval: int, timeout: int) -> str:
    headers = {"Authorization": f"Bearer {api_key}"}
    deadline = time.time() + timeout
    last_status = "UNKNOWN"

    while time.time() < deadline:
        response = http_json("GET", DASHSCOPE_TASK_URL.format(task_id=task_id), headers)
        output = response.get("output", {})
        last_status = output.get("task_status", "UNKNOWN")
        print(f"ASR status: {last_status}", file=sys.stderr)

        if last_status == "SUCCEEDED":
            for result in output.get("results", []):
                if result.get("subtask_status") == "SUCCEEDED" and result.get("transcription_url"):
                    return result["transcription_url"]
            raise SubtitleError(f"ASR task succeeded but no transcription_url was returned: {output}")
        if last_status == "FAILED":
            if asr_output_is_no_words(output):
                raise ASRNoWordsError(f"ASR task returned no recognizable words: {output}")
            raise SubtitleError(f"ASR task failed: {output}")

        time.sleep(interval)

    raise SubtitleError(f"Timed out after {timeout}s waiting for ASR task; last status: {last_status}")


def download_transcription(transcription_url: str) -> Dict[str, Any]:
    try:
        with urlopen(transcription_url, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SubtitleError(f"Failed to download transcription JSON: HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise SubtitleError(f"Failed to download transcription JSON: {exc.reason}") from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SubtitleError("Downloaded transcription is not valid JSON") from exc


def get_wav_duration_ms(audio_path: Path) -> int:
    """Return duration for the extracted PCM WAV audio."""
    import wave

    with wave.open(str(audio_path), "rb") as wav_file:
        frames = wav_file.getnframes()
        sample_rate = wav_file.getframerate()
    if sample_rate <= 0:
        raise SubtitleError(f"Invalid sample rate for {audio_path}: {sample_rate}")
    return int(round(frames * 1000 / sample_rate))


def build_audio_chunks(duration_ms: int, cut_audio_len_min: float, overlap_min: float = 1.0) -> List[Dict[str, int]]:
    """Build chunk ranges and de-dup acceptance windows in original-audio ms."""
    if cut_audio_len_min <= 0:
        return [{"index": 1, "start_ms": 0, "end_ms": duration_ms, "accept_start_ms": 0, "accept_end_ms": duration_ms}]

    cut_ms = int(round(cut_audio_len_min * 60_000))
    overlap_ms = int(round(overlap_min * 60_000))
    if cut_ms <= overlap_ms:
        raise SubtitleError("-cut_audio_len must be greater than the 1-minute overlap")
    if duration_ms <= cut_ms:
        return [{"index": 1, "start_ms": 0, "end_ms": duration_ms, "accept_start_ms": 0, "accept_end_ms": duration_ms}]

    step_ms = cut_ms - overlap_ms
    chunks: List[Dict[str, int]] = []
    start_ms = 0
    while start_ms < duration_ms:
        end_ms = min(duration_ms, start_ms + cut_ms)
        chunks.append({"index": len(chunks) + 1, "start_ms": start_ms, "end_ms": end_ms})
        if end_ms >= duration_ms:
            break
        start_ms += step_ms

    # Split each overlap at its midpoint. A sentence is kept by the chunk whose
    # acceptance window contains the sentence midpoint, which avoids keeping
    # partial cut-off sentences from the end of the previous chunk.
    for i, chunk in enumerate(chunks):
        if i == 0:
            chunk["accept_start_ms"] = 0
        else:
            prev = chunks[i - 1]
            chunk["accept_start_ms"] = (chunk["start_ms"] + prev["end_ms"]) // 2

        if i == len(chunks) - 1:
            chunk["accept_end_ms"] = duration_ms
        else:
            nxt = chunks[i + 1]
            chunk["accept_end_ms"] = (nxt["start_ms"] + chunk["end_ms"]) // 2

    return chunks


def cut_audio_chunk(source_audio: Path, output_path: Path, start_ms: int, end_ms: int) -> None:
    run_command([
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start_ms / 1000:.3f}",
        "-to",
        f"{end_ms / 1000:.3f}",
        "-i",
        str(source_audio),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(output_path),
    ])


def chunk_oss_key(base_oss_key: str, chunk_index: int, total_chunks: int) -> str:
    if total_chunks <= 1:
        return base_oss_key
    key_path = Path(base_oss_key)
    suffix = key_path.suffix or ".wav"
    return str(key_path.with_name(f"{key_path.stem}_part{chunk_index:03d}{suffix}"))


def transcribe_audio_chunk(
    chunk: Dict[str, int],
    chunk_audio_path: Path,
    oss_key: str,
    args: argparse.Namespace,
) -> List[Dict[str, Any]]:
    print(
        f"ASR chunk {chunk['index']}: "
        f"{chunk['start_ms'] / 60000:.2f}-{chunk['end_ms'] / 60000:.2f} min",
        file=sys.stderr,
    )
    if args.local_oss_base:
        audio_url = upload_audio_local(chunk_audio_path, oss_key, args)
    else:
        audio_url = upload_audio(chunk_audio_path, args.bucket, oss_key)
    print(f"Uploaded audio URL: {audio_url}", file=sys.stderr)
    task_id = submit_asr(audio_url, args.api_key, args.audio_language, args.model)
    try:
        transcription_url = poll_asr(task_id, args.api_key, args.poll_interval, args.timeout)
    except ASRNoWordsError:
        print(
            f"warning: ASR chunk {chunk['index']} "
            f"({chunk['start_ms'] / 60000:.2f}-{chunk['end_ms'] / 60000:.2f} min) "
            f"contains no recognizable speech; skipping this chunk",
            file=sys.stderr,
        )
        return []
    transcription = download_transcription(transcription_url)

    mapped: List[Dict[str, Any]] = []
    for sentence in iter_sentences(transcription):
        begin = sentence["begin_time"] + chunk["start_ms"]
        end = sentence["end_time"] + chunk["start_ms"]
        midpoint = (begin + end) // 2
        if chunk["accept_start_ms"] <= midpoint < chunk["accept_end_ms"]:
            mapped.append({"begin_time": begin, "end_time": end, "text": sentence["text"]})
    return mapped


def remove_near_duplicate_sentences(sentences: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove obvious duplicated ASR sentences left from overlapped chunks."""
    result: List[Dict[str, Any]] = []
    for sentence in sorted(sentences, key=lambda x: (x["begin_time"], x["end_time"])):
        text_key = "".join(str(sentence["text"]).split()).lower()
        duplicate = False
        for prev in result[-5:]:
            prev_key = "".join(str(prev["text"]).split()).lower()
            time_close = abs(sentence["begin_time"] - prev["begin_time"]) <= 5000
            overlaps = sentence["begin_time"] < prev["end_time"] and prev["begin_time"] < sentence["end_time"]
            if text_key and text_key == prev_key and (time_close or overlaps):
                duplicate = True
                break
        if not duplicate:
            result.append(sentence)
    return result


def transcribe_audio_with_splitting(audio_path: Path, video_stem: str, work_dir: Path, args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.asr_thread <= 0:
        raise SubtitleError("-asr_thread must be greater than 0")

    duration_ms = get_wav_duration_ms(audio_path)
    chunks = build_audio_chunks(duration_ms, args.cut_audio_len)
    print(
        f"Audio duration {duration_ms / 60000:.2f} min; "
        f"created {len(chunks)} ASR chunk(s) with 1.00 min overlap",
        file=sys.stderr,
    )

    base_oss_key = args.oss_key or f"{video_stem}.wav"
    chunk_jobs: List[tuple[Dict[str, int], Path, str]] = []
    for chunk in chunks:
        if len(chunks) == 1:
            chunk_audio_path = audio_path
        else:
            chunk_audio_path = work_dir / f"{video_stem}_part{chunk['index']:03d}.wav"
            cut_audio_chunk(audio_path, chunk_audio_path, chunk["start_ms"], chunk["end_ms"])
        chunk_jobs.append((chunk, chunk_audio_path, chunk_oss_key(base_oss_key, chunk["index"], len(chunks))))

    max_workers = min(args.asr_thread, len(chunk_jobs)) or 1
    results: List[tuple[int, List[Dict[str, Any]]]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(transcribe_audio_chunk, chunk, chunk_audio_path, oss_key, args): chunk["index"]
            for chunk, chunk_audio_path, oss_key in chunk_jobs
        }
        for future in as_completed(future_map):
            chunk_index = future_map[future]
            try:
                results.append((chunk_index, future.result()))
                print(f"Finished ASR chunk {chunk_index}/{len(chunk_jobs)}", file=sys.stderr)
            except Exception as exc:
                raise SubtitleError(f"ASR chunk {chunk_index} failed: {exc}") from exc

    # All ASR tasks are finished downloading the audio, so the copied local files are no longer needed.
    delete_local_oss_audio(args)

    all_sentences: List[Dict[str, Any]] = []
    for _chunk_index, chunk_sentences in sorted(results, key=lambda x: x[0]):
        all_sentences.extend(chunk_sentences)
    if not all_sentences:
        raise SubtitleError(
            "All ASR chunks returned no recognizable speech; cannot generate subtitles"
        )
    return remove_near_duplicate_sentences(all_sentences)


def ms_to_srt_time(ms: int) -> str:
    if ms < 0:
        ms = 0
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def iter_sentences(transcription: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for transcript in transcription.get("transcripts", []):
        for sentence in transcript.get("sentences", []):
            text = str(sentence.get("text", "")).strip()
            if not text:
                continue
            begin = sentence.get("begin_time")
            end = sentence.get("end_time")
            if begin is None or end is None:
                continue
            yield {"begin_time": int(begin), "end_time": int(end), "text": text}


def normalize_sentences(sentences: Iterable[Dict[str, Any]], min_duration_ms: int = 500) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for item in sorted(sentences, key=lambda x: (x["begin_time"], x["end_time"])):
        start = max(0, item["begin_time"])
        end = max(start + min_duration_ms, item["end_time"])
        if normalized and start < normalized[-1]["end_time"]:
            start = normalized[-1]["end_time"]
            end = max(start + min_duration_ms, end)
        normalized.append({"begin_time": start, "end_time": end, "text": item["text"]})
    return normalized


def write_srt(sentences: List[Dict[str, Any]], output_path: Path) -> None:
    if not sentences:
        raise SubtitleError("No subtitle sentences found in transcription JSON")

    lines: List[str] = []
    for idx, sentence in enumerate(sentences, start=1):
        lines.extend([
            str(idx),
            f"{ms_to_srt_time(sentence['begin_time'])} --> {ms_to_srt_time(sentence['end_time'])}",
            sentence["text"],
            "",
        ])
    output_path.write_text("\n".join(lines), encoding="utf-8-sig")


def sentences_to_srt_text(sentences: List[Dict[str, Any]]) -> str:
    if not sentences:
        raise SubtitleError("No subtitle sentences found in transcription JSON")

    lines: List[str] = []
    for idx, sentence in enumerate(sentences, start=1):
        lines.extend([
            str(idx),
            f"{ms_to_srt_time(sentence['begin_time'])} --> {ms_to_srt_time(sentence['end_time'])}",
            sentence["text"],
            "",
        ])
    return "\n".join(lines)


def parse_srt_entries(srt_text: str) -> List[Dict[str, Any]]:
    """Parse SRT text into entries while preserving multi-line subtitle text."""
    normalized = srt_text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    entries: List[Dict[str, Any]] = []
    for block in normalized.split("\n\n"):
        lines = [line.rstrip() for line in block.split("\n") if line.strip()]
        if len(lines) < 3:
            continue
        try:
            index = int(lines[0].strip())
        except ValueError:
            continue
        if "-->" not in lines[1]:
            continue
        entries.append({"index": index, "timecode": lines[1].strip(), "text": "\n".join(lines[2:]).strip()})
    return entries


def entries_to_srt_text(entries: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for entry in sorted(entries, key=lambda x: int(x["index"])):
        lines.extend([str(entry["index"]), entry["timecode"], entry["text"].strip(), ""])
    return "\n".join(lines)


def chunk_entries(entries: List[Dict[str, Any]], chunk_size: int, overlap: int) -> Iterable[List[Dict[str, Any]]]:
    if chunk_size <= 0:
        raise SubtitleError("--translate_chunk_size must be greater than 0")
    if overlap < 0 or overlap >= chunk_size:
        raise SubtitleError("--translate_chunk_overlap must be >= 0 and smaller than chunk size")

    step = chunk_size - overlap
    start = 0
    while start < len(entries):
        yield entries[start:start + chunk_size]
        if start + chunk_size >= len(entries):
            break
        start += step


def build_translation_prompt(source_language: str, target_language: str) -> str:
    prompt_path = Path(__file__).resolve().parent / "trans_zh_prompt.txt"
    if target_language == "zh" and prompt_path.exists():
        base = prompt_path.read_text(encoding="utf-8")
        # Keep the specialized instructions/examples, but provide each chunk in the user message.
        return base.split("# Input Text", 1)[0].strip()

    source_name = LANGUAGE_NAMES.get(source_language, source_language)
    target_name = LANGUAGE_NAMES.get(target_language, target_language)
    line_limit = "18 Chinese/Japanese characters" if target_language in {"zh", "ja"} else "42 English characters"
    return f"""You are a professional film subtitle translator.
Translate the following SRT subtitles from {source_name} to {target_name}.

Critical rules:
1. Output only valid SRT content. Do not add explanations, notes, or Markdown fences.
2. Keep every subtitle index and timecode exactly unchanged.
3. Translate only subtitle text.
4. Preserve the number of subtitle entries. Do not merge, split, delete, or renumber entries.
5. Keep each subtitle readable; use at most two text lines per entry and about {line_limit} per line.
6. Use neighboring entries as context for natural, localized dialogue.
"""

def call_llm_translate(chunk_srt: str, source_language: str, target_language: str, args: argparse.Namespace) -> str:
    if not args.llm_api_key:
        raise SubtitleError("LLM translation requires --llm_api_key or DEEPSEEK_API_KEY")

    system_prompt = build_translation_prompt(source_language, target_language)
    payload = {
        "model": args.llm_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Translate this SRT chunk:\n\n{chunk_srt}"},
        ],
        "thinking": {"type": "enabled"},
        "reasoning_effort": "high",
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {args.llm_api_key}",
        "Content-Type": "application/json",
    }
    last_error: Exception | None = None
    for attempt in range(1, args.llm_retries + 1):
        try:
            response = http_json("POST", args.llm_url, headers, payload, timeout=args.llm_timeout)
            try:
                return response["choices"][0]["message"]["content"].strip()
            except (KeyError, IndexError, TypeError) as exc:
                raise SubtitleError(f"LLM response did not contain translated content: {response}") from exc
        except SubtitleError as exc:
            last_error = exc
            if attempt >= args.llm_retries:
                break
            sleep_seconds = min(30, 5 * (2 ** (attempt - 1)))
            print(
                f"LLM translation request failed on attempt {attempt}/{args.llm_retries}: {exc}; "
                f"retrying in {sleep_seconds}s",
                file=sys.stderr,
            )
            time.sleep(sleep_seconds)
    raise SubtitleError(f"LLM translation failed after {args.llm_retries} attempts: {last_error}")


def strip_markdown_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def translate_srt_chunk(
    chunk_no: int,
    chunk: List[Dict[str, Any]],
    source_language: str,
    target_language: str,
    args: argparse.Namespace,
) -> tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]:
    first_idx, last_idx = chunk[0]["index"], chunk[-1]["index"]
    print(f"Translating subtitles {first_idx}-{last_idx} (chunk {chunk_no})", file=sys.stderr)

    try:
        translated = strip_markdown_fence(call_llm_translate(entries_to_srt_text(chunk), source_language, target_language, args))
        translated_entries = parse_srt_entries(translated)
        if not translated_entries:
            raise SubtitleError(f"LLM returned no parseable SRT entries for chunk {chunk_no}")

        # 检查是否有缺失的条目，尝试修复
        expected_indices = {entry["index"] for entry in chunk}
        received_indices = {int(e["index"]) for e in translated_entries}
        missing_in_chunk = expected_indices - received_indices
        if missing_in_chunk:
            print(f"Warning: Chunk {chunk_no} missing entries: {sorted(missing_in_chunk)}. Attempting fallback...", file=sys.stderr)
            # 使用原始条目填充缺失的翻译
            for missing_idx in missing_in_chunk:
                original_entry = next((e for e in chunk if e["index"] == missing_idx), None)
                if original_entry:
                    translated_entries.append({
                        "index": missing_idx,
                        "timecode": original_entry["timecode"],
                        "text": f"[UNTRANSLATED] {original_entry['text']}"
                    })

        return chunk_no, chunk, translated_entries

    except Exception as exc:
        # 翻译彻底失败，回退使用原始 ASR 字幕（保留原文，保证整体流程不中断）
        print(
            f"[WARN] Translation chunk {chunk_no} failed after retries: {exc}\n"
            f"       Falling back to original ASR subtitles for entries {first_idx}-{last_idx}.",
            file=sys.stderr,
        )
        fallback_entries = [
            {"index": entry["index"], "timecode": entry["timecode"], "text": entry["text"]}
            for entry in chunk
        ]
        return chunk_no, chunk, fallback_entries


def translate_srt_text(srt_text: str, source_language: str, target_language: str, args: argparse.Namespace) -> str:
    entries = parse_srt_entries(srt_text)
    if not entries:
        raise SubtitleError("Cannot translate: generated SRT has no parseable entries")
    if args.max_trans_thread <= 0:
        raise SubtitleError("--max_trans_thread must be greater than 0")

    chunks = list(enumerate(chunk_entries(entries, args.translate_chunk_size, args.translate_chunk_overlap), start=1))
    max_workers = min(args.max_trans_thread, len(chunks)) or 1
    print(f"Translating {len(entries)} subtitles in {len(chunks)} chunks with {max_workers} threads", file=sys.stderr)

    chunk_results: List[tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(translate_srt_chunk, chunk_no, chunk, source_language, target_language, args): chunk_no
            for chunk_no, chunk in chunks
        }
        for future in as_completed(future_map):
            chunk_no = future_map[future]
            try:
                chunk_results.append(future.result())
                print(f"Finished translation chunk {chunk_no}/{len(chunks)}", file=sys.stderr)
            except Exception as exc:
                # 二次兜底：即使 translate_srt_chunk 内部未捕获的异常，也不中断整体流程
                chunk_data = next((c for cn, c in chunks if cn == chunk_no), None)
                print(
                    f"[WARN] Translation chunk {chunk_no} raised unexpected error: {exc}\n"
                    f"       Falling back to original ASR subtitles for this chunk.",
                    file=sys.stderr,
                )
                if chunk_data:
                    fallback = [
                        {"index": e["index"], "timecode": e["timecode"], "text": e["text"]}
                        for e in chunk_data
                    ]
                    chunk_results.append((chunk_no, chunk_data, fallback))
                else:
                    raise SubtitleError(f"Translation chunk {chunk_no} failed and no fallback data available: {exc}") from exc

    merged: Dict[int, Dict[str, Any]] = {}
    for _chunk_no, chunk, translated_entries in sorted(chunk_results, key=lambda x: x[0]):
        expected = {entry["index"] for entry in chunk}
        for entry in translated_entries:
            idx = int(entry["index"])
            # Overlapped entries appear in multiple chunks; keep the first chunk's version.
            if idx in expected and idx not in merged:
                merged[idx] = entry

    missing = [entry["index"] for entry in entries if entry["index"] not in merged]
    if missing:
        raise SubtitleError(f"Translated SRT is missing entries: {missing[:20]}{'...' if len(missing) > 20 else ''}")

    return entries_to_srt_text([merged[entry["index"]] for entry in entries])


def write_srt_text(srt_text: str, output_path: Path) -> None:
    output_path.write_text(srt_text.rstrip() + "\n", encoding="utf-8-sig")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate an SRT subtitle file from a video.")
    parser.add_argument("-i", "--input", required=True, help="Input video file, e.g. test.mp4")
    parser.add_argument("-o", "--output", help="Output SRT file, e.g. test.srt. Defaults to <input_stem>_<srt_language>.srt")
    parser.add_argument(
        "--audio_language",
        default="auto",
        choices=sorted(SUPPORTED_LANGUAGES),
        help="Audio language hint: zh, en, ja, or auto for mixed/unknown input. Default: auto",
    )
    parser.add_argument(
        "--srt_language",
        default="auto",
        choices=sorted(SUPPORTED_LANGUAGES),
        help="Output subtitle language: zh, en, ja, or auto to use --audio_language. Default: auto",
    )
    parser.add_argument("--api_key", default=os.getenv("DASHSCOPE_API_KEY"), help="DashScope API key; defaults to DASHSCOPE_API_KEY")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET, help=f"OSS bucket name. Default: {DEFAULT_BUCKET}")
    parser.add_argument("--oss_key", help="OSS object key for the extracted WAV. Default: <input_stem>.wav")
    parser.add_argument(
        "--local-oss",
        dest="local_oss",
        default=None,
        help="Local OSS server base URL, e.g. http://t3a.pgrm.run:9349/. When set, audio chunks are "
             "copied to --local-oss-dir/<pid>/ and served via this URL instead of uploading to Alibaba OSS.",
    )
    parser.add_argument(
        "--local-oss-dir",
        dest="local_oss_dir",
        default=str(Path(__file__).resolve().parent / "temp_upload"),
        help="Local directory that audio chunks are copied into when using --local-oss. "
             "Default: <script_dir>/temp_upload",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"DashScope ASR model. Default: {DEFAULT_MODEL}")
    parser.add_argument("--poll_interval", type=int, default=5, help="Seconds between ASR status polls. Default: 5")
    parser.add_argument("--timeout", type=int, default=3600, help="Maximum seconds to wait for ASR result. Default: 3600")
    parser.add_argument("--keep_audio", action="store_true", help="Keep the extracted WAV next to the input video")
    parser.add_argument("--llm_api_key", default=os.getenv("DEEPSEEK_API_KEY"), help="LLM API key for SRT translation; defaults to DEEPSEEK_API_KEY")
    parser.add_argument("--llm_url", default=DEFAULT_LLM_URL, help=f"OpenAI-compatible chat completions URL. Default: {DEFAULT_LLM_URL}")
    parser.add_argument("--llm_model", default=DEFAULT_LLM_MODEL, help=f"LLM model for translation. Default: {DEFAULT_LLM_MODEL}")
    parser.add_argument("--translate_chunk_size", type=int, default=64, help="Subtitle entries per translation chunk. Default: 64")
    parser.add_argument("--translate_chunk_overlap", type=int, default=4, help="Overlapping entries between translation chunks. Default: 4")
    parser.add_argument("--max_trans_thread", type=int, default=64, help="Maximum concurrent LLM translation API calls. Default: 64")
    parser.add_argument("--llm_timeout", type=int, default=300, help="LLM API read timeout in seconds. Default: 300")
    parser.add_argument("--llm_retries", type=int, default=3, help="LLM API retry attempts per translation chunk. Default: 3")
    parser.add_argument("-cut_audio_len", "--cut_audio_len", type=float, default=10.0, help="Audio chunk length in minutes for ASR splitting. Uses 1-minute overlap. Default: 10")
    parser.add_argument("-asr_thread", "--asr_thread", type=int, default=4, help="Maximum concurrent ASR chunk tasks. Default: 4")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_local_oss(args)
    video_path = Path(args.input).expanduser().resolve()

    if not video_path.exists():
        raise SubtitleError(f"Input video does not exist: {video_path}")

    # Generate default output path if not specified
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        llm_model = args.llm_model
        target_language = args.srt_language if args.srt_language != "auto" else args.audio_language
        output_path = video_path.parent / f"{video_path.stem}_{llm_model}_{target_language}.srt"
    if not args.api_key:
        raise SubtitleError("DashScope API key is required. Set DASHSCOPE_API_KEY or pass --api_key.")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="gen_video_sub_") as tmpdir:
        work_dir = Path(tmpdir)
        if args.keep_audio:
            audio_path = video_path.with_suffix(".wav")
        else:
            audio_path = work_dir / f"{video_path.stem}.wav"
        extract_audio(video_path, audio_path)
        sentences = transcribe_audio_with_splitting(audio_path, video_path.stem, work_dir, args)

    sentences = normalize_sentences(sentences)
    srt_text = sentences_to_srt_text(sentences)

    target_language = args.audio_language if args.srt_language == "auto" else args.srt_language
    if target_language != "auto" and args.audio_language != target_language:
        srt_text = translate_srt_text(srt_text, args.audio_language, target_language, args)

    write_srt_text(srt_text, output_path)
    print(f"Wrote subtitle file: {output_path}", file=sys.stderr)
    delete_uploaded_oss_audio()
    delete_local_oss_audio(args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SubtitleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)