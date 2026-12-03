#!/usr/bin/env bash
# 一键运行:提取域名 -> 测速筛选 -> 提交并推送到 GitHub
# 用法:  ./run.sh
# 可通过环境变量覆盖默认值:
#   MAX_MS=350  延迟上限(ms)
#   TOP=50      保留延迟最低的前 N 个
#   MODE=tcp    测速方式: tcp(推荐,443 握手) 或 icmp(ping)
set -euo pipefail
cd "$(dirname "$0")"

MAX_MS="${MAX_MS:-350}"
TOP="${TOP:-50}"
MODE="${MODE:-tcp}"

echo "=============================================="
echo " 步骤 1/3 : 从 HTML 提取域名"
echo "=============================================="
python3 extract_domains.py --dir . --out domains_by_country.json

echo
echo "=============================================="
echo " 步骤 2/3 : 测速筛选 (top ${TOP}, 延迟 < ${MAX_MS}ms, 模式=${MODE})"
echo "=============================================="
if [ "$MODE" = "icmp" ]; then
  python3 ping_CF_domain.py --input domains_by_country.json \
      --max-ms "$MAX_MS" --top "$TOP" --fail-on-proxy
else
  python3 ping_CF_domain.py --input domains_by_country.json --tcp \
      --max-ms "$MAX_MS" --top "$TOP" --fail-on-proxy
fi

echo
echo "=============================================="
echo " 步骤 3/3 : 提交并推送到 GitHub"
echo "=============================================="
git add domains_by_country.json domains_by_country.txt \
        good_latency_domains.md good_latency_domains.txt

if git diff --cached --quiet; then
  echo "无新变更,跳过提交。"
else
  git commit -m "更新优选域名 top${TOP}(延迟<${MAX_MS}ms)"
fi

if [ "$(git rev-list --count '@{u}..HEAD' 2>/dev/null || echo 0)" -gt 0 ]; then
  git pull --rebase --autostash
  git push
else
  echo "本地与远端已同步,无需推送。"
fi

echo
echo "完成! 已生成:"
echo "  - good_latency_domains.md  (优选域名 Markdown 表格)"
echo "  - good_latency_domains.txt (纯域名列表)"
