# wg2sub 使用说明

将 WireGuard `.conf` 配置文件批量转换为 subconverter 订阅格式。

## 环境要求

- Windows 10 / 11
- PowerShell（系统自带）

## 使用方法

### 1. 准备配置文件

把所有 WireGuard 的 `.conf` 文件放到一个文件夹里，例如 `plugin/WireGuard/confs/`：

```
confs/
├── 日本.conf
├── 新加坡.conf
└── 美国.conf
```

每个 `.conf` 文件格式如下（标准 WireGuard 格式）：

```ini
[Interface]
PrivateKey = ANzituuQRVO+zXyrv5BTsSEbfUKomxXBpwFAZMYULXA=
Address = 10.2.0.2/32
DNS = 10.2.0.1

[Peer]
PublicKey = S4m34Hfczv02IBQV4tmTpd+mHkq3sDrabHv58J1Ikz0=
Endpoint = 45.14.71.7:51820
```

### 2. 执行脚本

打开 **PowerShell**，执行：

```powershell
powershell -ExecutionPolicy Bypass -File plugin\WireGuard\wg2sub.ps1 -Path plugin\WireGuard\confs
```

终端会直接输出转换结果。

### 3. 保存到文件

用 `>` 重定向输出到文件：

```powershell
powershell -ExecutionPolicy Bypass -File plugin\WireGuard\wg2sub.ps1 -Path plugin\WireGuard\confs > plugin\WireGuard\wg-sub.ini
```

### 4. 生成的格式

```ini
[WireGuard 日本]
type=wireguard
server=45.14.71.7
port=51820
private-key=ANzituuQRVO+zXyrv5BTsSEbfUKomxXBpwFAZMYULXA=
public-key=S4m34Hfczv02IBQV4tmTpd+mHkq3sDrabHv58J1Ikz0=
ip=10.2.0.2/32
dns=10.2.0.1
udp=true

[WireGuard 新加坡]
type=wireguard
...
```

## 参数说明

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `-Path` | `.conf` 文件所在目录 | 当前目录（`.`） |

## 字段映射

脚本会自动从 `.conf` 文件中提取以下字段：

| .conf 字段 | 输出字段 | 说明 |
|-----------|---------|------|
| `Endpoint` | `server` + `port` | 拆分为服务器地址和端口 |
| `PrivateKey` | `private-key` | 客户端私钥 |
| `PublicKey` | `public-key` | 服务端公钥 |
| `Address` | `ip` | 取第一个地址（忽略 IPv6） |
| `DNS` | `dns` | 取第一个 DNS（忽略 IPv6） |

缺失的字段会使用默认值：`ip` 默认 `10.0.0.2/32`，`dns` 默认 `1.1.1.1`，`port` 默认 `51820`。

## 导入 Karing / subconverter

将生成的 `wg-sub.ini` 放到 subconverter 的 `profiles/` 目录，订阅链接为：

```
http://你的VPS:25500/sub?target=clash&url=file:///profiles/wg-sub.ini
```

在 Karing 中「从 URL 导入」即可加载所有节点。

## 常见问题

**Q: 执行时报"跳过 xxx.conf: 缺少必要字段"**

该 `.conf` 文件缺少 `Endpoint`、`PrivateKey` 或 `PublicKey`，检查文件内容是否完整。

**Q: PowerShell 提示无法执行脚本**

加 `-ExecutionPolicy Bypass` 参数即可，或执行：

```powershell
Set-ExecutionPolicy RemoteSigned -Scope CurrentUser
```

**Q: 想自定义节点名称**

`.conf` 文件名就是节点名，直接改文件名即可。
