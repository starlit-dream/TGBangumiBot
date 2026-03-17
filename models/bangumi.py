from aiogram.fsm.state import State, StatesGroup
from typing import List, Dict, Union

class Bangumi(StatesGroup):
    # /add
    waiting_for_bangumi_id = State()
    waiting_for_mikan_id = State()
    # /remove
    waiting_for_remove_bangumi_id = State()
    # /edit - 只有输入新值时需要文字输入
    waiting_for_edit_value = State()
    # /force_dl - 强制下载指定集
    waiting_for_force_dl_ep = State()
    # /set_sub - 字幕组选择（文字输入备用）
    waiting_for_sub_input = State()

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
    "last_sent_hash": ("最近推送 hash（重置进度用）", "str",  ""),
    "sent_hashes":    ("已推送 hash 列表（清空去重）", "list", ""),
}
