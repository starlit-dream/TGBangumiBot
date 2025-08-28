import requests
from bs4 import BeautifulSoup
from datetime import datetime
from loguru import logger

class BangumiInfoExtractor:
    @staticmethod
    def extract_image_url(soup):
        """
        从页面中提取封面图片的URL
        
        :param soup: BeautifulSoup对象
        :return: 封面图片的URL，如果未找到则返回空字符串
        """
        try:
            image_element = soup.find('img', class_='cover')
            return image_element['src'] if image_element else ""
        except Exception as e:
            logger.error(f"提取图片URL失败: {e}")
            return ""

    @staticmethod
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
                return li.text.replace(tip_span.text, '').strip()
        return "暂无"

    @staticmethod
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
            air_date = BangumiInfoExtractor.extract_info_from_li(soup, "放送开始")
            
            # 提取放送结束日期
            air_end = BangumiInfoExtractor.extract_info_from_li(soup, "放送结束")
            
            # 提取话数信息
            episode_count = BangumiInfoExtractor.extract_info_from_li(soup, "话数")
            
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
            air_day = BangumiInfoExtractor.extract_info_from_li(soup, "放送星期")
            
            # 提取官方网站链接
            try:
                website_element = soup.find('a', class_='website')
                website = website_element['href'] if website_element else ""
            except Exception as e:
                logger.error(f"提取网站链接失败: {e}")
                website = ""
            
            # 提取封面图片URL
            image_url = BangumiInfoExtractor.extract_image_url(soup)
            
            return {
                'summary': summary,
                'bgmid': bgmid,
                'air_date': air_date,
                'air_day': air_day,
                'air_end': air_end,
                'website': website,
                'episode_count': episode_count,
                'image_url': image_url,
                'season': season
            }
        except Exception as e:
            logger.error(f"提取信息时出错：{e}")
            return None