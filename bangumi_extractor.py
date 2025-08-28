import requests
from bs4 import BeautifulSoup
from datetime import datetime

def extract_bangumi_info(url, status):
    """
    从Bangumi番组计划的条目页面提取信息
    
    :param url: Bangumi条目页面的URL
    :param status: 当前进度
    :return: 格式化后的信息字符串
    """
    try:
        # 发送HTTP请求获取页面内容
        response = requests.get(url)
        response.raise_for_status()
        
        # 解析HTML
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # 提取简介
        summary_element = soup.find('div', id='subject_summary')
        summary = summary_element.text.strip() if summary_element else "无简介"
        
        # 提取放送开始日期（从<li class>元素）
        air_date_element = soup.find('li', class_='info_li').find('span', class_='tip')
        air_date = air_date_element.text.strip() if air_date_element else "未知"
        
        # 根据放送开始日期计算季度
        if air_date != "未知":
            try:
                date_obj = datetime.strptime(air_date, "%Y-%m-%d")
                month = date_obj.month
                if 1 <= month <= 3:
                    season = f"{date_obj.year}冬季"
                elif 4 <= month <= 6:
                    season = f"{date_obj.year}春季"
                elif 7 <= month <= 9:
                    season = f"{date_obj.year}夏季"
                else:
                    season = f"{date_obj.year}秋季"
            except ValueError:
                season = "未知"
        else:
            season = "未知"
        
        # 提取放送日（从<li class>元素）
        air_day_element = soup.find('li', class_='info_li').find('span', class_='weekday')
        air_day = air_day_element.text.strip() if air_day_element else "未知"
        
        # 提取官方网站链接
        website_element = soup.find('a', class_='website')
        website = website_element['href'] if website_element else ""
        
        # 构建返回信息
        bgm_info = {
            'summary': summary,
            'url': url,
            'air_date': air_date,
            'air_day': air_day,
            'website': website
        }
        
        # 格式化输出
        info_str = (
            f"季度： {season}\n"
            f"（引用）简介：{bgm_info['summary']}（引用结束）\n"
            f"Bangumi：{bgm_info['url']}  \n"
            f"放送开始：{bgm_info['air_date']}\n"
            f"放送日： #{bgm_info['air_day']}\n"
            f"当前进度：{status}\n"
            f"放送结束：{''}\n"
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