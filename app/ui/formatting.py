"""界面展示用的文本格式化。"""
from datetime import datetime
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


def format_note_time(value: str) -> str:
    """笔记时间统一显示为 `YYYY-MM-DD HH:MM`，兼容 ISO 带时区与旧空格格式。"""
    text = str(value or '').strip()
    if not text:
        return ''
    match = re.match(
        r'^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})', text)
    if match:
        year, month, day, hour, minute = match.groups()
        return f'{year}-{month}-{day} {hour}:{minute}'
    return text


def export_markdown_name(title: str, fallback: str = '笔记', date: str = '') -> str:
    """笔记导出文件名：`书名 - 日期.md`（清洗文件名非法字符）。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', display_title(title))
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().strip('.')
    cleaned = cleaned[:80].strip().strip('.') or fallback
    stamp = date or datetime.now().strftime('%Y-%m-%d')
    return f'{cleaned} - {stamp}.md'
