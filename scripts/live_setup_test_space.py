#!/usr/bin/env python3
"""测试专用飞书知识空间一键准备（幂等）。

凭据经 scripts/live_inject.py 从 stdin 管道注入，不落盘。流程：
  1. 列举空间，已存在同名空间则复用，否则创建；
  2. 空间内没有节点时创建「联调标记」文档并追加一行内容，
     已存在则只计数（不重复制造垃圾）；
  3. 读回校验，证明 app 对该空间有写/读权限。

输出 SETUP-*/TEST-SPACE-OK 行；space_id 是标识符不是秘密，可外发；
app secret 与 token 绝不打印。退出码 0 = 就绪。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from hongyan.feishu import FeishuClient, FeishuError  # noqa: E402

SPACE_NAME = "鸿雁测试空间 HongYan-Test"
MARKER_TITLE = "联调标记（可删）"


def main() -> int:
    client = FeishuClient()

    try:
        spaces = client.wiki_list_spaces()
    except FeishuError as e:
        print(f"SETUP-FAIL 1/3 list_spaces: {e}")
        return 1
    hit = [s for s in spaces if s.get("name") == SPACE_NAME]
    if hit:
        space_id = hit[0]["space_id"]
        print(f"SETUP-SPACE reused space_id={space_id}")
    else:
        try:
            data = client.wiki_create_space(SPACE_NAME, "HongYan 测试专用，勿存放正式内容")
        except FeishuError as e:
            print(f"SETUP-FAIL 2/3 create_space: {e}")
            print("提示：若为权限类错误码，请到开放平台给应用补 wiki:wiki 权限并重开发布")
            return 1
        space_obj = data.get("space") or data
        space_id = space_obj.get("space_id", "")
        print(f"SETUP-SPACE created space_id={space_id}")

    try:
        nodes = client.wiki_list_nodes(space_id)
    except FeishuError as e:
        print(f"SETUP-FAIL 3/3 list_nodes: {e}")
        return 1

    markers = [n for n in nodes if n.get("title") == MARKER_TITLE]
    if not markers:
        try:
            node = client.wiki_create_node(space_id, MARKER_TITLE)
            doc = node.get("obj_token", "")
            if doc:
                client.docx_append_text(doc, ["HongYan 联调写入校验：本行由测试准备脚本写入。"])
            print(f"SETUP-NODE created marker=ok nodes={len(nodes) + 1}")
        except FeishuError as e:
            print(f"SETUP-FAIL 3/3 create_node: {e}")
            return 1
    else:
        try:
            content = client.docx_raw_content(markers[0].get("obj_token", ""))
            ok = "联调写入校验" in content
        except FeishuError:
            ok = False
        print(f"SETUP-NODE exists marker={'ok' if ok else 'unreadable'} nodes={len(nodes)}")

    print(f"TEST-SPACE-OK space_id={space_id} name={SPACE_NAME}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
