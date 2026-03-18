from aiogram.fsm.state import State, StatesGroup
from typing import List, Dict, Union

class Bangumi(StatesGroup):
    # /add
    waiting_for_bangumi_id = State()
    waiting_for_mikan_id = State()
    # /remove
    waiting_for_remove_bangumi_id = State()
    # /edit
    waiting_for_edit_value = State()
    # /force_dl
    waiting_for_force_dl_ep = State()
    # /set_sub
    waiting_for_sub_input = State()
    # /search
    waiting_for_search_keyword = State()
    # Mikan 手动输入兜底
    waiting_for_mikan_id_manual = State()
    # PikPak encoded_token 手动输入
    waiting_for_pikpak_token = State()
    # /s /bangumisearch 只读搜索
    waiting_for_bangumisearch_keyword = State()
    # 字幕组多选流程
    waiting_for_sub_manual_input = State()  # 手动输入新字幕组名
    # 手动上传文件→发布到频道
    waiting_for_upload_file_bgm_id = State()
    waiting_for_upload_file_ep = State()
    waiting_for_upload_file = State()
    # 撤回单集发布
    waiting_for_revoke_ep = State()

# 番剧数据结构
default_bangumi_data = {
    "bgmid": "",
    "mikanid": "",
    "mainname": "",
    "nametag": [],
    "sub": "",
    "sublang": [],
    "format": [],
    "extinf": [],
    "ep": 0,
    "epid": [],
    "nowep": 0,
    "active": True,
    "prefer_res": "",          # 偏好分辨率，如 1080P/720P
    "prefer_batch": False,     # 是否优先全集包
    "pikpak_enabled": False,   # 是否启用 PikPak 下载
    # 频道消息记录
    "radio_msg1_id": 0,       # 合集频道第一条消息 ID（封面+信息）
    "radio_msg2_id": 0,       # 合集频道第二条消息 ID（集数列表）
    "ep_message_ids": {},     # {"1": file_channel_message_id, ...}
    "episodes_cache": [],     # bgm API 返回的集数列表缓存
    "episodes_cache_at": "",  # 缓存时间戳
}

# 可编辑字段定义：字段名 -> (说明, 类型, 示例)
EDITABLE_FIELDS: dict[str, tuple[str, str, str]] = {
    "mainname":       ("番剧名称",                   "str",  "葬送的芙莉莲"),
    "mikanid":        ("Mikan ID",                   "int",  "3143"),
    "ep":             ("总集数",                     "int",  "28"),
    "nowep":          ("已推送集数",                 "int",  "12"),
    "sub":            ("字幕组",                     "str",  "桜都字幕组"),
    "sublang":        ("字幕语言",                   "list", "CHS, CHT"),
    "format":         ("格式标签",                   "list", "MP4, H264, AAC"),
    "nametag":        ("名称标签",                   "list", "葬送的芙莉莲, Frieren"),
    "extinf":         ("扩展信息",                   "list", "自定义标签1, 标签2"),
    "active":         ("是否启用",                   "bool", "true 或 false"),
    "prefer_res":     ("偏好分辨率",                 "str",  "1080P"),
    "prefer_batch":   ("优先全集包",                 "bool", "false"),
    "pikpak_enabled": ("启用 PikPak 下载",           "bool", "false"),
    "last_sent_hash": ("最近推送 hash（重置进度用）", "str",  ""),
    "sent_hashes":    ("已推送 hash 列表（清空去重）", "list", ""),
}
