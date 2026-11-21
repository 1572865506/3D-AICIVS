"""
用途: 创建或提升 3D-AICIVS 后台管理员账号（幂等；已存在则重置密码并确保 admin/active）。
输入: 命令行参数 --email、--password（缺省时交互输入）、--db（缺省读 AICIVS_SAAS_DB 或 data/saas.db）。
输出: 打印管理员 ID / 邮箱 / 是否新建，不打印密码或哈希。
被谁调用: 运维人员手工执行；也可在部署脚本中调用。

用法:
    .venv/bin/python scripts/create_admin.py --email admin@example.com
    .venv/bin/python scripts/create_admin.py --email admin@example.com --password 'Str0ngPass!' --db data/saas.db
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from backend.saas import AdminStore, hash_password  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="创建/提升 3D-AICIVS 后台管理员")
    parser.add_argument("--email", required=True, help="管理员邮箱")
    parser.add_argument("--password", default="", help="管理员密码（至少 8 位；缺省则交互输入）")
    parser.add_argument("--db", default="", help="SQLite 路径（缺省 AICIVS_SAAS_DB 或 data/saas.db）")
    args = parser.parse_args()

    email = args.email.strip().lower()
    if "@" not in email:
        print("[ERROR] 邮箱格式不正确", file=sys.stderr)
        return 2

    password = args.password
    if not password:
        password = getpass.getpass("管理员密码（至少 8 位）: ")
        confirm = getpass.getpass("再次输入: ")
        if password != confirm:
            print("[ERROR] 两次输入的密码不一致", file=sys.stderr)
            return 2
    if len(password) < 8:
        print("[ERROR] 密码至少 8 位", file=sys.stderr)
        return 2

    store = AdminStore(args.db or None)
    try:
        user, created = store.ensure_admin(email, hash_password(password))
    finally:
        store.close()

    action = "已创建" if created else "已更新（密码已重置）"
    print(f"[OK] 管理员{action}: id={user['id']} email={user['email']} role={user['role']} status={user['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
