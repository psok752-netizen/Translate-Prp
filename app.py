import os
import re
import json
import uuid
import shutil
import asyncio
import subprocess

import gradio as gr
from groq import Groq
import edge_tts


def get_groq_client():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("សូមកំណត់ GROQ_API_KEY នៅក្នុង Environment Variables របស់ Render")
    return Groq(api_key=api_key)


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


def translate_in_batches(segments_data, batch_size=80):
    client = get_groq_client()
    translated_all = []
    response_schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "khmer_translations",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "khmer_text": {"type": "string"},
                            },
                            "required": ["id", "khmer_text"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
    }

    for i in range(0, len(segments_data), batch_size):
        batch = segments_data[i:i + batch_size]
        prompt = f"""ចូរបកប្រែអត្ថបទក្នុង JSON ខាងក្រោមទៅជាភាសាខ្មែរសម្រាប់ការបញ្ចូលសម្លេងវីដេអូ (Dubbing)។
លក្ខខណ្ឌ៖
- បកប្រែឱ្យមានន័យធម្មជាតិ ខ្លីល្មមតាមចង្វាក់និយាយ។
- រក្សា id និងលំដាប់ឃ្លាឱ្យដូចទិន្នន័យដើម។
- ឆ្លើយតបជា JSON Object ដែលមាន key "items"។ ក្នុង item នីមួយៗមានតែ id និង khmer_text។

ទិន្នន័យដើម:
{json.dumps(batch, ensure_ascii=False)}"""

        completion = client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a professional video dubbing translator into Khmer. "
                        "Always respond in valid JSON format."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            response_format=response_schema,
        )

        response_text = completion.choices[0].message.content
        if not response_text:
            raise ValueError("Groq បានត្រឡប់លទ្ធផលបកប្រែទទេ")
        result_obj = json.loads(response_text)
        translated_batch = result_obj.get("items")
        if not isinstance(translated_batch, list):
            raise ValueError("លទ្ធផល JSON ពី Groq មិនមាន items ជា Array ទេ")
        if len(translated_batch) != len(batch):
            raise ValueError(
                f"ការបកប្រែមិនគ្រប់ឃ្លា "
                f"({len(translated_batch)}/{len(batch)})"
            )
        for source, translation in zip(batch, translated_batch):
            if translation["id"] != source["id"]:
                raise ValueError("លំដាប់ id ក្នុងលទ្ធផលបកប្រែមិនត្រូវនឹងទិន្នន័យដើម")
            translated_all.append(
                {**source, "khmer_text": translation["khmer_text"]}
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


def step1_transcribe_and_translate(video_path):
    if not video_path:
        return "⚠️ សូម Upload វីដេអូជាមុនសិន!"

    job_id = str(uuid.uuid4())[:8]
    work_dir = f"temp_{job_id}"
    os.makedirs(work_dir, exist_ok=True)
    audio_extracted = os.path.join(work_dir, "extracted.mp3")

    try:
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

        translated_segments = translate_in_batches(segments_data, batch_size=80)

        srt_lines = []
        for i, seg in enumerate(translated_segments):
            kh_text = seg.get("khmer_text", seg.get("text", "")).strip()
            srt_lines.append(
                f"{i + 1}\n"
                f"{format_srt_time(seg['start'])} --> {format_srt_time(seg['end'])}\n"
                f"{kh_text}\n"
            )

        return "\n".join(srt_lines)

    except Exception as e:
        return f"❌ មានបញ្ហាក្នុងការបកប្រែ៖ {str(e)}"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def generate_one_clip(idx, seg, voice_name, rate_str, work_dir, semaphore):
    khmer_text = seg["text"]
    if not khmer_text:
        return None

    async with semaphore:
        raw_file = os.path.join(work_dir, f"raw_{idx}.mp3")
        final_clip = os.path.join(work_dir, f"clip_{idx}.mp3")

        communicate = edge_tts.Communicate(khmer_text, voice_name, rate=rate_str)
        await communicate.save(raw_file)

        if not os.path.exists(raw_file):
            raise RuntimeError(f"Edge TTS មិនបានបង្កើតសំឡេងសម្រាប់ឃ្លាទី {idx + 1}")

        target_duration_ms = max(seg["end_ms"] - seg["start_ms"], 500)
        clip_duration_ms = get_audio_duration_ms(raw_file)

        if clip_duration_ms > target_duration_ms:
            speed_ratio = min(clip_duration_ms / target_duration_ms, 1.45)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", raw_file,
                    "-filter:a", f"atempo={speed_ratio:.2f}",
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


async def generate_all_clips_parallel(segments, voice_name, base_speed_percent, work_dir):
    semaphore = asyncio.Semaphore(10)
    rate_str = f"{base_speed_percent:+d}%"
    tasks = [
        generate_one_clip(i, seg, voice_name, rate_str, work_dir, semaphore)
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
                "-t", "1", "-c:a", "libmp3lame", "-b:a", "96k",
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
            + f"amix=inputs={len(chunk)}:duration=longest:normalize=0[out]"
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
            "duration=longest:normalize=0[final]"
        )

    if merge_filter:
        merge_cmd.extend(["-filter_complex", merge_filter, "-map", "[final]"])
    merge_cmd.extend(
        [
            "-ar", "24000", "-ac", "1",
            "-c:a", "libmp3lame", "-b:a", "96k",
            output_audio_path,
        ]
    )
    subprocess.run(
        merge_cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def step2_render_video(video_path, srt_text, voice_choice, base_speed, orig_vol, burn_subtitles):
    if not video_path:
        return None, None, "⚠️ សូម Upload វីដេអូជាមុនសិន!"
    if not srt_text or "-->" not in srt_text:
        return None, None, "⚠️ មិនទាន់មានអត្ថបទ SRT ត្រឹមត្រូវទេ សូមចុចប៊ូតុង 'ជំហានទី ១' ជាមុនសិន!"

    voice_map = {
        "សម្លេងប្រុស (Piseth)": "km-KH-PisethNeural",
        "សម្លេងស្រី (Sreymom)": "km-KH-SreymomNeural",
    }
    selected_voice = voice_map.get(voice_choice, "km-KH-PisethNeural")

    job_id = str(uuid.uuid4())[:8]
    work_dir = f"render_{job_id}"
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs("outputs", exist_ok=True)

    khmer_audio_path = os.path.join(work_dir, "khmer_dubbed.mp3")
    temp_srt_path = os.path.join(work_dir, "subtitles.srt")
    final_srt_out = os.path.join("outputs", f"khmer_sub_{job_id}.srt")
    final_video_out = os.path.join("outputs", f"khmer_video_{job_id}.mp4")

    try:
        with open(temp_srt_path, "w", encoding="utf-8") as f:
            f.write(srt_text)
        shutil.copy(temp_srt_path, final_srt_out)

        segments = parse_srt_text(srt_text)
        if not segments:
            raise ValueError("អត្ថបទ SRT មិនមាន block ឃ្លាត្រឹមត្រូវទេ")

        clips = asyncio.run(
            generate_all_clips_parallel(
                segments, selected_voice, int(base_speed), work_dir
            )
        )
        merge_clips_with_ffmpeg_low_ram(clips, khmer_audio_path, work_dir)

        orig_volume_float = orig_vol / 100.0
        if orig_volume_float > 0:
            audio_filter = (
                f"[0:a]volume={orig_volume_float:.2f}[orig];"
                "[1:a]volume=1.2[dub];"
                "[orig][dub]amix=inputs=2:duration=first:"
                "dropout_transition=2[aout]"
            )
        else:
            audio_filter = "[1:a]volume=1.2[aout]"

        if burn_subtitles:
            srt_escaped = temp_srt_path.replace("\\", "/")
            video_args = [
                "-vf",
                (
                    f"subtitles={srt_escaped}:"
                    "force_style='FontName=Noto Sans Khmer,FontSize=18,"
                    "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2'"
                ),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
                "-threads", "1",
            ]
        else:
            video_args = ["-c:v", "copy"]

        cmd = [
            "ffmpeg", "-y",
            "-i", video_path,
            "-i", khmer_audio_path,
            "-filter_complex", audio_filter,
            "-map", "0:v:0",
            "-map", "[aout]",
            *video_args,
            "-c:a", "aac", "-b:a", "96k",
            "-shortest", final_video_out,
        ]

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        return final_video_out, final_srt_out, "✅ ផលិតវីដេអូនិយាយខ្មែររួចរាល់ដោយជោគជ័យ!"

    except Exception as e:
        return None, None, f"❌ មានបញ្ហាក្នុងការផលិតវីដេអូ៖ {str(e)}"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def one_click_full_process(video_path, voice_choice, base_speed, orig_vol, burn_subtitles):
    srt_text = step1_transcribe_and_translate(video_path)
    if srt_text.startswith("❌") or srt_text.startswith("⚠️"):
        return srt_text, None, None, srt_text

    vid_out, srt_file, status = step2_render_video(
        video_path, srt_text, voice_choice, base_speed, orig_vol, burn_subtitles
    )
    return srt_text, vid_out, srt_file, status


with gr.Blocks(title="កម្មវិធីបកប្រែវីដេអូជាភាសាខ្មែរ Pro") as demo:
    gr.Markdown("## 🎬 កម្មវិធីបកប្រែ និងបញ្ចូលសម្លេងវីដេអូជាភាសាខ្មែរស្វ័យប្រវត្តិ (Full Upgrade)")

    with gr.Row():
        with gr.Column(scale=1):
            input_video = gr.Video(label="១. Upload វីដេអូនៅទីនេះ")

            with gr.Group():
                voice_selector = gr.Radio(
                    choices=["សម្លេងប្រុស (Piseth)", "សម្លេងស្រី (Sreymom)"],
                    value="សម្លេងប្រុស (Piseth)",
                    label="ជ្រើសរើសសម្លេងបញ្ចូល",
                )
                base_speed = gr.Slider(
                    minimum=-20, maximum=30, value=0, step=5,
                    label="ល្បឿននិយាយមូលដ្ឋាន (%)",
                )
                orig_vol = gr.Slider(
                    minimum=0, maximum=50, value=15, step=5,
                    label="កម្រិតសម្លេង/ភ្លេងដើម (%) - ដាក់ 0 បើចង់បិទសម្លេងដើម",
                )
                burn_subtitles = gr.Checkbox(
                    label="បង្កប់អក្សររត់ខ្មែរចូលក្នុងវីដេអូ (Burn-in Subtitles)",
                    value=False,
                )

            btn_one_click = gr.Button(
                "⚡ ចុចតែម្តង បកប្រែ និងផលិតវីដេអូភ្លាម (One-Click)",
                variant="primary",
            )
            gr.Markdown("---")
            gr.Markdown("ឬ ប្រើរបៀប ២ ដំណាក់កាល (ដើម្បីកែអក្សរមុនចេញវីដេអូ)")

            with gr.Row():
                btn_step1 = gr.Button("ជំហានទី ១៖ បកប្រែជា Script (.srt)")
                btn_step2 = gr.Button("ជំហានទី ២៖ ផលិតវីដេអូពី Script")

        with gr.Column(scale=1):
            status_box = gr.Textbox(label="ស្ថានភាពដំណើរការ", interactive=False)
            output_video = gr.Video(label="វីដេអូលទ្ធផល (និយាយខ្មែរ)")
            output_srt_file = gr.File(label="ទាញយក File Subtitle (.srt)")
            srt_editor = gr.Textbox(
                label="ប្រអប់ពិនិត្យ និងកែសម្រួលអត្ថបទខ្មែរ (Edit Script មុនចុចជំហានទី ២)",
                lines=12,
                interactive=True,
            )

    btn_one_click.click(
        fn=one_click_full_process,
        inputs=[input_video, voice_selector, base_speed, orig_vol, burn_subtitles],
        outputs=[srt_editor, output_video, output_srt_file, status_box],
    )
    btn_step1.click(
        fn=step1_transcribe_and_translate,
        inputs=[input_video],
        outputs=[srt_editor],
    )
    btn_step2.click(
        fn=step2_render_video,
        inputs=[
            input_video,
            srt_editor,
            voice_selector,
            base_speed,
            orig_vol,
            burn_subtitles,
        ],
        outputs=[output_video, output_srt_file, status_box],
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    demo.queue().launch(server_name="0.0.0.0", server_port=port)
