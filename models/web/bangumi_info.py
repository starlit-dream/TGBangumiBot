from dataclasses import dataclass

@dataclass
class BangumiInfo:
    """
    Bangumi 番剧信息数据模型
    """
    summary: str
    bgmid: str
    air_date: str
    air_day: str
    air_end: str
    website: str
    episode_count: str
    image_url: str
    season: str
    image_path: str = ""
    _temp_dir: str = ""