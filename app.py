import os
import re
import json
import uuid
import shutil
import asyncio
import subprocess

import gradio as gr
from groq import Groq
import google.generativeai as genai
import edge_tts
from pydub import AudioSegment


def get_groq_client():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("សូមកំណត់ GROQ_API_KEY នៅក្នុង Environment Variables របស់ Render")
    return Groq(api_key=api_key)


def get_gemini_model():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("សូមកំណត់ GEMINI_API_KEY នៅក្នុង Environment Variables របស់ Render")
    genai.configure(api_key=api_key)
    return genai.GenerativeModel("gemini-1.5-flash")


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


def translate_in_batches(segments_data, batch_size=30):
    model = get_gemini_model()
    translated_all = []

    for i in range(0, len(segments_data), batch_size):
        batch = segments_data[i:i + batch_size]
        prompt = f"""ចូរបកប្រែអត្ថបទក្នុង JSON ខាងក្រោមទៅជាភាសាខ្មែរសម្រាប់ការបញ្ចូលសម្លេងវីដេអូ (Dubbing).
លក្ខខណ្ឌ:
- បកប្រែឱ្យមានន័យធម្មជាតិ ខ្លីល្មមតាមចង្វាក់និយាយ។
- បន្ថែម key ឈ្មោះ "khmer_text" ទៅក្នុង object នីមួយៗ។
- ឆ្លើយតបជា JSON Array សុទ្ធសាធ (កុំដាក់ ```json ឬពាក្យពន្យល់ផ្សេងៗ)។

ទិន្នន័យដើម:
{json.dumps(batch, ensure_ascii=False)}"""

        response = model.generate_content(prompt)
        cleaned_json = response.text.strip()
        if cleaned_json.startswith("```json"):
            cleaned_json = cleaned_json[len("```json"):].strip()
        if cleaned_json.startswith("```"):
            cleaned_json = cleaned_json[3:].strip()
        if cleaned_json.endswith("```"):
            cleaned_json = cleaned_json[:-3].strip()

        translated_batch = json.loads(cleaned_json)
        if len(translated_batch) != len(batch):
            raise ValueError("Gemini មិនបានបកប្រែគ្រប់ឃ្លានៅក្នុង batch នេះទេ")
        translated_all.extend(translated_batch)

    return translated_all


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
                "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", audio_extracted,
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
                f"{kh_text}\n"
            )

        return "\n".join(srt_lines)

    except Exception as e:
        return f"❌ មានបញ្ហាក្នុងការបកប្រែ៖ {str(e)}"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def generate_segment_voice(text, output_path, voice, rate_str):
    communicate = edge_tts.Communicate(text, voice, rate=rate_str)
    await communicate.save(output_path)


async def build_dubbed_audio(segments, voice_name, base_speed_percent, work_dir):
    combined_audio = AudioSegment.silent(duration=0)
    rate_str = f"{base_speed_percent:+d}%"

    for i, seg in enumerate(segments):
        start_ms = seg["start_ms"]
        end_ms = seg["end_ms"]
        target_duration_ms = max(end_ms - start_ms, 500)
        khmer_text = seg["text"]

        if not khmer_text:
            continue

        seg_file = os.path.join(work_dir, f"seg_{i}.mp3")
        await generate_segment_voice(khmer_text, seg_file, voice_name, rate_str)

        if os.path.exists(seg_file):
            voice_clip = AudioSegment.from_mp3(seg_file)
            clip_duration = len(voice_clip)

            if clip_duration > target_duration_ms:
                speed_ratio = min(clip_duration / target_duration_ms, 1.45)
                adjusted_file = os.path.join(work_dir, f"adj_{i}.mp3")
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-i", seg_file,
                        "-filter:a", f"atempo={speed_ratio:.2f}",
                        adjusted_file,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if os.path.exists(adjusted_file):
                    voice_clip = AudioSegment.from_mp3(adjusted_file)

            current_len = len(combined_audio)
            if start_ms > current_len:
                combined_audio += AudioSegment.silent(duration=start_ms - current_len)

            combined_audio += voice_clip

    return combined_audio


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

    for old_f in os.listdir("outputs"):
        old_p = os.path.join("outputs", old_f)
        try:
            if os.path.isfile(old_p):
                os.remove(old_p)
        except Exception:
            pass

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

        final_audio = asyncio.run(
            build_dubbed_audio(segments, selected_voice, int(base_speed), work_dir)
        )
        final_audio.export(khmer_audio_path, format="mp3")

        orig_volume_float = orig_vol / 100.0
        if orig_volume_float > 0:
            audio_filter = (
                f"[0:a]volume={orig_volume_float:.2f}[orig];"
                "[1:a]volume=1.0[dub];"
                "[orig][dub]amix=inputs=2:duration=first:"
                "dropout_transition=2[aout]"
            )
        else:
            audio_filter = "[1:a]volume=1.0[aout]"

        if burn_subtitles:
            srt_escaped = temp_srt_path.replace("\\", "/")
            video_args = [
                "-vf",
                (
                    f"subtitles={srt_escaped}:"
                    "force_style='FontName=Noto Sans Khmer,FontSize=18,"
                    "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2'"
                ),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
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
            "-c:a", "aac", "-b:a", "128k",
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
    demo.launch(server_name="0.0.0.0", server_port=port)

