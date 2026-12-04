#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_status.py — 核对番茄作家后台的章节状态（已发布 / 待发布 / 草稿）

走**纯 CDP**（不再依赖 agent-browser）。agent-browser 在部分机器上起不来
（`Chrome exited early (exit=0)`、`eval/connect` 被 SIGTERM），而 Chrome 自带的
DevTools 端口稳定可用。

用途
  上传前体检：后台停在第几章、有没有已排的定时、草稿箱里已有哪几章
  上传后对账：哪几章进了草稿箱

用法
  python scripts/check_status.py --book-id <bookId>
  python scripts/check_status.py --book-id X --last 20 --csv status.csv
  python scripts/check_status.py --book-id X --dir "03-发布版"     # 顺带比本地字数

⚠️ 两个表都**翻完所有页**再统计：草稿箱每页 15 条，管理页每页 15 条。
⚠️ 表里那列「字数」**不能用来判断正文是否完好**（平台口径含排版差异，且会滞后）。
   要验正文请用 `verify_draft.py`（进编辑页比 段/净字/首末段）。
"""
import argparse
import csv
import io
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdp_client as C                                          # noqa: E402
import fanqie_config as CFG                                     # noqa: E402
from fanqie_upload_cdp import (                                  # noqa: E402
    HEAD_RE, chapter_states, draft_list, manage_home, parse_dir,
)


def collect(book_id, headed=False):
    cdp = C.boot(headless=not headed)
    out = []
    try:
        cdp = manage_home(cdp, book_id, tab='章节管理')
        if '/login' in (cdp.js('location.href') or ''):
            print('!! 掉登录，用 --headed 打开后扫码')
            return []
        # 章节管理页按卷筛选 —— chapter_states 会遍历所有卷
        states = chapter_states(cdp, book_id)
        for num, v in sorted(states.items()):
            out.append({'num': num, 'title': v['title'], 'status': v['status'] or '—',
                        'words': v.get('words', ''), 'time': v.get('time', ''),
                        'vol': v.get('vol', ''), 'src': 'chapters'})

        cdp = manage_home(cdp, book_id, tab='草稿箱')
        for name, words in draft_list(cdp):
            m = HEAD_RE.match(name)
            out.append({'num': int(m.group(1)) if m else None,
                        'title': m.group(2).strip() if m else name,
                        'status': '草稿', 'words': words, 'time': '', 'vol': '',
                        'src': 'drafts'})
    finally:
        C.close_browser(cdp)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--book-id', default=CFG.book_id())
    ap.add_argument('--csv')
    ap.add_argument('--last', type=int, default=15, help='只显示末章往前 N 条')
    ap.add_argument('--dir', help='本地单章 txt 目录，用于比对字数（仅参考）')
    ap.add_argument('--headed', action='store_true')
    a = ap.parse_args()
    if not a.book_id:
        ap.error('缺 bookId：--book-id 或写进 config.json')

    rows = collect(a.book_id, a.headed)
    if not rows:
        sys.exit('没抓到章节行：掉登录 / 页面结构变了 / 网络不通')

    nums = [r['num'] for r in rows if r['num']]
    print('共 %d 条，最大章号：第%d章' % (len(rows), max(nums) if nums else 0))
    stat = {}
    for r in rows:
        stat[r['status']] = stat.get(r['status'], 0) + 1
    print('状态分布：%s' % stat)

    local = {}
    if a.dir:
        for c in parse_dir(a.dir, 1, 9999):
            local[c['num']] = sum(len(x) for x in c['paras'])
        print('本地目录解析到 %d 章（字数＝正文净字，已剥标题行）' % len(local))

    rows.sort(key=lambda r: (r['num'] if r['num'] else 10 ** 6))
    show = rows
    if nums:
        show = [r for r in rows if r['num'] and r['num'] >= max(nums) - a.last + 1]

    print('\n%-8s %-24s %-8s %-8s %-16s %-14s %s'
          % ('章号', '标题', '平台字数', '状态', '时间', '卷', '本地净字'))
    for r in show:
        n = r['num']
        lw = '%d' % local[n] if (a.dir and n in local) else ''
        print('%-8s %-24s %-8s %-8s %-16s %-14s %s'
              % ('第%d章' % n if n else '—', (r['title'] or '')[:22], r['words'],
                 r['status'], r['time'], (r.get('vol') or '')[:12], lw))
    if a.dir:
        print('\n注：平台字数含平台侧排版差异、且会滞后，与本地净字不等属常态；'
              '判定正文完好请用 verify_draft.py。')

    if a.csv:
        with io.open(a.csv, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['章号', '标题', '平台字数', '状态', '时间', '卷', '本地净字'])
            for r in rows:
                n = r['num']
                w.writerow([n or '', r['title'], r['words'], r['status'], r['time'],
                            r.get('vol', ''), local.get(n, '') if a.dir else ''])
        print('\n已导出：%s' % a.csv)


if __name__ == '__main__':
    main()
