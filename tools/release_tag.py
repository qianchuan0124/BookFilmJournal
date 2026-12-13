#!/usr/bin/env python3
"""一键重建并推送版本标签以触发 GitHub Actions 自动打包与发布。

用法：
  python3 tools/release_tag.py                # 读取 app/config.py 的 APP_VERSION，生成 v<version>
  python3 tools/release_tag.py v0.1.2         # 指定标签名（若不带 v 前缀会自动补上）
  python3 tools/release_tag.py --allow-dirty  # 允许工作区有未提交改动
  python3 tools/release_tag.py --dry-run      # 仅检查状态与即将执行的步骤，不修改标签
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_git(args: list[str], *, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['git', *args],
        cwd=ROOT,
        text=True,
        capture_output=capture,
    )


def read_app_version() -> str:
    sys.path.insert(0, str(ROOT))
    from app.config import APP_VERSION

    version = str(APP_VERSION).strip()
    if not version:
        raise RuntimeError('app/config.py 中缺少 APP_VERSION')
    return version


def parse_args(argv: list[str]) -> tuple[str, bool, bool]:
    raw_tag = ''
    allow_dirty = False
    dry_run = False

    for arg in argv:
        if arg == '--allow-dirty':
            allow_dirty = True
        elif arg == '--dry-run':
            dry_run = True
        elif arg in ('-h', '--help'):
            print(__doc__.strip())
            raise SystemExit(0)
        elif arg.startswith('-'):
            raise RuntimeError(f'未知参数：{arg}')
        elif not raw_tag:
            raw_tag = arg.strip()
        else:
            raise RuntimeError(f'多余参数：{arg}')

    base = raw_tag or read_app_version()
    tag = base if base.startswith('v') else f'v{base}'
    return tag, allow_dirty, dry_run


def main() -> None:
    tag, allow_dirty, dry_run = parse_args(sys.argv[1:])

    status_res = run_git(['status', '--porcelain'], capture=True)
    if status_res.returncode != 0:
        raise RuntimeError((status_res.stderr or '').strip() or '检查 git 工作区状态失败')
    dirty_output = (status_res.stdout or '').strip()
    if dirty_output and not allow_dirty:
        print(
            '[release:tag] 工作区存在未提交改动，请先 git commit（否则新标签不会包含这些改动）：',
            file=sys.stderr,
        )
        print(dirty_output, file=sys.stderr)
        print(
            '如确认不需要提交当前改动，可附加参数：python3 tools/release_tag.py --allow-dirty',
            file=sys.stderr,
        )
        raise SystemExit(1)

    head_res = run_git(['rev-parse', '--short', 'HEAD'], capture=True)
    if head_res.returncode != 0:
        raise RuntimeError((head_res.stderr or '').strip() or '读取当前 HEAD 失败')
    head_sha = head_res.stdout.strip()
    print(f'[release:tag] 目标标签：{tag} -> HEAD ({head_sha})')

    local_exists = (
        run_git(['rev-parse', '-q', '--verify', f'refs/tags/{tag}'], capture=True).returncode == 0
    )
    remote_check = run_git(
        ['ls-remote', '--exit-code', '--tags', 'origin', f'refs/tags/{tag}'],
        capture=True,
    )
    if remote_check.returncode not in (0, 2):
        raise RuntimeError(
            (remote_check.stderr or '').strip()
            or f'查询远端标签失败（exit {remote_check.returncode}）'
        )
    remote_exists = remote_check.returncode == 0

    notes_file = ROOT / 'docs' / 'releases' / f'{tag}.md'
    if dry_run:
        print(
            f'[release:tag] (dry-run) 本地标签存在：{local_exists}；远端标签存在：{remote_exists}'
        )
        print(
            f'[release:tag] (dry-run) 标签说明文件：{notes_file.relative_to(ROOT) if notes_file.is_file() else "无（将使用标签名作为说明）"}'
        )
        print('[release:tag] (dry-run) 未执行任何修改。')
        return

    if local_exists:
        print(f'[release:tag] 删除本地旧标签 {tag}...')
        if run_git(['tag', '-d', tag]).returncode != 0:
            raise SystemExit(1)

    if remote_exists:
        print(f'[release:tag] 删除远端旧标签 {tag}...')
        if run_git(['push', 'origin', '--delete', tag]).returncode != 0:
            raise SystemExit(1)

    print(f'[release:tag] 创建并推送标签 {tag}...')
    tag_cmd = (
        ['tag', '-a', tag, '-F', str(notes_file)]
        if notes_file.is_file()
        else ['tag', '-a', tag, '-m', tag]
    )
    if notes_file.is_file():
        print(f'[release:tag] 使用附注标签说明：{notes_file.relative_to(ROOT)}')
    if run_git(tag_cmd).returncode != 0:
        raise SystemExit(1)
    if run_git(['push', 'origin', tag]).returncode != 0:
        raise SystemExit(1)

    print(f'[release:tag] 完成！已推送 {tag}，GitHub Actions 将自动开始打包与发布。')


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as exc:
        print(f'[release:tag] 失败：{exc}', file=sys.stderr)
        raise SystemExit(1)
