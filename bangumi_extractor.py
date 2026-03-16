from services.web.bangumi_info_extractor import BangumiInfoExtractor


def extract_bangumi_info(url_or_id, status):
    """
    使用 Bangumi API v0 获取条目信息（替代 bgm.tv 网页爬虫）。

    :param url_or_id: Bangumi subject id（数字）或条目 URL
    :param status: 当前进度
    :return: 格式化后的信息字符串
    """
    info = BangumiInfoExtractor.extract_bangumi_info(url_or_id, status)
    if not info:
        return "提取信息失败"

    bgm_url = f"https://bgm.tv/subject/{info['bgmid']}"
    info_str = (
        f"季度： {info['season']}\n"
        f"（引用）简介：{info['summary']}（引用结束）\n"
        f"Bangumi：{bgm_url}  \n"
        f"放送开始：{info['air_date']}\n"
        f"放送日： #{info['air_day']}\n"
        f"当前进度：{status}\n"
        f"放送结束：{info['air_end']}\n"
        f"官方网站：{info['website']}\n"
    )
    return info_str


if __name__ == "__main__":
    url = "https://bgm.tv/subject/524707"  # 也可以直接传 subject id（数字）
    status = "已完结"
    print(extract_bangumi_info(url, status))

