from aiogram.fsm.state import State, StatesGroup
from typing import List, Dict, Union

class Bangumi(StatesGroup):
    waiting_for_bangumi_id = State()
    waiting_for_mikan_id = State()
    waiting_for_main_name = State()
    waiting_for_name_tags = State()
    waiting_for_sub_group = State()
    waiting_for_format = State()
    waiting_for_ext_info = State()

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
    "active": True
}