# API 可用性自动检测

并发探测多个 API 是否可用，适合日常巡检、CI 门禁、上线前冒烟。

## 快速开始

```bash
# 使用内置默认目标（GitHub / httpbin / Cloudflare 等）
python api_health_check.py

# 使用配置文件
python api_health_check.py -c apis.json

# 只测公开接口，导出报告
python api_health_check.py -c apis.json --tags public --json report.json --md report.md

# 生成一份新的示例配置
python api_health_check.py --init my_apis.json
```

## 环境要求

- Python 3.9+
- 仅标准库，无需 `pip install`
- 若配置用 YAML，可额外安装 `pip install pyyaml`

## 鉴权

密钥从环境变量读取，不要写进配置文件：

```bash
# Windows PowerShell
$env:OPENAI_API_KEY="sk-..."
$env:ANTHROPIC_API_KEY="sk-ant-..."
python api_health_check.py -c apis.json --tags llm

# bash
export OPENAI_API_KEY=sk-...
export ANTHROPIC_API_KEY=sk-ant-...
python api_health_check.py -c apis.json --tags llm
```

配置里写：

```json
"auth": { "type": "bearer", "env": "OPENAI_API_KEY" }
```

或自定义 Header：

```json
"auth": { "type": "header", "name": "x-api-key", "env": "ANTHROPIC_API_KEY" }
```

## 配置字段

| 字段 | 说明 | 默认 |
|------|------|------|
| `name` | 显示名称 | 必填 |
| `url` | 完整 URL | 必填 |
| `method` | HTTP 方法 | `GET` |
| `headers` | 请求头 | `{}` |
| `params` | Query 参数 | `{}` |
| `body` | JSON / 字符串 body | `null` |
| `timeout` | 单接口超时（秒） | 全局 `--timeout` |
| `expect_status` | 期望状态码列表 | `[200]` |
| `expect_contains` | 响应体需包含的字符串 | `[]` |
| `expect_json_path` | 简易 JSON 路径断言，如 `json.hello` | `{}` |
| `auth` | 鉴权配置 | `null` |
| `optional` | 失败不导致退出码 1 | `false` |
| `tags` | 标签，用于 `--tags` 过滤 | `[]` |
| `insecure` | 跳过 TLS 校验（仅调试） | `false` |

## 常用参数

```
-c / --config     配置文件
-w / --workers    并发数（默认 12）
--timeout         默认超时秒数（默认 10）
--tags            按标签过滤，逗号分隔
--names           按名称过滤，逗号分隔
--json PATH       写 JSON 报告
--md PATH         写 Markdown 报告
--strict          可选接口失败也算失败
--init PATH       生成示例配置
--no-color        禁用彩色
```

## 退出码

| 码 | 含义 |
|----|------|
| 0 | 全部必测接口通过 |
| 1 | 存在必测接口失败 |
| 2 | 配置错误 / 无匹配接口 |

## 定时巡检示例

Windows 任务计划 / cron 每 5 分钟：

```bash
python api_health_check.py -c apis.json --json logs/api-$(date +%Y%m%d-%H%M).json
```

失败时用退出码触发告警即可。
