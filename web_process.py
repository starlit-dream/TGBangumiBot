import requests
from loguru import logger
from bs4 import BeautifulSoup
from datetime import datetime

def extract_info_from_li(soup, tip_text):
    """
    从页面中提取指定tip_text的<li>元素中的值
    
    :param soup: BeautifulSoup对象
    :param tip_text: 要查找的tip文本内容（如"话数"）
    :return: 提取的值，如果未找到则返回"暂无"
    """
    for li in soup.find_all('li'):
        tip_span = li.find('span', class_='tip')
        if tip_span and tip_text in tip_span.text:
            # 返回<span class="tip">后面的文本内容
            return li.text.replace(tip_span.text, '').strip()
    return "暂无"

def extract_bangumi_info(bgmid, status):
    """
    从Bangumi番组计划的条目页面提取信息
    
    :param bgmid: Bangumi条目页面的URL
    :param status: 当前进度
    :return: 格式化后的信息字符串
    """
    try:
        # 发送HTTP请求获取页面内容
        try:
            response = requests.get(f"https://bgm.tv/subject/{bgmid}", timeout=10)
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            logger.error(f"HTTP请求失败: {e}")
            return f"HTTP请求失败: {e}"
        
        # 解析HTML
        try:
            soup = BeautifulSoup(response.text, 'html.parser')
        except Exception as e:
            logger.error(f"HTML解析失败: {e}")
            return f"HTML解析失败: {e}"
        
        # 提取简介
        try:
            summary_element = soup.find('div', id='subject_summary')
            summary = summary_element.text.strip() if summary_element else "无简介"
        except Exception as e:
            logger.error(f"提取简介失败: {e}")
            summary = "无简介"
        
        # 提取放送开始日期
        air_date = extract_info_from_li(soup, "放送开始")
        
        # 提取放送结束日期
        air_end = extract_info_from_li(soup, "放送结束")
        
        # 提取话数信息
        episode_count = extract_info_from_li(soup, "话数")
        
        # 根据放送开始日期计算季度
        if air_date != "未知":
            try:
                date_obj = datetime.strptime(air_date, "%Y-%m-%d")
                year = date_obj.year
                month = date_obj.month
                if 1 <= month <= 3:
                    season = f"#{year}01冬"
                elif 4 <= month <= 6:
                    season = f"#{year}04春"
                elif 7 <= month <= 9:
                    season = f"#{year}07夏"
                else:
                    season = f"#{year}10秋"
            except ValueError as e:
                logger.error(f"解析日期时出错：{e}")
                season = "未知"
            except Exception as e:
                logger.error(f"计算季度时发生意外错误：{e}")
                season = "未知"
        else:
            season = "未知"
        
        # 提取放送日
        air_day = extract_info_from_li(soup, "放送星期")
        
        # 提取官方网站链接
        try:
            website_element = soup.find('a', class_='website')
            website = website_element['href'] if website_element else ""
        except Exception as e:
            logger.error(f"提取网站链接失败: {e}")
            website = ""
        
        # 构建返回信息
        bgm_info = {
            'summary': summary,
            'bgmid': bgmid,
            'air_date': air_date,
            'air_day': air_day,
            'air_end': air_end,
            'website': website,
            'episode_count': episode_count
        }
        
        # 格式化输出
        info_str = (
            f"季度： {season}\n"
            f"简介：{bgm_info['summary']}\n"
            f"Bangumi：{bgm_info['bgmid']}  \n"
            f"放送开始：{bgm_info['air_date']}\n"
            f"放送日： #{bgm_info['air_day']}\n"
            f"话数： {bgm_info['episode_count']}\n"
            f"当前进度：{status}\n"
            f"放送结束：{bgm_info['air_end']}\n"
            f"官方网站：{bgm_info['website']}\n"
        )
        
        return info_str
    except Exception as e:
        return f"提取信息时出错：{e}"

# 示例用法
if __name__ == "__main__":
    url = "https://bgm.tv/subject/524707"  # 替换为实际的Bangumi条目URL
    status = "已完结"  # 替换为实际进度
    print(extract_bangumi_info(url, status))