"""界面展示用的文本格式化。"""
import re


def display_title(title: str) -> str:
    """豆瓣标题常是「中文 / 原文」，界面只显示中文部分。"""
    text = re.sub(r'\s+', ' ', title or '').strip()
    if ' / ' in text:
        text = text.split(' / ')[0].strip()
    return text


def item_summary(item) -> str:
    """豆列/计划条目没有个人短评或说明时，回退到豆瓣简介（及关联记录简介）。"""
    keys = item.keys() if hasattr(item, 'keys') else ()
    for key in ('summary', 'read_summary'):
        if key in keys:
            text = (item[key] or '').strip()
            if text:
                return text
    return ''
