#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云邻e家账号登录：RSA 加密密码换取独立会话令牌。

用法：
    python3 tools/login.py

密码从终端隐藏输入，不写入任何文件；令牌保存到 ~/.config/remac/tokens.json（权限 600）。
"""

import base64
import getpass
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

BASE_URL = "https://app.smartmideazy.com"
APP_ID = "1010"
SRC = "23"
TOKEN_PATH = os.path.expanduser("~/.config/remac/tokens.json")
DEVICE_ID_PATH = os.path.expanduser("~/.config/remac/device_id")


def load_device_id() -> str:
    """读取本机的独立设备标识，不存在则生成并持久化。

    deviceId 很可能参与服务端会话归属判定，与手机共用同一个值会互相顶下线，
    因此这里单独生成一个，保证 HA 是独立客户端。
    """
    if os.path.exists(DEVICE_ID_PATH):
        return open(DEVICE_ID_PATH).read().strip()

    device_id = uuid.uuid4().hex
    os.makedirs(os.path.dirname(DEVICE_ID_PATH), exist_ok=True)
    with open(DEVICE_ID_PATH, "w") as handle:
        handle.write(device_id)
    return device_id


def build_query() -> str:
    """统一拼装公共 query，stamp 为秒级时间戳。"""
    stamp = time.strftime("%Y%m%d%H%M%S")
    return f"appId={APP_ID}&src={SRC}&stamp={stamp}"


def build_msg_id() -> str:
    """msgId 格式：<秒级时间戳>.<6 位毫秒尾数>。"""
    stamp = time.strftime("%Y%m%d%H%M%S")
    return f"{stamp}.{int(time.time() * 1000) % 1000000:06d}"


def post(path: str, body: dict, token: str | None = None) -> dict:
    """统一的 POST 请求，返回解析后的 JSON。"""
    headers = {
        "content-type": "application/json",
        "language": "zh_CN",
        "user-agent": "SmartLifeCommunity/3.4.0 (iPhone; iOS 27.4; Scale/3.00)",
        "x-packages-env": "xxxx",
    }
    if token:
        headers["authorization"] = token

    request = urllib.request.Request(
        f"{BASE_URL}{path}?{build_query()}",
        data=json.dumps(body).encode(),
        method="POST",
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode())


def fetch_rsa_public_key() -> str:
    """获取服务端下发的 RSA 公钥（Base64 的 SPKI）。"""
    result = post("/sl/home/config/getConfig", {"type": "rsa", "msgId": build_msg_id()})
    if result.get("errorCode") != 0:
        raise RuntimeError(f"获取公钥失败: {result}")
    return result["data"]["rsa"]["publicKey"][0]


def encrypt_password(plain: str, key_b64: str) -> str:
    """RSA/ECB/PKCS#1 v1.5 加密后 Base64，与 App 行为一致。"""
    pem = "-----BEGIN PUBLIC KEY-----\n"
    pem += "\n".join(key_b64[i : i + 64] for i in range(0, len(key_b64), 64))
    pem += "\n-----END PUBLIC KEY-----\n"

    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
        handle.write(pem)
        pem_path = handle.name

    try:
        completed = subprocess.run(
            [
                "openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", pem_path,
                "-pkeyopt", "rsa_padding_mode:pkcs1",
            ],
            input=plain.encode(),
            capture_output=True,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"openssl 加密失败: {completed.stderr.decode()}")
        return base64.b64encode(completed.stdout).decode()
    finally:
        os.unlink(pem_path)


def save_tokens(data: dict) -> None:
    """把令牌写入用户目录，权限收紧到 600。"""
    os.makedirs(os.path.dirname(TOKEN_PATH), exist_ok=True)
    payload = {
        "accessToken": data.get("accessToken"),
        "refreshToken": data.get("refreshToken"),
        "userId": data.get("userId"),
        "mobile": data.get("mobile"),
        "nickname": data.get("nickname"),
        "expires": data.get("expires"),
        "expires_re": data.get("expires_re"),
        "saved_at": int(time.time()),
    }
    with open(TOKEN_PATH, "w") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.chmod(TOKEN_PATH, stat.S_IRUSR | stat.S_IWUSR)


def main() -> int:
    mobile = input("手机号: ").strip()
    password = getpass.getpass("密码（输入不回显）: ")
    if not mobile or not password:
        print("手机号和密码都不能为空")
        return 1

    print("正在获取公钥…")
    public_key = fetch_rsa_public_key()

    print("正在登录…")
    result = post(
        "/sl/cas/authorize/token",
        {
            "loginId": mobile,
            "password": encrypt_password(password, public_key),
            "msgId": build_msg_id(),
            "clientId": "",
            "pushData": {"deviceId": load_device_id()},
            "encrypt": True,
        },
    )

    if result.get("errorCode") != 0:
        print(f"登录失败: errorCode={result.get('errorCode')} msg={result.get('msg')}")
        return 2

    data = result["data"]
    save_tokens(data)
    print(f"登录成功，用户: {data.get('nickname')} (userId={data.get('userId')})")
    print(f"令牌已保存到 {TOKEN_PATH}")
    print(f"accessToken 有效期 {data.get('expires')} 秒，refreshToken {data.get('expires_re')} 秒")
    return 0


if __name__ == "__main__":
    sys.exit(main())
