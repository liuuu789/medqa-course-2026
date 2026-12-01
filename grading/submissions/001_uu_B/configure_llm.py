"""在本机终端配置兼容LLM：密钥隐藏输入，不通过命令行参数传递。"""
from __future__ import annotations
import argparse
import getpass
from urllib.parse import urlsplit
from dotenv import dotenv_values, set_key
from config import BASE_DIR, LLM_BASE_URL, LLM_MODEL, LLM_THINKING

def check_connection():
    import httpx
    values = dotenv_values(BASE_DIR / ".env")
    base = str(values.get("LLM_BASE_URL") or LLM_BASE_URL).rstrip("/")
    model = str(values.get("LLM_MODEL") or LLM_MODEL)
    key = str(values.get("LLM_API_KEY") or "")
    if not key:
        print("配置未完成：本地.env缺少LLM_API_KEY。")
        return 1
    try:
        payload = {"model": model, "messages": [{"role": "user", "content": "只回复：连接成功"}],
                   "max_tokens": 24, "temperature": 0}
        thinking = str(values.get("LLM_THINKING") or LLM_THINKING)
        if thinking in ("enabled", "disabled"):
            payload["thinking"] = {"type": thinking}
        with httpx.Client(timeout=30) as client:
            response = client.post(base + "/chat/completions",
                headers={"Authorization": "Bearer " + key}, json=payload)
        if response.status_code != 200:
            print("连接验证失败，HTTP状态：", response.status_code)
            return 1
        body = response.json()
        if not body.get("choices"):
            print("连接响应不符合chat/completions契约。")
            return 1
        print("连接验证成功；没有输出密钥或服务商完整响应。")
        return 0
    except Exception as exc:
        print("连接验证失败：", type(exc).__name__)
        return 1

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只验证本地配置，不打印密钥")
    parser.add_argument("--key-only", action="store_true", help="保留预设的服务商地址和模型，只隐藏输入密钥")
    parser.add_argument("--verify", action="store_true", help="保存后发起最小连接测试")
    args = parser.parse_args()
    if args.check:
        return check_connection()
    target = BASE_DIR / ".env"
    current = dotenv_values(target) if target.exists() else {}
    base = "" if args.key_only else input("兼容API地址 [" + str(current.get("LLM_BASE_URL") or LLM_BASE_URL) + "]: ").strip()
    base = base or str(current.get("LLM_BASE_URL") or LLM_BASE_URL)
    parsed = urlsplit(base)
    if not parsed.hostname or parsed.username or parsed.password:
        print("地址必须是没有内嵌用户名密码的完整URL。")
        return 1
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")):
        print("远程服务请使用HTTPS地址。")
        return 1
    model = "" if args.key_only else input("模型标识 [" + str(current.get("LLM_MODEL") or LLM_MODEL) + "]: ").strip()
    model = model or str(current.get("LLM_MODEL") or LLM_MODEL)
    key = getpass.getpass("API密钥（隐藏输入；留空保留本地已有值）: ").strip()
    key = key or str(current.get("LLM_API_KEY") or "")
    if not key:
        print("没有密钥，未修改.env。请先在服务商账户创建API密钥。")
        return 1
    if not target.exists():
        target.touch()
    for name, value in (("LLM_BASE_URL", base.rstrip("/")), ("LLM_MODEL", model), ("LLM_API_KEY", key)):
        set_key(str(target), name, value)
    print("已保存到本地.env。请重启API，再运行 configure_llm.py --check。")
    return check_connection() if args.verify else 0

if __name__ == "__main__":
    raise SystemExit(main())
