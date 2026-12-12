from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from app.kindle.names import subprocess_kwargs
from app.words import find_calibre

Progress = Callable[[int, str], None]

PRESETS = {
    'clean': {
        'name': '原样转换（仅清理样式）',
        'css': '',
        'justify': False,
        'remove_spacing': False,
        'line_height': '保持原书',
        'indent': '保持原书',
        'spacing': '保持原书',
    },
    'readable': {
        'name': '护眼（推荐）',
        'css': 'body{line-height:1.65;} p{margin:0.35em 0;text-indent:2em;}',
        'justify': True,
        'remove_spacing': False,
        'line_height': '1.65',
        'indent': '2em',
        'spacing': '0.35em',
    },
    'compact': {
        'name': '紧凑',
        'css': 'body{line-height:1.45;}',
        'justify': True,
        'remove_spacing': True,
        'line_height': '1.45',
        'indent': '1.5em',
        'spacing': '0',
    },
    'loose': {
        'name': '宽松',
        'css': 'body{line-height:1.8;} p{margin:0.6em 0;text-indent:2em;}',
        'justify': True,
        'remove_spacing': False,
        'line_height': '1.8',
        'indent': '2em',
        'spacing': '0.6em',
    },
}


class OptimizationError(Exception):
    pass


def preset_items() -> list[tuple[str, str]]:
    return [(key, value['name']) for key, value in PRESETS.items()]


def default_preset() -> str:
    return 'readable'


def preset_summary(preset_id: str) -> str:
    preset = PRESETS.get(str(preset_id or '').strip()) or PRESETS[default_preset()]
    if preset_id == 'clean':
        return '保持原书行距、段距与缩进，只清理硬编码字体和颜色。'
    align = '是' if preset.get('justify') else '否'
    return (
        f'行高 {preset.get("line_height")} · 首行缩进 {preset.get("indent")} · '
        f'段距 {preset.get("spacing")} · 两端对齐：{align}'
    )


def optimize_book(source_path: str | Path, output_path: str | Path, preset_id: str,
                  calibre: str = '', progress: Optional[Progress] = None,
                  title: str = '', authors: str = '', cover_path: str = '',
                  cancel: Optional[threading.Event] = None) -> Path:
    source = Path(source_path).expanduser().resolve()
    output = Path(output_path).expanduser().resolve()
    if not source.is_file():
        raise OptimizationError(f'源文件不存在：{source}')
    if source.suffix.lower() == '.pdf':
        raise OptimizationError('PDF 是固定版式，请直接发送原文件，不做重排。')
    preset = PRESETS.get(str(preset_id or '').strip()) or PRESETS[default_preset()]
    executable = calibre or find_calibre()
    if not executable:
        raise OptimizationError('未检测到 Calibre，请先在「应用设置」中安装 Calibre。')
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f'{output.stem}.part{output.suffix}')
    temporary.unlink(missing_ok=True)
    command = [
        executable, str(source), str(temporary),
        '--output-profile', 'kindle',
        '--filter-css', 'font-family,color,background-color',
    ]
    if title.strip():
        command.extend(['--title', title.strip()])
    if authors.strip():
        command.extend(['--authors', authors.strip()])
    cover = Path(cover_path) if cover_path else None
    if cover is not None and cover.is_file():
        command.extend(['--cover', str(cover)])
    if preset.get('css'):
        command.extend(['--extra-css', str(preset['css'])])
    if preset.get('justify'):
        command.extend(['--change-justification', 'justify'])
    if preset.get('remove_spacing'):
        command.append('--remove-paragraph-spacing')
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            **subprocess_kwargs(),
        )
    except OSError as exc:
        raise OptimizationError(f'无法启动 Calibre 转换进程：{exc}') from exc

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        try:
            process.kill()
        except OSError:
            pass

    timer = threading.Timer(600, _on_timeout)
    timer.start()
    last_percent = 0
    output_tail = ''
    succeeded = False
    try:
        if process.stdout is not None:
            for line in process.stdout:
                if cancel is not None and cancel.is_set():
                    process.kill()
                    raise OptimizationError('转换已取消。')
                text = line.strip()
                if not text:
                    continue
                output_tail = text
                match = re.search(r'(\d{1,3})\s*%', text)
                if match:
                    percent = min(100, max(last_percent, int(match.group(1))))
                    last_percent = percent
                if progress:
                    progress(last_percent, text)
        process.wait(timeout=600)
        if timed_out.is_set():
            raise OptimizationError('Calibre 转换超时，请检查文件或稍后重试。')
        if cancel is not None and cancel.is_set():
            raise OptimizationError('转换已取消。')
        if process.returncode != 0:
            detail = output_tail[-500:] if output_tail else f'退出码 {process.returncode}'
            raise OptimizationError(f'Calibre 转换失败：{detail}')
        if not temporary.exists() or temporary.stat().st_size <= 0:
            raise OptimizationError('Calibre 没有生成有效的 AZW3 文件。')
        os.replace(temporary, output)
        succeeded = True
    except subprocess.TimeoutExpired as exc:
        process.kill()
        raise OptimizationError('Calibre 转换超时，请检查文件或稍后重试。') from exc
    finally:
        timer.cancel()
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except Exception:
                pass
        if not succeeded:
            temporary.unlink(missing_ok=True)
    if progress:
        progress(100, '转换完成')
    return output
