from __future__ import annotations

import re
import zipfile
from html import escape
from pathlib import Path

from bs4 import BeautifulSoup

from app.kindle.names import read_zip_entry
from app.kindle.optimize import PRESETS, default_preset
from app.words import _epub_html_files, extract_text, find_calibre

_DEMO = (
    '<hr>'
    '<div class="sample-note">排版示例</div>'
    '<p>这是一段用于对比排版效果的中文示例。行距、段距、首行缩进和两端对齐的变化，'
    '会直接影响长段落阅读时的呼吸感。你可以切换上方预设，观察同一段文字的不同密度。</p>'
    '<p>“如果一本书读起来让人喘不过气，问题往往不在文字，而在排版。”这是一句对话示例，'
    '用来观察引号、标点和行距在 Kindle 屏幕上的实际表现。</p>'
    '<blockquote>引用段落用来检查左边距、段间距和引用样式。它通常比正文更轻，也更需要留白。</blockquote>'
    '<p class="list-item">• 列表示例一：检查项目符号与正文的间距。</p>'
    '<p class="list-item">• 列表示例二：检查多行列表在窄屏上的换行。</p>'
)


def _fallback_body() -> str:
    return (
        '<p>这里显示的是排版示例。导入或扫描一本书后，预览会优先使用该书的正文内容。</p>'
        '<p>Kindle 的最终排版仍由设备固件决定，本预览用于对比预设之间的差异。</p>'
    )


def _epub_body(path: Path, max_chars: int) -> str:
    parts: list[str] = []
    total = 0
    try:
        with zipfile.ZipFile(path) as archive:
            names = _epub_html_files(archive)
            skip = ('imprint', 'copyright', 'titlepage', 'title-page', 'toc', 'nav', 'colophon', 'dedication')
            preferred = [name for name in names if not any(token in name.lower() for token in skip)]
            for name in (preferred or names)[:4]:
                try:
                    content = read_zip_entry(archive, name, max_bytes=5 * 1024 * 1024).decode(
                        'utf-8', 'ignore',
                    )
                except (KeyError, ValueError):
                    continue
                soup = BeautifulSoup(content, 'html.parser')
                for tag in soup(['script', 'style', 'nav']):
                    tag.decompose()
                body = soup.body or soup
                for tag in body.find_all(['h1', 'h2', 'h3', 'p', 'blockquote', 'li']):
                    if tag.name == 'p' and tag.find_parent(['blockquote', 'li']) is not None:
                        continue
                    text = re.sub(r'\s+', ' ', tag.get_text(' ', strip=True)).strip()
                    if not text:
                        continue
                    if tag.name in {'h1', 'h2', 'h3'}:
                        parts.append(f'<{tag.name}>{escape(text)}</{tag.name}>')
                    elif tag.name == 'blockquote':
                        parts.append(f'<blockquote>{escape(text)}</blockquote>')
                    elif tag.name == 'li':
                        parts.append(f'<p class="list-item">• {escape(text)}</p>')
                    else:
                        parts.append(f'<p>{escape(text)}</p>')
                    total += len(text)
                    if total >= max_chars:
                        break
                if total >= max_chars:
                    break
    except (OSError, ValueError, zipfile.BadZipFile):
        return ''
    return ''.join(parts)


def _text_body(path: Path, max_chars: int) -> str:
    text = extract_text(path, find_calibre()) or ''
    if not text.strip():
        return ''
    paragraphs = [re.sub(r'\s+', ' ', item).strip() for item in re.split(r'\n{2,}', text)]
    paragraphs = [item for item in paragraphs if item]
    if len(paragraphs) < 2:
        lines = [re.sub(r'\s+', ' ', item).strip() for item in text.splitlines()]
        paragraphs = [item for item in lines if item]
    parts: list[str] = []
    total = 0
    for item in paragraphs:
        parts.append(f'<p>{escape(item)}</p>')
        total += len(item)
        if total >= max_chars:
            break
    return ''.join(parts)


def extract_preview_body(path: str | Path, title: str, authors: str,
                         max_chars: int = 2600) -> str:
    source = Path(path)
    content = ''
    if str(path or '').strip() and source.is_file():
        try:
            if source.suffix.lower() == '.epub':
                content = _epub_body(source, max_chars)
            else:
                content = _text_body(source, max_chars)
        except Exception:
            content = ''
    if not content:
        content = _fallback_body()
    header = (
        f'<h1>{escape(title or source.stem)}</h1>'
        f'<p class="byline">{escape(authors or "未知作者")}</p>'
    )
    return header + content + _DEMO


def render_preview_html(body_html: str, preset_id: str) -> str:
    preset = PRESETS.get(str(preset_id or '').strip()) or PRESETS[default_preset()]
    align = 'justify' if preset.get('justify') else 'left'
    css = [
        'html,body{margin:0;padding:0;}',
        'body{max-width:680px;margin:0 auto;padding:32px 40px 48px;'
        'background:#fbfaf7;color:#1f1f1f;font-size:18px;line-height:1.6;'
        f'text-align:{align};font-family:"Songti SC","Noto Serif CJK SC",'
        '"Source Han Serif SC","STSong",serif;-webkit-font-smoothing:antialiased;}',
        'h1{font-size:1.55em;text-align:center;margin:0 0 .18em;font-weight:600;}',
        'h2,h3{font-size:1.2em;margin:1.2em 0 .4em;}',
        '.byline{text-align:center;color:#7a7469;font-size:.82em;margin:0 0 2em;}',
        'p{margin:.55em 0;text-indent:0;}',
        'blockquote{margin:1em 0;padding:.15em 0 .15em 1em;border-left:3px solid #d8d2c6;color:#5f5a52;}',
        '.list-item{text-indent:0;margin:.2em 0;}',
        'hr{border:none;border-top:1px solid #e4dfd5;margin:1.8em 0 1em;}',
        '.sample-note{color:#8c8579;font-size:.78em;letter-spacing:.08em;margin-bottom:.6em;}',
        'img{max-width:100%;height:auto;}',
    ]
    if preset.get('css'):
        css.append(str(preset['css']))
    if preset_id == 'compact':
        css.append('p{margin:0;text-indent:1.5em;}')
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<style>{"".join(css)}</style></head><body>{body_html}</body></html>'
    )
