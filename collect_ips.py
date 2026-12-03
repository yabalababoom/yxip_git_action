#!/usr/bin/env python3
"""从公开的 Cloudflare 优选 IP 网页抓取并校验 IPv4 地址，写入 ip.txt。

优先使用 requests + BeautifulSoup（如 GitHub Actions 环境），若本地未安装则
自动回退到 Python 标准库 urllib.request + html.parser。
"""
import argparse
from html.parser import HTMLParser
import ipaddress
import os
import re
import sys
import tempfile
import urllib.request

try:
    import requests
except ImportError:
    requests = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

DEFAULT_URLS = [
    'https://www.wetest.vip/page/cloudflare/address_v4.html',
    'https://ip.164746.xyz',
]

# 各数据源优先提取的 HTML 标签；若优先标签未提取到有效 IP 再回退到备选标签
URL_SELECTORS = {
    'https://www.wetest.vip/page/cloudflare/address_v4.html': ('tr',),
    'https://monitor.gacjie.cn/page/cloudflare/ipv4.html': ('tr',),
    'https://ip.164746.xyz': ('tr',),
}
FALLBACK_SELECTORS = ('tr', 'li')

DEFAULT_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}

# 边界约束，避免匹配版本号（如 1.2.3.4.5）中的片段
IPV4_RE = re.compile(r'(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])')


class _TagTextParser(HTMLParser):
    """标准库 HTML 解析器，用于无 bs4 时提取指定标签内文本（跳过 script/style）。"""

    def __init__(self, target_tags):
        super().__init__(convert_charrefs=True)
        self.target_tags = set(target_tags)
        self._skip_depth = 0
        self._capture_stack = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ('script', 'style'):
            self._skip_depth += 1
            return
        if self._skip_depth == 0:
            if tag in self.target_tags:
                self._capture_stack.append((tag, []))
            elif tag in ('td', 'th', 'br', 'p', 'div') and self._capture_stack:
                for _, buf in self._capture_stack:
                    buf.append(' ')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ('script', 'style'):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if tag in self.target_tags:
            for idx in range(len(self._capture_stack) - 1, -1, -1):
                if self._capture_stack[idx][0] == tag:
                    _, buf = self._capture_stack.pop(idx)
                    text = ''.join(buf).strip()
                    if text:
                        self.blocks.append(text)
                    break
        elif tag in ('td', 'th', 'p', 'div') and self._capture_stack:
            for _, buf in self._capture_stack:
                buf.append(' ')

    def handle_data(self, data):
        if self._skip_depth > 0 or not self._capture_stack:
            return
        for _, buf in self._capture_stack:
            buf.append(data)

    def close(self):
        super().close()
        while self._capture_stack:
            _, buf = self._capture_stack.pop(0)
            text = ''.join(buf).strip()
            if text:
                self.blocks.append(text)


def is_valid_public_ipv4(ip_str: str) -> bool:
    """校验字符串是否为合法且可公网路由的 IPv4 地址。"""
    try:
        ip = ipaddress.IPv4Address(ip_str)
    except ipaddress.AddressValueError:
        return False
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _extract_blocks_with_tags(html_text: str, tags) -> list[str]:
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html_text, 'html.parser')
        for hidden in soup(['script', 'style']):
            hidden.decompose()
        blocks = []
        for tag in tags:
            blocks.extend(el.get_text(' ') for el in soup.find_all(tag))
        return blocks

    parser = _TagTextParser(tags)
    parser.feed(html_text)
    parser.close()
    return parser.blocks


def extract_ips_from_html(html_text: str, url: str = '') -> list[str]:
    """从 HTML 页面提取合法公网 IPv4 地址，按出现顺序去重。"""
    primary_tags = URL_SELECTORS.get(url, FALLBACK_SELECTORS)
    tag_groups = [primary_tags]
    extra_tags = tuple(t for t in FALLBACK_SELECTORS if t not in primary_tags)
    if extra_tags:
        tag_groups.append(extra_tags)

    ips = []
    seen = set()
    for tags in tag_groups:
        blocks = _extract_blocks_with_tags(html_text, tags)
        for block in blocks:
            for match in IPV4_RE.findall(block):
                if match not in seen and is_valid_public_ipv4(match):
                    seen.add(match)
                    ips.append(match)
        if ips:
            break
    return ips


def fetch_html(url: str, timeout: float = 15.0) -> str:
    """拉取网页 HTML 文本，校验 HTTP 状态码。"""
    if requests is not None:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() == 'iso-8859-1':
            resp.encoding = resp.apparent_encoding or 'utf-8'
        return resp.text

    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, 'status', 200)
        if status >= 400:
            raise RuntimeError(f'HTTP {status} for {url}')
        charset = resp.headers.get_content_charset() or 'utf-8'
        return resp.read().decode(charset, errors='replace')


def collect_ips(urls: list[str], timeout: float = 15.0) -> list[str]:
    """依次抓取所有数据源并合并去重 IP 列表；单个源失败不中断其它源。"""
    all_ips = []
    seen = set()
    for url in urls:
        try:
            html_text = fetch_html(url, timeout=timeout)
            found = extract_ips_from_html(html_text, url=url)
            added = 0
            for ip in found:
                if ip not in seen:
                    seen.add(ip)
                    all_ips.append(ip)
                    added += 1
            print(f'[+] {url}: 提取 {len(found)} 个合法 IP（新增 {added} 个）')
        except Exception as exc:
            print(f'[!] 抓取失败 {url}: {exc}', file=sys.stderr)
    return all_ips


def write_ips_atomically(path: str, ips: list[str]) -> None:
    """使用同目录临时文件原子写入，避免异常中断损坏已有结果。"""
    parent = os.path.dirname(os.path.abspath(path)) or '.'
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.ip_', suffix='.tmp', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(ips) + '\n')
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def main():
    ap = argparse.ArgumentParser(description='抓取并校验 Cloudflare 优选 IPv4 地址')
    ap.add_argument('--out', default='ip.txt', help='输出文件路径（默认 ip.txt）')
    ap.add_argument('--timeout', type=float, default=15.0, help='HTTP 请求超时秒数（默认 15）')
    ap.add_argument('--url', action='append', help='自定义抓取 URL（可多次传入覆盖默认列表）')
    args = ap.parse_args()

    urls = args.url or DEFAULT_URLS
    ips = collect_ips(urls, timeout=args.timeout)
    if not ips:
        print('[!] 未提取到任何有效 IP，保留原文件不变。', file=sys.stderr)
        sys.exit(1)

    write_ips_atomically(args.out, ips)
    print(f'共 {len(ips)} 个去重合法 IP，已保存到 {args.out}。')


if __name__ == '__main__':
    main()
