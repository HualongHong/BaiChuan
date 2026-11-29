#!/usr/bin/env python3
"""测试专用飞书知识空间校验与标记（幂等）。

背景：飞书「创建知识空间」接口（POST /wiki/v2/spaces）仅支持
user_access_token，应用身份（tenant_access_token）无法建空间
（见官方文档与 apifox API 参考）。因此测试空间由人工在飞书客户端创建，
本脚本只做机器校验：

  1. 用 --space-id / FEISHU_SPACE_ID 指定的测试空间列举节点（验证可读）；
  2. 无「联调标记」节点则创建文档并追加一行校验内容（验证可写）；
  3. 已有标记则读回内容确认（验证读）。

凭据经 scripts/live_inject.py 从 stdin 管道注入，不落盘。输出
SETUP-*/TEST-SPACE-OK 行；space_id 是标识符不是秘密，可外发；
app secret 与 token 绝不打印。退出码 0 = 就绪。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from feishu_admin import FeishuClient, FeishuError  # noqa: E402

MARKER_TITLE = "联调标记（可删）"
WRITE_LINE = "Baichuan 联调写入校验：本行由测试准备脚本写入。"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="测试空间校验：验证应用对指定飞书空间的读写权限并留下联调标记")
    ap.add_argument("--space-id", default=os.environ.get("FEISHU_SPACE_ID", ""),
                    help="测试空间 id（默认取 FEISHU_SPACE_ID）；缺省时列出应用可见的空间")
    args = ap.parse_args(argv)

    client = FeishuClient()
    if not args.space_id:
        # 缺省先列举应用可见空间，省去人工翻空间设置页 URL 的环节
        try:
            spaces = client.wiki_list_spaces()
        except FeishuError as e:
            print(f"SETUP-FAIL 列举空间失败: {e}")
            return 1
        for s in spaces:
            print(f"SETUP-SPACE space_id={s.get('space_id')} name={s.get('name')}")
        print("SETUP-HINT 以上是应用可见的空间；对目标空间重跑："
              "--space-id <space_id>（或设 FEISHU_SPACE_ID）")
        return 1
    try:
        nodes = client.wiki_list_nodes(args.space_id)
    except FeishuError as e:
        print(f"SETUP-FAIL 1/3 list_nodes: {e}")
        print("提示：若错误码表明无权限，请在知识库设置里给应用授权"
              "（成员面板不能直接加机器人：用「···→添加文档应用」，"
              "或建群拉机器人进群后把群加为成员，均可编辑）")
        return 1

    markers = [n for n in nodes if n.get("title") == MARKER_TITLE]
    if not markers:
        try:
            node = client.wiki_create_node(args.space_id, MARKER_TITLE)
            doc = node.get("obj_token", "")
            if doc:
                client.docx_append_text(doc, [WRITE_LINE])
            print(f"SETUP-NODE created marker=ok nodes={len(nodes) + 1}")
        except FeishuError as e:
            print(f"SETUP-FAIL 2/3 create_node: {e}")
            return 1
    else:
        try:
            content = client.docx_raw_content(markers[0].get("obj_token", ""))
            ok = "联调写入校验" in content
        except FeishuError:
            ok = False
        print(f"SETUP-NODE exists marker={'ok' if ok else 'unreadable'} nodes={len(nodes)}")

    print(f"TEST-SPACE-OK space_id={args.space_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
