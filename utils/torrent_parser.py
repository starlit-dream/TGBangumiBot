"""
torrent_parser.py
~~~~~~~~~~~~~~~~~~
解析种子/磁力标题，提取关键信息：
- 字幕组
- 集数（支持单集/范围/全集/OVA/SP/特别篇）
- 字幕语言（CHS/CHT/JPN/ENG/双语等）
- 分辨率（1080p/720p/4K等）
- 视频编码（H264/H265/HEVC/AVC等）
- 音频编码（AAC/FLAC/AC3等）
- 封装格式（MP4/MKV等）
- 是否为全集包
"""
import re
from dataclasses import dataclass, field


@dataclass
class TorrentInfo:
    title: str = ""           # 原始标题
    sub_group: str = ""       # 字幕组
    ep_start: int = -1        # 起始集数（-1 表示未知）
    ep_end: int = -1          # 结束集数（单集时 == ep_start）
    is_batch: bool = False    # 是否为全集包
    is_ova: bool = False      # 是否为 OVA
    is_sp: bool = False       # 是否为 SP/特别篇
    langs: list[str] = field(default_factory=list)   # 字幕语言列表
    resolution: str = ""      # 分辨率
    video_codec: str = ""     # 视频编码
    audio_codec: str = ""     # 音频编码
    container: str = ""       # 封装格式
    source: str = ""          # 来源（WEB-DL/BDRip等）


# ── 语言映射 ──────────────────────────────────────────────────────────────────
_LANG_PATTERNS: list[tuple[str, str]] = [
    # 双语/多语（优先匹配）
    (r"(?:简繁|繁简|CHS[_&+]CHT|CHT[_&+]CHS|BIG5[_&+]GB|GB[_&+]BIG5)",  "CHS+CHT"),
    (r"(?:中日|日中|CHS[_&+]JP|JP[_&+]CHS|简日|日简)",                    "CHS+JP"),
    (r"(?:繁日|日繁|CHT[_&+]JP|JP[_&+]CHT)",                              "CHT+JP"),
    (r"(?:中英|英中|CHS[_&+]ENG|ENG[_&+]CHS)",                            "CHS+ENG"),
    # 单语（加词边界，避免误匹配 JPSC / DISC 等）
    (r"(?:简体|简中|\bCHS\b|\bGB\b|\bSC\b)",     "CHS"),
    (r"(?:繁體|繁体|繁中|\bCHT\b|\bBIG5\b|\bTC\b)", "CHT"),
    (r"(?:\bJPN\b|\bJP\b|日语|日文)",  "JP"),
    (r"(?:\bENG\b|英语|英文)",         "ENG"),
    # 多字幕内嵌/内封（作为额外标记，可选）
    (r"(?:内嵌|内封|多字幕|ASSx2|双内嵌|双语字幕)",   "EMBED"),
]

# ── 分辨率 ────────────────────────────────────────────────────────────────────
_RES_PATTERNS = [
    (r"(?:4K|2160[pP]|UHD)",  "4K"),
    (r"1080[pP]",              "1080p"),
    (r"720[pP]",               "720p"),
    (r"480[pP]",               "480p"),
    (r"576[pP]",               "576p"),
]

# ── 视频编码 ──────────────────────────────────────────────────────────────────
_VCODEC_PATTERNS = [
    (r"(?:HEVC|H\.?265|x265|H265)", "H265"),
    (r"(?:AVC|H\.?264|x264|H264)",  "H264"),
    (r"AV1",                         "AV1"),
    (r"VP9",                         "VP9"),
]

# 规范化后的视频编码别名集合，用于外部格式匹配时扩展关键字
_VCODEC_ALIASES: dict[str, set[str]] = {
    "H265": {"HEVC", "H265", "X265", "H.265"},
    "H264": {"H264", "AVC", "X264", "H.264"},
}

# ── 音频编码 ──────────────────────────────────────────────────────────────────
_ACODEC_PATTERNS = [
    (r"FLAC",        "FLAC"),
    (r"(?:AAC|M4A)", "AAC"),
    (r"AC3",         "AC3"),
    (r"DTS",         "DTS"),
    (r"MP3",         "MP3"),
    (r"OPUS",        "OPUS"),
]

# ── 来源 ──────────────────────────────────────────────────────────────────────
_SOURCE_PATTERNS = [
    (r"(?:WEB-DL|WebDL|WEBRip|WebRip)", "WEB"),
    (r"(?:BDRip|BD|BluRay|Blu-Ray)",    "BD"),
    (r"(?:DVDRip|DVD)",                  "DVD"),
    (r"(?:HDTV|TV)",                     "TV"),
    (r"Baha",                            "Baha"),
    (r"(?:CR|Crunchyroll)",              "CR"),
    (r"(?:B-Global|Bilibili)",           "Bilibili"),
    (r"(?:Netflix|NF)",                  "Netflix"),
]

# ── 封装格式 ──────────────────────────────────────────────────────────────────
_CONTAINER_PATTERNS = [
    (r"\.mkv$", "MKV"),
    (r"\.mp4$", "MP4"),
    (r"\bMKV\b", "MKV"),
    (r"\bMP4\b", "MP4"),
]

# ── 全集/批量关键词 ───────────────────────────────────────────────────────────
_BATCH_PATTERNS = [
    r"全集", r"合集", r"BATCH", r"COMPLETE",
    r"\d+[-~～到]\d+",   # 集数范围如 01-12
    r"01[-~](?:END|FIN)",
]

# ── OVA/SP ────────────────────────────────────────────────────────────────────
_OVA_PATTERN = re.compile(r"\bOVA\b", re.IGNORECASE)
_SP_PATTERN  = re.compile(r"\b(?:SP|SPECIAL|特别篇|特典|OAD)\b", re.IGNORECASE)


def parse_torrent_title(title: str) -> TorrentInfo:
    """
    解析种子标题，返回 TorrentInfo。
    支持常见格式：
      [字幕组] 番名 - 01 [1080p][CHS+CHT][H265 AAC][MKV]
      [字幕组][番名][01][1080p][CHS][MP4]
      [字幕组] 番名 全集 [720p][CHS]
    """
    info = TorrentInfo(title=title)

    # ── 字幕组（第一个方括号内容）────────────────────────────────────────────
    sub_match = re.match(r"^\[([^\]]+)\]", title.strip())
    if sub_match:
        info.sub_group = sub_match.group(1).strip()

    # ── OVA / SP ──────────────────────────────────────────────────────────────
    info.is_ova = bool(_OVA_PATTERN.search(title))
    info.is_sp  = bool(_SP_PATTERN.search(title))

    # ── 全集包 ────────────────────────────────────────────────────────────────
    for pat in _BATCH_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.is_batch = True
            break

    # ── 集数范围（全集包）─────────────────────────────────────────────────────
    range_match = re.search(r"(\d{1,3})\s*[-~～到]\s*(\d{1,3})", title)
    if range_match:
        info.ep_start = int(range_match.group(1))
        info.ep_end   = int(range_match.group(2))
        info.is_batch = True

    # ── 单集集数 ──────────────────────────────────────────────────────────────
    if info.ep_start < 0:
        # 优先级：
        #   1) [01]/[12]/[01v2] 这类方括号数字（Mikan 最常见格式）
        #   2) “第01话”
        #   3) EP01 / EP.1
        #   4) E01 / E12
        #   5) "- 01" 或空格+01 这类较模糊的格式
        ep_patterns = [
            r"\[(\d{1,3})(?:v\d)?\]",
            r"第\s*(\d{1,3})\s*[话集回]?",
            r"EP\.?\s*(\d{1,3})",
            r"E(\d{2,3})(?:\b|_)",
            r"[-\s_]\s*(\d{1,3})(?:\.5)?\s*(?:END)?\s*(?:\[|$|\s)",
            r"\s(\d{2,3})(?:v\d)?(?:\s|\[|$)",
        ]
        for pat in ep_patterns:
            m = re.search(pat, title, re.IGNORECASE)
            if m:
                ep = int(m.group(1))
                if 0 < ep < 1000:  # 排除年份等误匹配
                    info.ep_start = ep
                    info.ep_end   = ep
                    break

    # ── 语言 ──────────────────────────────────────────────────────────────────
    for pat, lang in _LANG_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            if lang not in info.langs:
                info.langs.append(lang)

    # ── 分辨率 ────────────────────────────────────────────────────────────────
    for pat, res in _RES_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.resolution = res
            break

    # ── 视频编码 ──────────────────────────────────────────────────────────────
    for pat, codec in _VCODEC_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.video_codec = codec
            break

    # ── 音频编码 ──────────────────────────────────────────────────────────────
    for pat, codec in _ACODEC_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.audio_codec = codec
            break

    # ── 来源 ──────────────────────────────────────────────────────────────────
    for pat, src in _SOURCE_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.source = src
            break

    # ── 封装格式 ──────────────────────────────────────────────────────────────
    for pat, fmt in _CONTAINER_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            info.container = fmt
            break

    return info


def is_single_episode(info: TorrentInfo) -> bool:
    """是否为单集（非全集包，非OVA/SP，有明确集数）。"""
    return not info.is_batch and info.ep_start > 0


def episode_matches(info: TorrentInfo, target_ep: int) -> bool:
    """判断解析结果是否包含目标集数。"""
    if info.is_batch and info.ep_start > 0 and info.ep_end > 0:
        return info.ep_start <= target_ep <= info.ep_end
    return info.ep_start == target_ep


def lang_summary(info: TorrentInfo) -> str:
    """返回语言摘要字符串，如 'CHS+CHT' 或 'CHS'。"""
    return "+".join(info.langs) if info.langs else ""
