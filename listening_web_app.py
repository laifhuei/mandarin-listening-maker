"""
華語聽力考題 MP3 生成器（Streamlit 雲端網頁版）
原著與製作人：亞東科大通識中心 賴家卉
改版說明：保留原版 edge-tts 台灣語音、考場叮咚提示音與語速停頓語法，
         移除桌面 tkinter 依賴，改為免安裝、跨電腦瀏覽器即開即用的網頁版。

【免費上架到 Streamlit Community Cloud 所需套件（requirements.txt）】
streamlit
edge-tts
imageio-ffmpeg
"""

import asyncio
import math
import os
import re
import struct
import subprocess
import tempfile
import wave
from datetime import datetime

import edge_tts
import streamlit as st

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None

# =====================================================================
# 語音角色與腳本語法設定（完全沿用原版規則）
# =====================================================================
VOICE_FEMALE_1 = "zh-TW-HsiaoChenNeural"  # 女（主旁白 / 女生A）
VOICE_MALE = "zh-TW-YunJheNeural"         # 男（男生B）
VOICE_FEMALE_2 = "zh-TW-HsiaoYuNeural"    # 問（發問者 / 女生C）

PAUSE_PATTERN = re.compile(r"^[\[［【〔]\s*停\s*(\d+(?:\.\d+)?)\s*秒?\s*[\]］】〕]$")
CHIME_PATTERN = re.compile(r"^[\[［【〔]\s*(?:叮咚|提示音|音效)\s*[\]］】〕]$")
SPEED_PATTERN = re.compile(r"^#\s*語速\s*[：:]?\s*(.+)$")

DEFAULT_SCRIPT = """# 語速：稍慢
女：聽力測驗開始。

# 語速：慢速
女：第一大題。
[叮咚]
女：第一題。
男：我每天早上七點起床，八點半去學校上課。
問：他每天幾點去上課？
[停5秒]

[叮咚]
女：第二題。
男：老闆，我要一杯珍珠奶茶和一個三明治。奶茶五十塊，三明治一百塊，一共多少錢？
問：一共多少錢？
[停5秒]

[叮咚]
女：第三題。
女：喂，大衛，你現在在哪裡？我等一下要去圖書館找你。
男：我在餐廳吃午飯，十分鐘以後再過去找你。
問：大衛現在正在做什麼？
[停5秒]

[叮咚]
女：第四題。
男：從我家到公司很近，走路只要五分鐘，不用坐捷運也不用騎機車。
問：他每天怎麼去上班？
[停5秒]

[叮咚]
女：第五題。
女：今天是星期三，老師說後天要考聽寫，大家回家要記得複習。
問：哪一天要考聽寫？
[停5秒]

# 語速：正常
女：第二大題。
[叮咚]
女：第六題。
女：你看的那間房子怎麼樣？決定要租了嗎？
男：那間房子離學校很近，房間也很大，只是房租一個月要一萬五，對我來說實在負擔不起。
問：男生為什麼不租那間房子？
[停8秒]

[叮咚]
女：第七題。
男：快來不及了，火車再二十分鐘就要開了，我們趕快去車站吧！
女：糟了！我把雨傘忘在教室裡了，外面好像快下雨了，你等我五分鐘，我回去拿一下。
問：女生等一下要先做什麼？
[停8秒]

[叮咚]
女：第八題。
男：老師您好，我是陳明。我今天早上起床以後覺得頭很痛，也有一點發燒，下午想去醫院看醫生，所以今天的國文課要請假一次，不好意思。
問：陳明為什麼要請假？
[停8秒]

[叮咚]
女：第九題。
女：各位同學請注意，原訂明天下午兩點的華語演講比賽，因為颱風的關係，改到下星期一早上十點在禮堂舉行，請參賽同學準時報到。
問：華語演講比賽改到什麼時候？
[停8秒]

[叮咚]
女：第十題。
男：明天就要考華語檢定了，東西都準備好了嗎？
女：準備好了，不過監考老師特別提醒，明天不能只帶學生證，一定要帶護照正本才能進考場，至於紙和筆考場會發，不用自己帶。
問：明天去考試一定要帶什麼？
[停8秒]

# 語速：稍慢
女：聽力測驗結束。"""


# =====================================================================
# 音訊處理與腳本解析函式
# =====================================================================
def generate_silence_mp3(duration_sec: float) -> bytes:
    """生成標準 24kHz 48kbps 單聲道靜音 MP3 影格（與 edge-tts 格式一致）"""
    frame_header = b"\xff\xf3\x64\xc4"
    silent_frame = frame_header + (b"\x00" * 140)
    num_frames = max(1, int(duration_sec / 0.024))
    return silent_frame * num_frames


@st.cache_data(show_spinner=False)
def get_chime_mp3_bytes() -> bytes:
    """生成並快取 24kHz 48kbps 單聲道雙音「叮咚」提示音 MP3"""
    if imageio_ffmpeg is None:
        return generate_silence_mp3(0.6)

    sample_rate = 24000
    notes = [
        (783.99, 0.28, 7.5),  # 叮 (G5)
        (523.25, 0.48, 5.5),  # 咚 (C5)
    ]
    pcm_samples = bytearray()
    for freq, dur, decay in notes:
        total = int(sample_rate * dur)
        attack = int(sample_rate * 0.012)
        for i in range(total):
            t = i / sample_rate
            env = (i / attack) if i < attack else math.exp(-decay * (t - 0.012))
            wave_val = (
                0.85 * math.sin(2 * math.pi * freq * t)
                + 0.15 * math.sin(2 * math.pi * (freq * 2) * t)
            )
            sample = int(max(-32767, min(32767, wave_val * env * 14000)))
            pcm_samples.extend(struct.pack("<h", sample))

    # 尾端補 0.18 秒微停頓
    pcm_samples.extend(b"\x00\x00" * int(sample_rate * 0.18))

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_wav = os.path.join(tmp_dir, "dingdong.wav")
        tmp_mp3 = os.path.join(tmp_dir, "dingdong.mp3")
        with wave.open(tmp_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(bytes(pcm_samples))

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run(
            [ffmpeg_exe, "-y", "-i", tmp_wav, "-ar", "24000", "-ac", "1", "-b:a", "48k", tmp_mp3],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        with open(tmp_mp3, "rb") as f:
            return f.read()


def parse_script_text(raw_text: str):
    """解析聽力腳本，回傳 (steps, warnings)"""
    indexed_lines = [
        (line_no, line.strip())
        for line_no, line in enumerate(raw_text.splitlines(), start=1)
        if line.strip()
    ]
    current_rate = "-5%"
    steps = []
    warnings = []

    for i, (line_no, line) in enumerate(indexed_lines):
        speed_match = SPEED_PATTERN.match(line)
        if speed_match:
            speed_label = speed_match.group(1).strip()
            if "稍慢" in speed_label:
                current_rate = "-5%"
            elif "慢" in speed_label:
                current_rate = "-10%"
            elif "正常" in speed_label:
                current_rate = "+0%"
            elif "快" in speed_label:
                current_rate = "+10%"
            else:
                warnings.append(
                    f"第 {line_no} 行「{line}」無法辨識語速設定（請使用慢速／稍慢／正常／快速），已維持原語速。"
                )
            continue

        if line.startswith("#"):
            if "：" in line or ":" in line:
                warnings.append(f"第 {line_no} 行「{line}」疑似誤寫的設定指令，已被當作註解略過。")
            continue

        if CHIME_PATTERN.match(line):
            steps.append(("CHIME", current_rate, "", 0.25))
            continue

        pause_match = PAUSE_PATTERN.match(line)
        if pause_match:
            sec = float(pause_match.group(1))
            steps.append((None, current_rate, "", sec))
            continue

        is_question = False
        if re.match(r"^(問|問題|女2)[：:]", line):
            voice = VOICE_FEMALE_2
            text = re.sub(r"^(問|問題|女2)[：:]\s*", "", line)
            is_question = True
        elif re.match(r"^(男|男生|男1|男2)[：:]", line):
            voice = VOICE_MALE
            text = re.sub(r"^(男|男生|男1|男2)[：:]\s*", "", line)
        elif re.match(r"^(女|女生|女1)[：:]", line):
            voice = VOICE_FEMALE_1
            text = re.sub(r"^(女|女生|女1)[：:]\s*", "", line)
        else:
            voice = VOICE_FEMALE_1
            text = line

        next_line = indexed_lines[i + 1][1] if i + 1 < len(indexed_lines) else ""
        has_explicit_pause = bool(PAUSE_PATTERN.match(next_line))
        default_pause = 0.5 if (is_question and has_explicit_pause) else (5.0 if is_question else 0.45)

        if text:
            steps.append((voice, current_rate, text, default_pause))

    return steps, warnings


async def synthesize_one_segment(text: str, voice: str, rate: str, out_path: str):
    """單句語音合成（嚴格鎖定指定聲線，絕不跨性別代唸，含多次重試機制）"""
    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        try:
            communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await communicate.save(out_path)
            if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                raise RuntimeError("語音伺服器回傳空音檔，準備重試")
            return
        except Exception as e:
            if attempt == max_attempts:
                raise RuntimeError(f"語音合成失敗（已重試 {max_attempts} 次，堅持不替換聲線）：{e}")
            await asyncio.sleep(1.2 * attempt)


async def synthesize_all_to_bytes(steps, progress_bar, status_box) -> bytes:
    """依序合成所有語音、提示音與停頓，並回傳完整 MP3 位元組"""
    has_chime = any(s[0] == "CHIME" for s in steps)
    chime_bytes = get_chime_mp3_bytes() if has_chime else b""

    output_buffer = bytearray()
    output_buffer.extend(generate_silence_mp3(0.4))

    total = len(steps)
    with tempfile.TemporaryDirectory() as tmp_dir:
        for idx, (voice, rate, text, pause) in enumerate(steps, start=1):
            if voice == "CHIME":
                output_buffer.extend(chime_bytes)
                if pause > 0:
                    output_buffer.extend(generate_silence_mp3(pause))
                status_box.info(f"[{idx}/{total}] 插入「叮咚」提示音...")
                progress_bar.progress(idx / total)
                continue

            if voice is None:
                output_buffer.extend(generate_silence_mp3(pause))
                status_box.info(f"[{idx}/{total}] 插入作答停頓 {pause} 秒...")
                progress_bar.progress(idx / total)
                continue

            status_box.info(f"[{idx}/{total}] 正在合成：{text[:24]}...")
            seg_path = os.path.join(tmp_dir, f"seg_{idx}.mp3")
            await synthesize_one_segment(text, voice, rate, seg_path)

            output_buffer.extend(generate_silence_mp3(0.2))
            with open(seg_path, "rb") as seg_file:
                output_buffer.extend(seg_file.read())
            if pause > 0:
                output_buffer.extend(generate_silence_mp3(pause))

            progress_bar.progress(idx / total)
            await asyncio.sleep(0.35)

    return bytes(output_buffer)


def run_async(coro):
    """安全執行非同步協程（相容雲端與本機環境）"""
    try:
        return asyncio.run(coro)
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()


# =====================================================================
# 網頁介面設定（套用 3+ 個人數位工作室：暖白紙張與橄欖森林綠美學）
# =====================================================================
st.set_page_config(
    page_title="華語聽力考題 MP3 生成器｜華語玩家",
    page_icon="🎧",
    layout="wide",
)

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;600;700&family=Noto+Serif+TC:wght@600;700&display=swap');

    html, body, [class*="css"] {
        font-family: 'Noto Sans TC', sans-serif;
        color: #49382F;
    }
    .stApp {
        background-color: #FAF8F3;
        border-top: 3px solid #65735C;
    }
    h1, h2, h3 {
        font-family: 'Noto Serif TC', serif !important;
        color: #49382F !important;
    }
    .studio-header {
        background: #FFFFFF;
        border: 1px solid #DFD5C6;
        border-top: 3px solid #65735C;
        border-radius: 10px;
        padding: 18px 22px;
        margin-bottom: 18px;
        box-shadow: 0 2px 10px -3px rgba(73, 56, 47, 0.06);
    }
    .studio-subtitle {
        color: #65735C;
        font-size: 12px;
        letter-spacing: 0.14em;
        text-transform: uppercase;
        font-weight: 600;
        margin-bottom: 4px;
    }
    .studio-credit {
        color: #5F4E44;
        font-size: 13px;
        margin-top: 4px;
    }
    div.stButton > button[kind="primary"] {
        background-color: #A6533D;
        border-color: #A6533D;
        color: #FFFFFF;
        border-radius: 8px;
        font-weight: 600;
    }
    div.stButton > button[kind="primary"]:hover {
        background-color: #85432F;
        border-color: #85432F;
    }
    div.stButton > button[kind="secondary"] {
        background-color: #FFFFFF;
        border: 1px solid #DFD5C6;
        color: #49382F;
        border-radius: 8px;
    }
    div.stButton > button[kind="secondary"]:hover {
        border-color: #65735C;
        color: #65735C;
    }
    textarea {
        background-color: #FFFFFF !important;
        border: 1px solid #DFD5C6 !important;
        border-radius: 8px !important;
        color: #49382F !important;
        line-height: 1.65 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# 初始化 Session State
if "script_text" not in st.session_state:
    st.session_state.script_text = DEFAULT_SCRIPT.strip()
if "filename_base" not in st.session_state:
    st.session_state.filename_base = "TOCFL_A2_前測聽力"
if "mp3_bytes" not in st.session_state:
    st.session_state.mp3_bytes = None
if "mp3_filename" not in st.session_state:
    st.session_state.mp3_filename = ""
if "last_uploaded_id" not in st.session_state:
    st.session_state.last_uploaded_id = None


def append_snippet(snippet: str):
    """在腳本尾端快捷插入標記"""
    st.session_state.script_text = st.session_state.script_text.rstrip() + snippet


def clear_script():
    st.session_state.script_text = ""


def reset_default_script():
    st.session_state.script_text = DEFAULT_SCRIPT.strip()


# 1. 出版品風格刊頭
st.markdown(
    """
    <div class="studio-header">
        <div class="studio-subtitle">Mandarin Listening Exam Studio · Cloud Edition</div>
        <h2 style="margin:0; font-size:24px;">🎧 華語聽力考題 MP3 生成器</h2>
        <div class="studio-credit">製作人：亞東科大通識中心 賴家卉｜支援台灣女聲／男聲／發問聲、自動叮咚提示音與作答停頓</div>
    </div>
    """,
    unsafe_allow_html=True,
)

# 2. 上方檔名設定與題本匯入／匯出列
col_name, col_upload, col_dl_txt = st.columns([3, 3, 2])

with col_name:
    st.text_input("匯出 MP3 檔名（免填 .mp3）", key="filename_base")

with col_upload:
    uploaded_txt = st.file_uploader("讀取本機題本 (.txt)", type=["txt"])
    if uploaded_txt is not None:
        file_uid = f"{uploaded_txt.name}_{uploaded_txt.size}"
        if st.session_state.last_uploaded_id != file_uid:
            st.session_state.last_uploaded_id = file_uid
            content = uploaded_txt.getvalue().decode("utf-8-sig", errors="replace")
            st.session_state.script_text = content.strip()
            st.session_state.filename_base = os.path.splitext(uploaded_txt.name)[0]
            st.rerun()

with col_dl_txt:
    st.write("")
    st.write("")
    st.download_button(
        label="💾 下載目前題本 (.txt)",
        data=st.session_state.script_text.encode("utf-8-sig"),
        file_name=f"{st.session_state.filename_base.strip() or '聽力題本'}.txt",
        mime="text/plain",
        use_container_width=True,
    )

# 3. 快捷插入工具列
st.caption("快捷插入標記（點擊會加在腳本最下方，可自由剪下貼到任意位置）：")
btn_cols = st.columns(10)
snippets = [
    ("+叮咚", "\n[叮咚]\n"),
    ("+女聲", "\n女："),
    ("+男聲", "\n男："),
    ("+發問", "\n問："),
    ("+停5秒", "\n[停5秒]\n"),
    ("+停8秒", "\n[停8秒]\n"),
    ("+慢速", "\n# 語速：慢速\n"),
    ("+正常", "\n# 語速：正常\n"),
]
for idx, (label, snip) in enumerate(snippets):
    btn_cols[idx].button(label, on_click=append_snippet, args=(snip,), use_container_width=True)
btn_cols[8].button("範例", on_click=reset_default_script, use_container_width=True)
btn_cols[9].button("清空", on_click=clear_script, use_container_width=True)

# 4. 題本編輯區
st.text_area(
    "聽力題目腳本編輯區",
    key="script_text",
    height=340,
    label_visibility="collapsed",
)

# 5. 生成按鈕與進度回饋
action_col1, action_col2 = st.columns([2, 3])
with action_col1:
    generate_clicked = st.button("▶ 開始生成 MP3 音檔", type="primary", use_container_width=True)

if generate_clicked:
    raw = st.session_state.script_text.strip()
    if not raw:
        st.warning("請先輸入聽力題目內容！")
    else:
        steps, warnings = parse_script_text(raw)
        if warnings:
            with st.expander("⚠️ 格式提醒（仍會繼續生成）", expanded=True):
                for w in warnings:
                    st.write(f"- {w}")

        if not steps:
            st.error("找不到可朗讀的句子，請檢查腳本格式。")
        else:
            progress_bar = st.progress(0.0)
            status_box = st.empty()
            try:
                mp3_data = run_async(synthesize_all_to_bytes(steps, progress_bar, status_box))
                clean_name = re.sub(r'[\\/:*?"<>|]', "_", st.session_state.filename_base.strip() or "TOCFL聽力")
                timestamp = datetime.now().strftime("%Y%m%d_%H%M")
                st.session_state.mp3_bytes = mp3_data
                st.session_state.mp3_filename = f"{clean_name}_{timestamp}.mp3"
                status_box.success(f"✅ 全部完成！共合成 {len(steps)} 個片段，可於下方直接試聽或下載 MP3。")
            except Exception as err:
                status_box.error(f"❌ 生成過程發生錯誤：{err}")

# 6. 線上試聽與 MP3 下載結果區
if st.session_state.mp3_bytes:
    st.divider()
    st.subheader("🎧 生成完成｜立即試聽與下載")
    st.audio(st.session_state.mp3_bytes, format="audio/mp3")
    st.download_button(
        label=f"⬇ 下載 {st.session_state.mp3_filename}",
        data=st.session_state.mp3_bytes,
        file_name=st.session_state.mp3_filename,
        mime="audio/mpeg",
        type="primary",
    )