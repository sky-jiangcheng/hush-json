#!/usr/bin/env python3
"""检查 App Store Connect 中某版本是否已存在 (避免重复上传被拒)

这是 release.yml 上传前的"版本重复"门禁: 如果目标版本号在 ASC 里已经
存在 (任意状态), 再上传同版本号的 build 会被 App Store 拒绝
("版本已经重复")。此脚本在耗时构建之前快速失败, 给出明确指引。

检查两个维度:
  1. appStoreVersions (marketing version, 如 1.5.14) — 若已存在则版本重复
  2. builds (build version, 如 CFBundleVersion) — 若已存在则构建号重复

用法:
  python3 scripts/check-appstore-version.py <IOS|MAC_OS> <vX.Y.Z|版本号>

环境变量 (来自 release.yml 的 appstore 环境 secrets):
  APP_STORE_CONNECT_ISSUER      - App Store Connect API Issuer ID
  APP_STORE_CONNECT_KEY_ID      - API Key ID
  APP_STORE_CONNECT_KEY_PATH    - .p8 私钥文件绝对路径
  APP_STORE_CONNECT_APP_ID      - App 的 numeric ID

退出码:
  0 = 版本在 ASC 中不存在 (可以上传)
  1 = 版本已存在 (重复, 不可上传)
  2 = 参数/环境变量缺失
"""
import sys
import os
import json
import time
import base64
import urllib.request
import urllib.error


def ensure_crypto():
    """确保 cryptography 库可用 (与 submit-appstore-review.py 一致)"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import hashes
    return serialization, ec, hashes


def generate_jwt(issuer_id, key_id, key_path, serialization, ec, hashes):
    """生成 App Store Connect API JWT (ES256)"""
    with open(key_path, "rb") as f:
        private_key = serialization.load_pem_private_key(f.read(), password=None)

    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    now = int(time.time())
    payload = {
        "iss": issuer_id,
        "iat": now,
        "exp": now + 900,
        "aud": "appstoreconnect-v1",
    }

    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header_b64 = b64(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = b64(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}"
    # cryptography 的 EC sign() 返回 DER 编码签名(SEQUENCE{r,s}),
    # 但 JWT / Apple 要求原始 r||s 拼接 (P-256 = 64 字节)。必须转换, 否则验签 401。
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    der_sig = private_key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    sig_b64 = b64(raw_sig)
    return f"{signing_input}.{sig_b64}"


def api_get(path, jwt):
    url = f"https://api.appstoreconnect.apple.com{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {jwt}"})
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:400]
        print(f"  HTTP {e.code}: {body}")
        if e.code == 401:
            print("ERROR: App Store Connect 拒绝该 JWT —— 密钥无效。请核对：")
            print("  1) App Store Connect → 用户和访问 → 密钥：该 Key ID 状态是否为 Active（被撤销会直接 401）")
            print("  2) GitHub → Settings → Environments → appstore → Environment secrets：")
            print("     APP_STORE_CONNECT_KEY_ID / ISSUER 必须与 APP_STORE_CONNECT_API_KEY(即 .p8) 是同一把钥匙")
            print("     （macos/ios 作业带 environment: appstore，优先取环境级 secret，不是仓库级）")
        else:
            print("ERROR: 查询 App Store Connect 版本失败 (检查 API 权限 / 网络)")
        sys.exit(2)


def main():
    platform = sys.argv[1] if len(sys.argv) > 1 else "IOS"
    version = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("APP_VERSION", "")).lstrip("v")

    if platform not in ("IOS", "MAC_OS"):
        print(f"ERROR: 平台应为 IOS 或 MAC_OS, 收到 {platform}")
        sys.exit(2)

    issuer = os.environ.get("APP_STORE_CONNECT_ISSUER", "")
    key_id = os.environ.get("APP_STORE_CONNECT_KEY_ID", "")
    key_path = os.environ.get("APP_STORE_CONNECT_KEY_PATH", "")
    app_id = os.environ.get("APP_STORE_CONNECT_APP_ID", "")

    missing = [
        n for n, v in [
            ("APP_STORE_CONNECT_ISSUER", issuer),
            ("APP_STORE_CONNECT_KEY_ID", key_id),
            ("APP_STORE_CONNECT_KEY_PATH", key_path),
            ("APP_STORE_CONNECT_APP_ID", app_id),
        ] if not v
    ]
    if missing:
        print(f"ERROR: 缺少环境变量: {', '.join(missing)}")
        sys.exit(2)
    if not version:
        print("ERROR: 未提供版本号")
        sys.exit(2)

    print(f"平台: {platform}")
    print(f"App ID: {app_id}")
    print(f"版本: {version}")

    # ---- 诊断输出 (定位 401 根因，确认 secret 解码无误) ----
    print(f"[DIAG] ISSUER   = {issuer[:8]}...{issuer[-4:]}" if len(issuer) > 12 else f"[DIAG] ISSUER   = {issuer}")
    print(f"[DIAG] KEY_ID   = {key_id}")
    if os.path.isfile(key_path):
        sz = os.path.getsize(key_path)
        with open(key_path) as kf:
            first_line = kf.readline().strip()
        print(f"[DIAG] KEY_FILE = {key_path}  size={sz}B  head={first_line}")
    else:
        print(f"[DIAG] KEY_FILE MISSING: {key_path}")

    _, ec, hashes = ensure_crypto()
    from cryptography.hazmat.primitives import serialization
    jwt = generate_jwt(issuer, key_id, key_path, serialization, ec, hashes)
    # 打印 JWT 的 header+payload (不含签名), 确认 issuer/kid 嵌入正确
    jwt_head, jwt_payload, _ = jwt.split(".", 2)
    import base64 as b64mod
    def b64d(s):
        s += "=" * (4 - len(s) % 4)
        return b64mod.urlsafe_b64decode(s)
    hdr = json.loads(b64d(jwt_head))
    pld = json.loads(b64d(jwt_payload))
    print(f"[DIAG] JWT header kid={hdr.get('kid')} alg={hdr.get('alg')}")
    print(f"[DIAG] JWT payload iss={pld.get('iss')[:8]}... exp-iat={pld.get('exp',0)-pld.get('iat',0)}s")
    # ---- 诊断结束 ----

    # ---- App ID 指向核对 (定位"上传成功但 ASC 查不到构建"的根因) ----
    # altool 上传时按 bundleId 自动找到 app；而提交/查询脚本用的是 numeric App ID。
    # 两者若指向不同 app, 就会出现"上传成功却查不到构建"。构建前先反查核对,
    # 不一致立即失败并打印正确 ID, 避免白等 25-40 分钟还一头雾水。
    EXPECTED_BUNDLE_ID = {
        "MAC_OS": "com.jsonbeautify.desktop.appstore",
        "IOS": "com.jsonbeautify.desktop.appstore.ios",
    }.get(platform)
    if EXPECTED_BUNDLE_ID:
        # filter 精确匹配用裸值。不要用 altool 日志里那种带双引号的写法——
        # 那是 altool 内部做过 URL 编码的形式;裸拼到 URL 上会被 Daiquiri
        # 当成字面引号, 报 PARAMETER_ERROR (x-daiquiri-original-uri)。
        apps_resp = api_get(
            f"/v1/apps?filter[bundleId]={EXPECTED_BUNDLE_ID}&limit=10",
            jwt,
        )
        apps = apps_resp.get("data", [])
        if not apps:
            print(
                f"\nERROR: ASC 中找不到 bundleId={EXPECTED_BUNDLE_ID} 的 app。\n"
                f"  altool 上传会因此落到错误的 app 或被拒。请确认该 bundle id 已在 ASC 注册。"
            )
            sys.exit(2)
        real_ids = [a.get("id") for a in apps]
        names = [a.get("attributes", {}).get("name") for a in apps]
        print(f"[DIAG] ASC 按 bundleId={EXPECTED_BUNDLE_ID} 查到 app: "
              f"ids={real_ids} names={names}")
        if app_id not in real_ids:
            print(
                f"\n❌ App ID 指向错误! 配置的 APP_STORE_CONNECT_APP_ID={app_id}, "
                f"但 bundleId={EXPECTED_BUNDLE_ID} 实际属于 app id={real_ids[0]}。\n"
                f"  这是\"上传成功却查不到构建\"的典型根因: altool 传到真实 app, "
                f"脚本却去查了另一个 app 的 build 列表。\n"
                f"  修复: 把 GitHub Environment 'appstore' 里的 "
                f"{'APP_STORE_CONNECT_APP_ID_MAC' if platform == 'MAC_OS' else 'APP_STORE_CONNECT_APP_ID_IOS'} "
                f"改为 {real_ids[0]} 后重跑。"
            )
            sys.exit(2)
        print(f"✅ App ID 指向正确 (app id={app_id} ↔ bundleId={EXPECTED_BUNDLE_ID})。")
    # ---- App ID 核对结束 ----

    # 1. 检查 marketing version (appStoreVersions) 是否已存在
    resp = api_get(
        f"/v1/apps/{app_id}/appStoreVersions"
        f"?filter[versionString]={version}&filter[platform]={platform}",
        jwt,
    )

    versions = resp.get("data", [])
    if versions:
        for v in versions:
            attrs = v.get("attributes", {})
            print(
                f"  已存在版本: versionString={attrs.get('versionString')} "
                f"state={attrs.get('appStoreState')}"
            )
        print(f"\n❌ App Store Connect 中已存在 {platform} 版本 {version}, 不可重复上传!")
        print("   请 bump 到一个新的版本号后, 重新打 tag。")
        sys.exit(1)

    # 2. 检查 build version (builds) 是否已存在
    #    CFBundleVersion (如 "2") 与 marketing version (如 "1.5.14") 不同,
    #    但 App Store 也按 marketing version 关联 build。这里查 builds 列表,
    #    若有 processingState=VALID 的 build 且 version 等于本次上传的版本号,
    #    说明该构建号已被占用, 上传会被拒。
    print(f"\n--- 检查构建版本 {version} 是否已上传 ---")
    try:
        builds_resp = api_get(
            f"/v1/apps/{app_id}/builds?limit=20",
            jwt,
        )
        builds = builds_resp.get("data", [])
        dup_builds = [
            b for b in builds
            if b.get("attributes", {}).get("version") == version
        ]
        if dup_builds:
            for b in dup_builds:
                attrs = b.get("attributes", {})
                print(
                    f"  已存在构建: version={attrs.get('version')} "
                    f"processing={attrs.get('processingState')} "
                    f"uploaded={attrs.get('uploadedDate', '')[:19]}"
                )
            print(f"\n❌ 构建版本 {version} 已上传过, 不可重复上传!")
            print("   请 bump 到一个新的版本号后, 重新打 tag。")
            sys.exit(1)
    except SystemExit:
        raise
    except Exception as e:
        print(f"  (构建版本检查跳过: {e})")

    print(f"✅ App Store Connect 中不存在 {platform} 版本 {version}, 可以上传。")
    sys.exit(0)


if __name__ == "__main__":
    main()
