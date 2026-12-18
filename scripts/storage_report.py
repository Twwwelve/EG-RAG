"""Local, read-only logical byte inventory. No file contents or private names in output."""
import argparse
import json
import os
from pathlib import Path
import stat
import time


ROOT = Path(__file__).resolve().parents[1]
PRESERVE = {
    'tools':'工具链', '.venv':'运行环境', '.venv-eda':'运行环境', '.git':'版本历史',
    'artifacts':'工程产物', 'vault':'知识库', 'workspaces':'工作区',
}
RUNTIME = {
    'models':'检索模型', 'downloads':'下载文件', 'circuit-traces':'离线评测',
    'pcb-validation':'工程验证', 'tmp117-validation':'工程验证', 'eg-rag-designs':'工程产物',
}


def classify(parts):
    top = parts[0]
    if top == 'runtime':
        return RUNTIME.get(parts[1] if len(parts)>1 else '', '其他运行数据')
    if (top in {'.ruff_cache','.mypy_cache','.pytest_cache'} or
            top in {'eg_rag','scripts','checks','tests'} and
            ('__pycache__' in parts and parts[-1].endswith('.pyc'))):
        return '源码与检查器缓存'
    return PRESERVE.get(top,'源码和其他文件')


def inventory(root=ROOT, days=30):
    cutoff = time.time() - days*86400
    groups = {}
    errors = links = 0

    def visit(directory, parts):
        nonlocal errors, links
        try:
            with os.scandir(directory) as items:
                for item in items:
                    try:
                        info = item.stat(follow_symlinks=False)
                    except OSError:
                        errors += 1
                        continue
                    if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        links += 1
                        continue
                    child = (*parts,item.name)
                    if stat.S_ISDIR(info.st_mode):
                        visit(item.path,child)
                    elif stat.S_ISREG(info.st_mode):
                        label = classify(child)
                        policy = '保留'
                        if label in ('离线评测','工程验证','下载文件'):
                            policy = '仅评估归档'
                        elif label == '源码与检查器缓存':
                            policy = '可重建'
                        bucket = groups.setdefault(label,dict(bytes=0,files=0,older_bytes=0,policy=policy))
                        bucket['bytes'] += info.st_size
                        bucket['files'] += 1
                        if info.st_mtime < cutoff:
                            bucket['older_bytes'] += info.st_size
        except OSError:
            errors += 1

    visit(root,())
    return dict(bytes=sum(row['bytes'] for row in groups.values()),days=days,errors=errors,
                skipped_links=links,groups=dict(sorted(groups.items(),key=lambda x:-x[1]['bytes'])))


def main():
    parser = argparse.ArgumentParser(description='项目存储分类，只读统计，不清理或移动文件。')
    parser.add_argument('--days',type=int,default=30,help='按最后修改时间统计天数')
    parser.add_argument('--json',action='store_true')
    args = parser.parse_args()
    if not 1 <= args.days <= 36500:
        parser.error('days 需要在 1–36500 之间')
    data = inventory(days=args.days)
    if args.json:
        print(json.dumps(data,ensure_ascii=False,indent=2))
    else:
        print(f"文件总计 {data['bytes']/2**30:.3f} GiB，跳过链接 {data['skipped_links']}，读取错误 {data['errors']}")
        print(f"总量 MiB | 超过 {args.days} 天未修改 MiB | 文件数 | 类别 | 建议")
        for name, row in data['groups'].items():
            print(f"{row['bytes']/2**20:9.2f} | {row['older_bytes']/2**20:21.2f} | {row['files']:6d} | {name} | {row['policy']}")
    return int(bool(data['errors']))


if __name__ == '__main__':
    raise SystemExit(main())
