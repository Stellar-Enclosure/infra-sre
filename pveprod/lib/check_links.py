"""Offline local Markdown file and heading target validation."""
import argparse
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


def anchors(path):
    if path.suffix.lower() != '.md':
        return None
    found = set()
    counts = {}
    fence = False
    for line in path.read_text().splitlines():
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        if fence:
            continue
        if re.match(r'^#{1,6}\s+', line):
            text = re.sub(r'^#{1,6}\s+', '', line).strip().rstrip('#').strip().lower()
            text = re.sub(r'[^\w\s-]', '', text)
            slug = re.sub(r'\s', '-', text)
            number = counts.get(slug, 0)
            found.add(slug + (f'-{number}' if number else ''))
            counts[slug] = number + 1
        found.update(re.findall(r'<a\s+(?:name|id)=["\']([^"\']+)', line))
    return found


def check(paths, *, targets=None):
    targets = None if targets is None else {path.resolve() for path in targets}
    files = set()
    for path in paths:
        files.update(path.rglob('*.md') if path.is_dir() else [path])
    total = 0
    broken = []
    for path in sorted(files):
        if not path.is_file():
            broken.append(f'{path}: missing input')
            continue
        fenced = False
        for line_no, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith(('```', '~~~')):
                fenced = not fenced
                continue
            if fenced:
                continue
            line_targets = re.findall(r'!?\[[^\]\n]*\]\((<[^>]+>|[^)\s]+)(?:\s+"[^"]*")?\)', line)
            reference = re.match(r'^\s*\[[^\]]+\]:\s*(<[^>]+>|\S+)', line)
            if reference:
                line_targets.append(reference.group(1))
            for target in line_targets:
                url = urlsplit(target.strip('<>'))
                if url.scheme or url.netloc or url.path.startswith('/'):
                    continue
                local = path.parent / unquote(url.path) if url.path else path
                if targets is not None and local.resolve() not in targets:
                    continue
                total += 1
                if not local.exists():
                    broken.append(f'{path}:{line_no}: missing {target}')
                elif url.fragment and local.is_file():
                    headings = anchors(local)
                    if headings is not None and unquote(url.fragment) not in headings:
                        broken.append(f'{path}:{line_no}: missing heading {target}')
    return total, broken


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    parser.add_argument('--only-target', action='append', type=Path,
                        help='Check only inbound links resolving to this file (repeatable)')
    args = parser.parse_args()
    count, broken = check(args.paths, targets=args.only_target)
    for message in broken:
        print(message)
    print(f'{count} local file/heading links checked; {len(broken)} broken')
    return int(bool(broken))


if __name__ == '__main__':
    raise SystemExit(main())
