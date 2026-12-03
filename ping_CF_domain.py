#!/usr/bin/env python3
"""对 Cloudflare 域名列表做延迟测试,输出按延迟从低到高排序的「优选域名」。

默认用 ICMP ping(需要系统自带 ping,macOS 上 -W 单位为毫秒)。
多数站点会屏蔽 ICMP,若某域名 ping 不通,可用 --tcp 改用「TCP 443 握手耗时」来测,
这更接近真实网页访问的延迟,也更能反映国内到该站点的实际连通性。

用法:
    # 读 extract_domains.py 产出的 JSON,ping 全部域名
    python ping_CF_domain.py --input domains_by_country.json

    # 只输出延迟 <= 200ms 的前 20 个,并生成 Markdown + txt
    python ping_CF_domain.py --input domains_by_country.json --tcp --max-ms 200 --top 20

产物:
    good_latency_domains.md   按延迟排序的 Markdown 表格(可发布到 GitHub)
    good_latency_domains.txt  纯域名列表(每行一个,按延迟排序)
"""
import argparse
import concurrent.futures
import ipaddress
import json
import math
import re
import socket
import statistics
import subprocess
import sys
import time

PING_TIME_RE = re.compile(r'time=([0-9.]+)\s*ms')
FAKE_IP_NET = ipaddress.IPv4Network('198.18.0.0/15')


def _summarize_samples(times: list[float], count: int):
    if not times:
        return None, 100.0
    loss = max(0.0, (1.0 - len(times) / count) * 100.0)
    return statistics.mean(times), loss


def icmp_ping(host: str, count: int, timeout_ms: int):
    """返回 (平均延迟 ms, 丢包率 %);ping 不通时返回 (None, 100.0)。"""
    wait_arg = str(timeout_ms) if sys.platform == 'darwin' else str(max(1, math.ceil(timeout_ms / 1000.0)))
    cmd = ['ping', '-c', str(count), '-W', wait_arg, host]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=max((timeout_ms / 1000.0) * count + 5.0, 10.0),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, 100.0
    out = proc.stdout + '\n' + proc.stderr
    times = [float(x) for x in PING_TIME_RE.findall(out)][:count]
    return _summarize_samples(times, count)


def tcp_ping(host: str, port: int, timeout: float, count: int = 3):
    """多次 TCP 连接耗时采样,返回 (平均延迟 ms, 丢包率 %);全连不上返回 (None, 100.0)。"""
    times = []
    for i in range(count):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                times.append((time.perf_counter() - t0) * 1000.0)
        except OSError:
            pass
        if i + 1 < count:
            time.sleep(0.05)
    return _summarize_samples(times, count)


def check_proxy_env(domains: list[str], fail_on_proxy: bool):
    """抽样检查前几个可解析域名,若 DNS 被 TUN 代理劫持成 fake-ip 则告警或退出。"""
    checked = 0
    for d in domains[:10]:
        try:
            sample_ip = socket.gethostbyname(d)
        except OSError:
            continue
        checked += 1
        ip = ipaddress.IPv4Address(sample_ip)
        if ip in FAKE_IP_NET or ip.is_private:
            print(f'\n[!] 警告: {d} 解析到 {sample_ip},疑似被 TUN 代理的 fake-ip 接管,')
            print('     ping 结果将是代理隧道延迟,不是国内直连延迟。请先关闭代理/TUN 再测。\n')
            if fail_on_proxy:
                sys.exit(2)
            return
        if checked >= 5:
            break


def load_domains(path: str):
    """从 JSON 或纯文本读取域名。返回 (按顺序去重的域名列表, 域名->国家映射)。"""
    country_map = {}
    if path.lower().endswith('.json'):
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        domains, seen = [], set()
        for country, dlist in data.items():
            for d in dlist:
                d = d.strip().lower()
                if d and d not in seen:
                    seen.add(d)
                    domains.append(d)
                if d and d not in country_map:
                    country_map[d] = country
    else:
        with open(path, encoding='utf-8') as fh:
            domains = list(dict.fromkeys(l.strip().lower() for l in fh if l.strip()))
    return domains, country_map


def main():
    ap = argparse.ArgumentParser(description='测试 Cloudflare 域名延迟,输出优选域名')
    ap.add_argument('--input', default='domains_by_country.json', help='域名列表(JSON 或纯文本)')
    ap.add_argument('--out', default='good_latency_domains', help='输出文件前缀(不含扩展名)')
    ap.add_argument('--tcp', action='store_true', help='用 TCP 443 握手耗时代替 ICMP ping')
    ap.add_argument('--port', type=int, default=443, help='--tcp 模式下的端口(默认 443)')
    ap.add_argument('--count', type=int, default=3, help='每个域名采样次数(默认 3)')
    ap.add_argument('--timeout', type=int, default=2000, help='ping 单包等待毫秒(默认 2000)')
    ap.add_argument('--tcp-timeout', type=float, default=3.0, help='TCP 连接超时秒(默认 3)')
    ap.add_argument('--concurrency', type=int, default=16, help='并发数(默认 16)')
    ap.add_argument('--max-ms', type=float, default=None, help='只保留延迟低于该值的域名')
    ap.add_argument('--top', type=int, default=None, help='只输出延迟最低的前 N 个')
    ap.add_argument('--fail-on-proxy', action='store_true',
                    help='检测到 TUN 代理 fake-ip 时直接退出(返回码 2),避免把错误结果发布出去')
    args = ap.parse_args()
    if args.count < 1:
        ap.error('--count 必须 >= 1')

    domains, country_map = load_domains(args.input)
    if not domains:
        ap.error('没有读到任何域名,请先运行 extract_domains.py 或检查 --input')
    print(f'共 {len(domains)} 个待测域名,模式={"TCP %d" % args.port if args.tcp else "ICMP ping"}, '
          f'采样 {args.count} 次,并发 {args.concurrency}')

    check_proxy_env(domains, args.fail_on_proxy)

    def probe(d):
        if args.tcp:
            ms, loss = tcp_ping(d, args.port, args.tcp_timeout, args.count)
        else:
            ms, loss = icmp_ping(d, args.count, args.timeout)
        return d, ms, loss

    results = []
    unreachable = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        for d, ms, loss in ex.map(probe, domains):
            if ms is None:
                unreachable.append(d)
            else:
                results.append((d, ms, loss))

    results.sort(key=lambda r: (round(r[2], 2), r[1]))
    if args.max_ms is not None:
        results = [r for r in results if r[1] <= args.max_ms]
    if args.top is not None:
        results = results[: args.top]

    md = args.out + '.md'
    txt = args.out + '.txt'
    with open(md, 'w', encoding='utf-8') as fh:
        fh.write('# Cloudflare 优选域名(延迟从低到高)\n\n')
        mode_str = f'TCP {args.port} 握手耗时 ({args.count} 次采样)' if args.tcp else f'ICMP ping {args.count} 次'
        fh.write(f'> 测试方式:{mode_str}\n')
        fh.write('> 数据来源:BuiltWith 各国 top 50;测速环境:本地 Mac\n\n')
        fh.write('| 排名 | 域名 | 国家 | 平均延迟 (ms) | 丢包率 |\n')
        fh.write('|---|---|---|---|---|\n')
        for i, (d, ms, loss) in enumerate(results, 1):
            fh.write(f'| {i} | {d} | {country_map.get(d, "-")} | {ms:.1f} | {loss:.0f}% |\n')
        if unreachable:
            fh.write(f'\n> 无法连通(未列出): {len(unreachable)} 个\n')

    with open(txt, 'w', encoding='utf-8') as fh:
        if results:
            fh.write('\n'.join(d for d, _, _ in results) + '\n')

    print(f'\n可连通 {len(results)} 个,无法连通 {len(unreachable)} 个')
    print(f'已写入: {md} / {txt}')
    if results:
        print('\n延迟最低的前 25 个:')
        for i, (d, ms, loss) in enumerate(results[:25], 1):
            print(f'  {i:>2}. {ms:>6.1f} ms (loss {loss:>3.0f}%)  {d:45} [{country_map.get(d, "-")}]')


if __name__ == '__main__':
    main()
