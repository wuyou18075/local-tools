#!/usr/bin/env bash
# wg2sub.sh — 将 WireGuard .conf 文件批量转换为 subconverter 订阅格式
# 用法:
#   1. 把所有 .conf 文件放到一个目录下
#   2. ./wg2sub.sh /path/to/wg/confs
#   3. 输出到终端，也可重定向到文件: ./wg2sub.sh ./confs > wg-sub.ini

set -e

CONF_DIR="${1:-.}"
OUTPUT=""

for conf in "$CONF_DIR"/*.conf; do
  [ -f "$conf" ] || continue

  name=$(basename "$conf" .conf)

  private_key=$(grep -i "^PrivateKey" "$conf" | head -1 | awk -F'=' '{print $2}' | tr -d ' ')
  address=$(grep -i "^Address" "$conf" | head -1 | awk -F'=' '{print $2}' | tr -d ' ' | cut -d',' -f1)
  dns=$(grep -i "^DNS" "$conf" | head -1 | awk -F'=' '{print $2}' | tr -d ' ' | cut -d',' -f1)
  endpoint=$(grep -i "Endpoint" "$conf" | head -1 | awk -F'=' '{print $2}' | tr -d ' ')
  public_key=$(grep -i "^PublicKey" "$conf" | head -1 | awk -F'=' '{print $2}' | tr -d ' ')

  server=$(echo "$endpoint" | cut -d':' -f1)
  port=$(echo "$endpoint" | cut -d':' -f2)
  port="${port:-51820}"

  if [ -z "$server" ] || [ -z "$private_key" ] || [ -z "$public_key" ]; then
    echo "# 跳过 $conf: 缺少必要字段" >&2
    continue
  fi

  OUTPUT+="[WireGuard ${name}]"$'\n'
  OUTPUT+="type=wireguard"$'\n'
  OUTPUT+="server=${server}"$'\n'
  OUTPUT+="port=${port}"$'\n'
  OUTPUT+="private-key=${private_key}"$'\n'
  OUTPUT+="public-key=${public_key}"$'\n'
  OUTPUT+="ip=${address:-10.0.0.2/32}"$'\n'
  OUTPUT+="dns=${dns:-1.1.1.1}"$'\n'
  OUTPUT+="udp=true"$'\n'
  OUTPUT+=$'\n'
done

echo "$OUTPUT"