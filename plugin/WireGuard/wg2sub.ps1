# wg2sub.ps1 — 将 WireGuard .conf 文件批量转换为 subconverter 订阅格式
# 用法:
#   1. 把所有 .conf 文件放到一个目录下
#   2. powershell -ExecutionPolicy Bypass -File wg2sub.ps1 -Path .\conf目录
#   3. 输出重定向到文件: powershell -ExecutionPolicy Bypass -File wg2sub.ps1 -Path .\conf目录 > wg-sub.ini

param(
  [string]$Path = "."
)

$files = Get-ChildItem -Path $Path -Filter "*.conf" -File
$output = ""

foreach ($file in $files) {
  $name = $file.BaseName
  $content = Get-Content $file.FullName -Raw

  $privateKey = if ($content -match '(?mi)^PrivateKey\s*=\s*(\S+)') { $matches[1] } else { "" }
  $address    = if ($content -match '(?mi)^Address\s*=\s*(\S+)')    { $matches[1].Split(',')[0] } else { "" }
  $dns        = if ($content -match '(?mi)^DNS\s*=\s*(\S+)')        { $matches[1].Split(',')[0] } else { "" }
  $endpoint   = if ($content -match '(?mi)^Endpoint\s*=\s*(\S+)')   { $matches[1] } else { "" }
  $publicKey  = if ($content -match '(?mi)^PublicKey\s*=\s*(\S+)')  { $matches[1] } else { "" }

  if (-not $endpoint -or -not $privateKey -or -not $publicKey) {
    Write-Warning "跳过 $($file.Name): 缺少必要字段"
    continue
  }

  $server = $endpoint.Split(':')[0]
  $port   = if ($endpoint -match '^.*:(\d+)$') { $matches[1] } else { "51820" }
  $ip     = if ($address) { $address } else { "10.0.0.2/32" }
  $dnsVal = if ($dns) { $dns } else { "1.1.1.1" }

  $output += "[WireGuard ${name}]`n"
  $output += "type=wireguard`n"
  $output += "server=${server}`n"
  $output += "port=${port}`n"
  $output += "private-key=${privateKey}`n"
  $output += "public-key=${publicKey}`n"
  $output += "ip=${ip}`n"
  $output += "dns=${dnsVal}`n"
  $output += "udp=true`n"
  $output += "`n"
}

Write-Host $output -NoNewline