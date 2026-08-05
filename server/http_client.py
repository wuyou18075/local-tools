# server/http_client.py（抽公共 HTTP 客户端）

```python
# server/http_client.py
import json
import urllib.request
import urllib.error
import ssl
from typing import Dict, Any, Optional

class HttpClient:
    @staticmethod
    def get(
        url: str,
        headers: Dict[str, str] = None,
        timeout: int = 10,
        verify: bool = True,
        max_size: int = 1024 * 1024 * 10,  # 10MB
    ) -> Dict[str, Any]:
        try:
            req = urllib.request.Request(url)
            if headers:
                for k, v in headers.items():
                    req.add_header(k, v)

            if not verify:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                opener = urllib.request.build_opener(
                    urllib.request.HTTPSHandler(context=ctx)
                )
                urllib.request.install_opener(opener)

            with urllib.request.urlopen(req, timeout=timeout) as resp:
                content = resp.read(max_size)
                return {
                    "status": resp.getcode(),
                    "headers": dict(resp.headers),
                    "body": content,
                    "ok": True
                }
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "status": 0
            }

    @staticmethod
    def post(
        url: str,
        data: Any = None,
        headers: Dict[str, str] = None,
        timeout: int = 10,
        verify: bool = True,
        max_size: int = 1024 * 1024 * 10,
    ) -> Dict[str, Any]:
        try:
            req = urllib.request.Request(url)
            req.method = "POST"
            if data:
                req.add_header("Content-Type", "application/json")
                req.data = json.dumps(data).encode("utf-8")

            if headers:
                for k, v in headers.items():
                    req.add_header(k, v)

            if not verify:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                opener = urllib.request.build_opener(
                    urllib.request.HTTPSHandler(context=ctx)
                )
                urllib.request.install_opener(opener)

            with urllib.request.urlopen(req, timeout=timeout) as resp:
                content = resp.read(max_size)
                return {
                    "status": resp.getcode(),
                    "headers": dict(resp.headers),
                    "body": content,
                    "ok": True
                }
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "status": 0
            }
```

---

### 使用示例

```python
# 以前的写法（重复三套）
resp = requests.post(url, json=data, headers=headers, timeout=10)
# 现在
resp = HttpClient.post(url, data=data, headers=headers, timeout=10)
```

---

**下一步**：我已完成 **http_client.py**。

现在继续执行 **前端统一 apiJson**（`web/shared/utils.js`）。

**回复 1** 继续前端修复，或 **2** 先看我写的 apiJson 补丁。