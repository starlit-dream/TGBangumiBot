from services.web.bangumi_info_extractor import BangumiInfoExtractor
from services.web.image_downloader import ImageDownloader
from models.web.bangumi_info import BangumiInfo
import tempfile
import os
from loguru import logger

def extract_bangumi_info(bgmid, status):
    """
    从Bangumi番组计划的条目页面提取信息
    
    :param bgmid: Bangumi subject id（数字）或条目 URL
    :param status: 当前进度
    :return: 格式化后的信息字符串
    """
    try:
        # 提取信息
        info = BangumiInfoExtractor.extract_bangumi_info(bgmid, status)
        if not info:
            return "提取信息失败"
        
        # 下载图片
        temp_dir = tempfile.mkdtemp()
        info["image_path"] = ImageDownloader.download_image(info["image_url"], temp_dir)
        info["_temp_dir"] = temp_dir
        
        # 格式化输出
        info_str = (
            f"季度： {info['season']}\n"
            f"简介：{info['summary']}\n"
            f"Bangumi：{info['bgmid']}  \n"
            f"放送开始：{info['air_date']}\n"
            f"放送日： #{info['air_day']}\n"
            f"话数： {info['episode_count']}\n"
            f"当前进度：{status}\n"
            f"放送结束：{info['air_end']}\n"
            f"官方网站：{info['website']}\n"
            f"封面图片：{info['image_path']}\n"
        )
        
        # 清理临时文件
        ImageDownloader.cleanup_temp_dir(temp_dir)
        
        return info_str
    except Exception as e:
        logger.error(f"提取信息时出错：{e}")
        return f"提取信息时出错：{e}"

# 示例用法
if __name__ == "__main__":
    url = "https://bgm.tv/subject/524707"  # 也可以直接传 subject id（数字）
    status = "已完结"  # 替换为实际进度
    print(extract_bangumi_info(url, status))
