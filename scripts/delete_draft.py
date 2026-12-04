#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""删除番茄后台草稿箱里的草稿（不可逆）。

只操作「草稿箱」里的记录，不碰已发布 / 待发布章节。
默认 **只打印不删**，必须显式加 --yes 才执行。

用法：
  # 1) 先看要删哪些（不删）
  python scripts/delete_draft.py --num 198,199 --dry-run
  python scripts/delete_draft.py --name "第章" --dry-run

  # 2) 确认无误后真删
  python scripts/delete_draft.py --num 198,199 --yes
  python scripts/delete_draft.py --name "第章" --yes

  # 3) 一次删多篇（按章号 + 按名称混用）
  python scripts/delete_draft.py --num 199 --name "第章" --yes

安全设计：
  - 没有 --yes 一律 dry-run；--dry-run 与 --yes 同时给以 --dry-run 为准
  - 每篇删完重新载入草稿箱回读，确认该条消失才算成功
  - 目标匹配失败（找不到 / 重名）直接报错退出，不猜
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cdp_client as C                                    # noqa: E402
import fanqie_config as CFG                               # noqa: E402
from fanqie_upload_cdp import manage_home, draft_list      # noqa: E402

HEAD_RE = re.compile(r'^第\s*(\d{1,4})\s*章')


def norm(s):
    return (s or '').replace(' ', '').replace('\u3000', '').strip()


def pick_targets(drafts, nums, names):
    """按章号 / 名称从草稿列表里选出待删项。返回 (选中, 未找到)。"""
    picked, miss = [], []

    for n in nums:
        hit = [(nm, w) for nm, w in drafts if (HEAD_RE.match(nm) and int(HEAD_RE.match(nm).group(1)) == n)]
        if not hit:
            miss.append('第%d章' % n)
        picked.extend(hit)

    for raw in names:
        key = norm(raw)
        hit = [(nm, w) for nm, w in drafts if norm(nm) == key]
        if not hit:
            miss.append(raw)
        picked.extend(hit)

    # 去重（章号与名称可能指向同一条）
    seen, out = set(), []
    for nm, w in picked:
        if nm in seen:
            continue
        seen.add(nm)
        out.append((nm, w))
    return out, miss


def delete_icon_pos(cdp, name):
    """返回该草稿行内删除图标的坐标；找不到返回状态串。"""
    return cdp.js(r"""(() => {
      const want=%s;
      const tbs=[...document.querySelectorAll('table')].filter(tb =>
        [...tb.querySelectorAll('th')].some(th => ((th.innerText||'').indexOf('修改时间') >= 0)));
      if(!tbs.length) return 'no-table';
      const tb=tbs[tbs.length-1];
      for (const tr of tb.querySelectorAll('tbody tr')) {
        const nm=((tr.querySelector('td')||{}).innerText||'').replace(/\s+/g,'');
        if(nm !== want) continue;
        const ic=tr.querySelector('.icon-delete');
        if(!ic) return 'no-icon';
        const r=ic.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2)});
      }
      return 'not-found';
    })()""" % json.dumps(norm(name)))


def confirm_btn_pos(cdp):
    """删除确认弹窗里的「删除」按钮坐标。"""
    return cdp.js(r"""(() => {
      const ms=[...document.querySelectorAll('.global-confirm-modal, .arco-modal')]
        .filter(e => { const r=e.getBoundingClientRect(); return r.width>200 && r.width<700 && r.height>100; });
      if(!ms.length) return 'no-modal';
      for (const b of ms[0].querySelectorAll('button')) {
        const tx=(b.innerText||'').replace(/\s+/g,' ').trim();
        if(tx==='删除' || tx==='确定'){
          const r=b.getBoundingClientRect();
          return JSON.stringify({x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2), txt:tx});
        }
      }
      return 'no-del-btn';
    })()""")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--book-id', default=CFG.book_id())
    ap.add_argument('--num', help='章号，逗号分隔，如 198,199')
    ap.add_argument('--name', action='append', default=[],
                    help='按草稿名称删（可重复给；未命名草稿写 "第章" 或 "第 章"）')
    ap.add_argument('--yes', action='store_true', help='确认执行删除（不加则只打印）')
    ap.add_argument('--dry-run', action='store_true', help='只打印不删（默认行为）')
    ap.add_argument('--headed', action='store_true')
    a = ap.parse_args()

    nums = []
    if a.num:
        for p in re.split(r'[,，\s]+', a.num.strip()):
            if p.isdigit():
                nums.append(int(p))
    if not nums and not a.name:
        ap.error('至少给 --num 或 --name')

    dry = (not a.yes) or a.dry_run

    cdp = C.boot(headless=not a.headed)
    rc = 0
    try:
        cdp = manage_home(cdp, a.book_id, tab='草稿箱')
        if '/login' in (cdp.js('location.href') or ''):
            print('!! 掉登录，用 --headed 打开后扫码')
            return 2
        drafts = draft_list(cdp)
        print('草稿箱 %d 条' % len(drafts))
        targets, miss = pick_targets(drafts, nums, a.name)

        for m in miss:
            print('[未找到] %s（草稿箱里没有这条）' % m)
            rc = 1
        if not targets:
            print('没有可删的目标，退出')
            return rc

        print('\n待删 %d 篇：' % len(targets))
        for nm, w in targets:
            print('  - %s（%s 字）' % (nm, w))

        if dry:
            print('\n[dry-run] 未执行删除。确认无误后加 --yes 重跑。')
            return rc

        for nm, _w in targets:
            cdp = manage_home(cdp, a.book_id, tab='草稿箱')
            pos = delete_icon_pos(cdp, nm)
            if not pos or not pos.startswith('{'):
                print('[失败] %s 定位删除图标：%s' % (nm, pos))
                rc = 1
                continue
            p = json.loads(pos)
            cdp.click_at(p['x'], p['y'])
            time.sleep(2.0)

            btn = confirm_btn_pos(cdp)
            if not btn or not btn.startswith('{'):
                print('[失败] %s 确认弹窗异常：%s' % (nm, btn))
                rc = 1
                continue
            b = json.loads(btn)
            cdp.click_at(b['x'], b['y'])
            time.sleep(3.0)

            cdp = manage_home(cdp, a.book_id, tab='草稿箱')
            left = [x for x, _ in draft_list(cdp)]
            ok = norm(nm) not in [norm(x) for x in left]
            print('[%s] %s → 剩余 %d 条' % ('OK' if ok else '**FAIL**', nm, len(left)))
            if not ok:
                rc = 1

        cdp = manage_home(cdp, a.book_id, tab='草稿箱')
        fin = [x for x, _ in draft_list(cdp)]
        print('\n完成，草稿箱现有 %d 条' % len(fin))
    finally:
        C.close_browser(cdp)
    print('退出码:', rc)
    return rc


if __name__ == '__main__':
    sys.exit(main())
