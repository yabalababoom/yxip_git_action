#!/usr/bin/env python3
"""从 BuiltWith 下载的 HTML 页面中提取「使用 Cloudflare CDN」的域名,按国家分类。

HTML 文件名需形如: Websites using Cloudflare CDN in <Country>.html
(即 BuiltWith 各国子页保存下来的页面,每国 free 版约 top 50 条)

用法:
    python extract_domains.py --dir "/Users/macintosh/Documents" --out domains_by_country.json
    python extract_domains.py --file "/path/to/.../Canada.html" --out out.json

产物:
    domains_by_country.json   { "国家": ["域名", ...], ... }
    domains.txt               去重后的扁平域名列表(供 ping 脚本/人工查看)
"""
import argparse
import html as htmllib
import json
import os
import re

# 宽松的主机名校验:xxx.xxx,允许多级子域与 2 位以上 TLD(如 .com / .ai / .com.tw)
HOST_RE = re.compile(
    r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.[a-z]{2,}$',
    re.IGNORECASE,
)


def extract_from_html(data: str):
    """解析 BuiltWith 网页 HTML,返回其中的域名列表(Website 列)。"""
    domains = []
    for row in re.finditer(r'<tr[^>]*>(.*?)</tr>', data, re.S | re.I):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row.group(1), re.S | re.I)
        if len(cells) < 2:
            continue
        # 第 2 列是 Website;去掉标签、还原实体、压缩空白
        txt = re.sub(r'<[^>]+>', ' ', cells[1])
        txt = htmllib.unescape(re.sub(r'\s+', ' ', txt)).strip()
        if txt and HOST_RE.match(txt):
            domains.append(txt.lower())
    return domains


def country_from_filename(path: str) -> str:
    base = os.path.basename(path)
    m = re.match(r'Websites\s+using\s+Cloudflare\s+CDN\s+in\s+(.+?)\.html$', base, re.I)
    return m.group(1) if m else base


def collect_files(args) -> list:
    files = list(args.file or [])
    if args.dir:
        files += [
            os.path.join(args.dir, n)
            for n in sorted(os.listdir(args.dir))
            if n.lower().endswith('.html')
        ]
    # 去重、只保留存在的文件
    seen, out = set(), []
    for f in files:
        f = os.path.abspath(f)
        if f not in seen and os.path.isfile(f):
            seen.add(f)
            out.append(f)
    return out


def main():
    ap = argparse.ArgumentParser(description='提取 BuiltWith 页面中的 Cloudflare 域名')
    ap.add_argument('--dir', help='存放 HTML 文件的目录')
    ap.add_argument('--file', action='append', help='单个 HTML 文件,可重复传入')
    ap.add_argument('--out', default='domains_by_country.json', help='JSON 输出路径')
    args = ap.parse_args()

    files = collect_files(args)
    if not files:
        ap.error('没有找到任何 HTML 文件,请用 --dir 或 --file 指定')

    result = {}
    for f in files:
        country = country_from_filename(f)
        with open(f, encoding='utf-8', errors='replace') as fh:
            domains = extract_from_html(fh.read())
        # 去重但保持顺序
        uniq = list(dict.fromkeys(domains))
        result[country] = uniq
        print(f'[+] {country:<24} {len(uniq):>3} 个域名  ({os.path.basename(f)})')

    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)

    # 扁平去重列表
    flat = []
    for ds in result.values():
        for d in ds:
            if d not in flat:
                flat.append(d)
    flat_txt = os.path.splitext(args.out)[0] + '.txt' if args.out.endswith('.json') else args.out + '.txt'
    with open(flat_txt, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(flat) + '\n')

    total_countries = len(result)
    total_domains = sum(len(v) for v in result.values())
    print(f'\n共 {total_countries} 个国家,{total_domains} 个域名(去重后 {len(flat)} 个)')
    print(f'已写入: {args.out} / {flat_txt}')


if __name__ == '__main__':
    main()
